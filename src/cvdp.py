"""Run NVIDIA CVDP tasks: design files in, one cocotb verdict out."""

from __future__ import annotations

import ast
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VENV = Path(sys.prefix)
NOISE = re.compile(r"^\s*(?:-\.--ns INFO|0\.00ns INFO\s+cocotb\.regression|rootdir|plugins|platform|cachedir|collect|={3,}|-{3,}|INFO: Running|VCD info|FST info)|site-packages|DeprecationWarning")


_seen: dict[str, dict] = {}
SLOTS = threading.BoundedSemaphore(4)

# Seeds Python and pytest order, and with WAVES=1 makes every Icarus run write a text waveform.
LAUNCH = """
import os, random, sys, pytest
from cocotb_tools.runner import Icarus
random.seed(int(sys.argv[1]))
if os.environ.get("WAVES") == "1":
    build, test = Icarus._build_command, Icarus._test_command
    def build_with_waves(self):
        self.waves = True
        return build(self)
    def test_with_waves(self):
        self.waves = True
        return [[a for a in command if a not in ("-fst", "-none")] for command in test(self)]
    Icarus._build_command, Icarus._test_command = build_with_waves, test_with_waves
sys.exit(pytest.main(sys.argv[2:]))
"""


def design_of(task_id: str) -> str:
    """cvdp_copilot_barrel_shifter_0037 -> barrel_shifter. Tasks on one design are not independent."""
    return re.sub(r"^cvdp_(?:copilot|agentic_heavy|agentic)_|_\d+$", "", task_id)


HDL = (".v", ".sv", ".vh", ".svh", ".h", ".inc", ".hex", ".mem", ".dat")
MARK = re.compile(r"^// FILE: *(\S+) *$", re.M)  # Starts each file when a design has more than one.


def load_tasks(path: Path, ids: list[str], repos: Path | None = None) -> list[dict]:
    wanted = set(ids)
    with open(path) as lines:
        found = {task["id"]: _one_layout(task, repos) for task in map(json.loads, lines) if task["id"] in wanted}
    return [found[i] for i in ids]


def _one_layout(task: dict, repos: Path | None) -> dict:
    """CVDP has three file layouts. Give the two agent layouts the shape of the first one."""
    if "input" in task:
        return task
    write = {name: "" for name in task["patch"] if name.endswith(HDL)}
    harness = {name: text or "" for name, text in task["harness"].items()}
    sources = [f.removeprefix("/code/") for f in setting(harness, "VERILOG_SOURCES").split() if f.startswith("/code/")]
    prompt, context, tree = task["prompt"], task["context"], None
    if "commit" in context:  # The files of a real project at one commit.
        tree = checkout(repos / f"{context['repo']}.bundle", context["commit"])
        named = [n for n in re.findall(r"[\w./-]+\.\w+", prompt.replace("/code/", "")) if (tree / n).is_file()]
        context = {name: (tree / name).read_text(errors="replace") for name in dict.fromkeys([*write, *sources, *named])
                   if (tree / name).is_file()}
    first = [name for name in dict.fromkeys([*write, *sources]) if name in context]
    shown, room = [], 100_000  # Characters. The files to change always fit; the others while there is room.
    for name in [*first, *(n for n in context if n not in first)]:
        room -= len(context[name])
        if name in write or room > 0:
            shown.append(name)
    return {"id": task["id"], "categories": task["categories"], "harness": {"files": harness}, "tree": tree,
            "input": {"prompt": prompt, "context": context, "shown": shown}, "output": {"context": write}}


def checkout(bundle: Path, commit: str) -> Path:
    """The circuit and text files of one commit, unpacked once next to the bundle."""
    folder = bundle.with_suffix("") / commit
    if not folder.exists():
        git = ["git", "--git-dir", str(bundle.with_suffix(".git"))]
        if not Path(git[2]).exists():
            subprocess.run(["git", "clone", "-q", "--mirror", str(bundle), git[2]], check=True)
        names = subprocess.run([*git, "ls-tree", "-r", "--name-only", "-z", commit], check=True, capture_output=True, text=True)
        keep = [n for n in names.stdout.split("\0") if n.endswith((*HDL, ".md", ".txt"))]
        half_done = folder.with_name(f"{commit}.part{os.getpid()}")
        half_done.mkdir(parents=True)
        for i in range(0, len(keep), 500):
            packed = subprocess.run([*git, "archive", commit, "--", *keep[i:i + 500]], check=True, capture_output=True)
            subprocess.run(["tar", "-x", "-C", str(half_done)], input=packed.stdout, check=True)
        if (half_done / "external").is_dir():  # CVDP mounts this folder as /code, with the task's docs beside it.
            inner = half_done / "external"
            if (half_done / "docs").is_dir() and not (inner / "docs").exists():
                (half_done / "docs").rename(inner / "docs")
            inner.rename(folder)
            shutil.rmtree(half_done)
        else:
            half_done.rename(folder)
    return folder


def setting(files: dict, name: str) -> str:
    found = re.search(rf"^\s*{name}\s*=[ \t]*(.*)$", files.get("src/.env", ""), re.M)
    return found[1].strip() if found else ""


def targets(task: dict) -> list[str]:
    return list(task["output"]["context"])


def design_files(task: dict, design: str) -> dict[str, str]:
    """A design is one file, or several that each start with a FILE line."""
    names, parts = targets(task), MARK.split(design)
    if len(parts) == 1:
        return {names[0]: design, **{name: f"// Everything is in {names[0]}\n" for name in names[1:]}}
    return {name.removeprefix("/code/"): text for name, text in zip(parts[1::2], parts[2::2]) if name.removeprefix("/code/") in names}


def hide_half(task: dict) -> dict | None:
    """The task with half of its checks deleted from what the agent sees and runs. Scoring still uses all of them.

    Two or more cocotb tests: every second one goes. One test: everything after the first half of its checks goes.
    None when there is nothing to split."""
    files, tests = dict(task["harness"]["files"]), []
    for name, text in files.items():
        if name.endswith(".py") and "cocotb.test" in text:
            for node in ast.parse(text).body:
                if isinstance(node, ast.AsyncFunctionDef) and any(
                        ast.unparse(d).startswith("cocotb.test") for d in node.decorator_list):
                    tests.append((name, node))
    if len(tests) > 1:
        cuts = [(name, node.decorator_list[0].lineno, node.end_lineno) for name, node in tests[1::2]]
    elif tests:
        name, node = tests[0]
        checking = _functions_that_check(files)
        marks = [i for i, step in enumerate(node.body) if _checks(step, checking)]
        if len(marks) < 2:
            return None
        last = node.body[marks[(len(marks) - 1) // 2]]  # The last step that stays.
        cuts = [(name, last.end_lineno + 1, node.end_lineno)]
    else:
        return None
    for name in {name for name, _, _ in cuts}:
        gone = {i for where, start, end in cuts if where == name for i in range(start, end + 1)}
        files[name] = "\n".join(line for i, line in enumerate(files[name].splitlines(), 1) if i not in gone) + "\n"
    return {**task, "harness": {"files": files}}


def _checks(step: ast.AST, checking: set[str]) -> bool:
    return any(isinstance(n, (ast.Assert, ast.Raise)) or
               isinstance(n, ast.Call) and getattr(n.func, "id", getattr(n.func, "attr", "")) in checking for n in ast.walk(step))


def _functions_that_check(files: dict) -> set[str]:
    """Names of helpers in the test files that contain a check, directly or through another helper."""
    helpers = [n for name, text in files.items() if name.endswith(".py") for n in ast.walk(ast.parse(text))
               if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and "cocotb.test" not in ast.unparse(n)[:200]]
    found: set[str] = set()
    while new := {h.name for h in helpers if h.name not in found and _checks(h, found)}:
        found |= new
    return found


class NoSandbox(RuntimeError):
    pass


def _sandbox(root: Path, tree: Path | None = None) -> list[str]:
    """No network, no writes outside the scratch folder, no reads of the home folder or the Keychain.

    Only macOS has this sandbox. Elsewhere nothing runs until you say that you are in a container."""
    if sys.platform != "darwin":
        if os.environ.get("SILICONLOOP_IN_CONTAINER") != "1":
            raise NoSandbox("There is no sandbox on this system, and this runs code from a model and from the tests. "
                            "Start it in a container without your files and keys, and set SILICONLOOP_IN_CONTAINER=1.")
        return []
    readable = " ".join(f'(subpath "{p}")' for p in {VENV, Path(sys.base_prefix), Path(sys.base_prefix).resolve(),
                                                         Path(sys.executable).resolve().parents[1]} | ({tree.resolve()} if tree else set()))
    profile = (f'(version 1)(allow default)(deny network*)(deny lsopen)(deny appleevent-send)(deny job-creation)(deny file-write*)'
               f'(deny mach-lookup (global-name "com.apple.SecurityServer") (global-name "com.apple.securityd.xpc") (global-name "com.apple.secd"))'
               f'(deny file-read* (subpath "/Library/Keychains"))'
               f'(allow file-write* (subpath "{root}") (literal "/dev/null") (literal "/dev/tty"))'
               f'(deny file-read* (subpath "/Users"))(allow file-read-metadata (subpath "/Users"))(allow file-read* {readable})')
    return ["/usr/bin/sandbox-exec", "-p", profile]


def run_limited(command: list[str], cwd: Path, env: dict, seconds: int) -> tuple[int | None, str]:
    """Limit CPU seconds, not wall time, so a busy machine cannot change a verdict. The group dies together."""
    # Only the soft limit: Linux answers the hard one with a plain kill, which looks like a crash.
    limited = ["/bin/sh", "-c", f'ulimit -S -t {seconds}; exec "$@"', "sh", *command]
    with tempfile.TemporaryFile("w+", errors="replace") as log:
        process = subprocess.Popen(limited, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=log,
                                   stderr=subprocess.STDOUT, start_new_session=True)
        try:
            code = process.wait(timeout=900)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()
            code = None
        size = log.tell()
        log.seek(0)
        text = log.read(200_000)
        if size > 200_000:
            log.seek(size - 200_000)
            text += "\n...\n" + log.read()
    return code, text


def official_test(task: dict, design: str, seed: int, waves: bool = False, seconds: int = 60) -> dict:
    """Run the task's own cocotb tests. status: pass, compile_error, wrong_output or timeout.

    The seed fixes the run, so the same design on the same tests is only run once per process."""
    key = json.dumps([task["input"]["context"], task["harness"], design, seed, waves, seconds])
    if key not in _seen:
        _seen[key] = _run_tests(task, design, seed, waves, seconds)
    return dict(_seen[key])


def _inside(root: Path, name: str) -> Path:
    """Where a task's file goes. A name that leaves the scratch folder is refused."""
    path = (root / name).resolve()
    if not path.is_relative_to(root):
        raise ValueError(f"a task file would leave the scratch folder: {name}")
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _made(root: Path, pattern: str, *also: Path) -> list[Path]:
    """Files the tests left behind. A link that points anywhere else is ignored, since we read these outside the sandbox."""
    real = [(p, p.resolve()) for p in root.rglob(pattern)]
    return sorted(p for p, target in real if target.is_file() and any(target.is_relative_to(f) for f in (root, *also)))


def _run_tests(task: dict, design: str, seed: int, waves: bool, seconds: int) -> dict:
    with SLOTS, tempfile.TemporaryDirectory(prefix="siliconloop-") as scratch:
        root = Path(scratch).resolve()
        written = design_files(task, design)
        absent = {name: "// not written\n" for name in targets(task) if name not in task["input"]["context"]}
        files = {**task["input"]["context"], **absent, **written}
        for name, text in files.items():
            _inside(root, f"code/{name}").write_text(text)
        if tree := task.get("tree"):
            for source in tree.rglob("*"):
                link = root / "code" / source.relative_to(tree)
                if source.is_file() and not link.exists():
                    link.parent.mkdir(parents=True, exist_ok=True)
                    link.symlink_to(source.resolve())
        relocate = lambda text: re.sub(r"(?<![\w.}/])/(code|src)(?=[/\s\"':]|$)", lambda m: f"{root}/{m[1]}", text)
        for name, text in task["harness"]["files"].items():
            _inside(root, name).write_text(relocate(text))
        rundir = root / "code/rundir"
        rundir.mkdir(parents=True, exist_ok=True)
        env = {"PATH": f"{VENV}/bin:{Path(shutil.which('iverilog') or '/').parent}:/usr/bin:/bin", "HOME": str(root),
               "TMPDIR": str(root), "COCOTB_ANSI_OUTPUT": "0", "PYTHONDONTWRITEBYTECODE": "1",
               "COCOTB_RANDOM_SEED": str(seed), "RANDOM_SEED": str(seed)}
        for line in (root / "src/.env").read_text().splitlines() if (root / "src/.env").exists() else []:
            key, equals, value = line.partition("=")
            if equals:
                env[key.strip()] = value.strip()
        env["WAVES"] = str(int(waves))
        command = re.search(r"command\s*:\s*(.+)", task["harness"]["files"]["docker-compose.yml"])[1]
        tests = re.findall(r"/src/\S+\.py", command) or ["/src/test_runner.py"]
        code, text = run_limited(
            [*_sandbox(root, task.get("tree")), sys.executable, "-c", LAUNCH, str(seed),
             "-p", "no:cacheprovider", "--tb=short", "-s", "-v", "-x", *[f"{root}{t}" for t in tests]], rundir, env, seconds)
        # The build log is a file; the test log is on stdout.
        logs = [p.read_text(errors="replace")[:20_000] for p in _made(root, "*.log", *([task["tree"].resolve()] if task.get("tree") else []))]
        text = "\n".join([*logs, text])
        for path in (root, VENV, Path(sys.base_prefix).resolve()):
            text = text.replace(str(path), "")
        built = any(root.rglob("sim.vvp"))
        failed_at = re.search(r"^\s*([\d.]+)(fs|ps|ns|us|ms|s) WARNING .*?(?:assert|Error|FAILED|failed|Traceback)", text, re.M)
        dumps = sorted(_made(root, "*.fst"), key=lambda p: p.stat().st_mtime) if waves else []
        wave = waveform(dumps[-1], failed_at) if dumps else ""
        broken = re.search(r"^.*(?:error|sorry): .*$|syntax error|I give up", text, re.M)
    if code == 0:
        status = "pass"
    elif code is None or re.search(r"SystemExit: -(?:24|9)\b|exit status -(?:24|9)\b|SIGXCPU", text):
        status = "timeout"
    else:
        status = "compile_error" if broken and not built else "wrong_output"
    return {"status": status, "log": text, "wave": wave}



UNIT = {"fs": 1, "ps": 10**3, "ns": 10**6, "us": 10**9, "ms": 10**12, "s": 10**15}


def waveform(path: Path, failed_at: re.Match | None, columns: int = 24, rows: int = 45) -> str:
    """The last value changes of the top module before the first failed check, one line per signal."""
    if path.stat().st_size > 50_000_000:
        return ""
    end = float(failed_at[1]) * UNIT[failed_at[2]] if failed_at else float("inf")
    names, values, history = {}, {}, []
    depth, scale, now = 0, 1, 0
    with open(path, errors="replace") as lines:
        text = iter(lines)
        for line in text:
            words = line.split()
            if not words:
                continue
            if words[0] == "$timescale":
                spec = "".join(words[1:]) + ("" if "$end" in line else next(text, ""))
                found = re.search(r"(\d+)\s*(fs|ps|ns|us|ms|s)", spec)
                scale = int(found[1]) * UNIT[found[2]] if found else 1
            elif words[0] == "$scope":
                depth += 1
            elif words[0] == "$upscope":
                depth -= 1
            elif words[0] == "$var" and depth == 1 and words[1] in ("wire", "reg", "logic", "integer"):
                names.setdefault(words[3], words[4])
            elif words[0][0] == "#":
                if values:
                    history.append((now, dict(values)))
                    del history[:-columns]
                if not words[0][1:].isdigit():  # A killed simulation can leave a half-written last line.
                    continue
                now = int(words[0][1:]) * scale
                if now > end:
                    break
            elif words[0][0] in "bB" and len(words) == 2:
                if words[1] in names:
                    values[words[1]] = words[0][1:]
            elif words[0][0] in "01xzXZ" and words[0][1:] in names:
                values[words[0][1:]] = words[0][0]
        else:
            history.append((now, dict(values)))
    history = [h for i, h in enumerate(history) if i == 0 or h[1] != history[i - 1][1]][-columns:]
    if not history:
        return ""

    def short(bits: str | None) -> str:
        if bits is None or set(bits.lower()) <= {"x"}:
            return "x"
        if set(bits) <= {"0", "1"}:
            return format(int(bits, 2), "x")[-20:]
        return bits.lower()[-20:]

    table = [["time_ns", *[f"{t / UNIT['ns']:g}" for t, _ in history]]]
    table += [[name, *[short(v.get(key)) for _, v in history]] for key, name in list(names.items())[:rows]]
    widths = [max(len(row[i]) for row in table) for i in range(len(table[0]))]
    return "\n".join("  ".join(cell.rjust(w) for cell, w in zip(row, widths)) for row in table)
