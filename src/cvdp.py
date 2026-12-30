"""Run NVIDIA CVDP tasks: one design file in, one cocotb verdict out."""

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
    return re.sub(r"_\d+$", "", task_id.removeprefix("cvdp_copilot_"))


def load_tasks(path: Path, ids: list[str]) -> list[dict]:
    wanted = set(ids)
    with open(path) as lines:
        found = {task["id"]: task for task in map(json.loads, lines) if task["id"] in wanted}
    return [found[i] for i in ids]


def target(task: dict) -> str:
    """The file to write. A few tasks name several files: the first one then holds all the modules."""
    return next(iter(task["output"]["context"]))


def left_empty(task: dict) -> list[str]:
    return list(task["output"]["context"])[1:]


def hide_half(task: dict) -> dict | None:
    """Split a task's cocotb tests in two and delete every second one from the files the agent sees.

    None when the task has only one test. Scoring still runs the full set."""
    files, tests = dict(task["harness"]["files"]), []
    for name, text in files.items():
        if name.endswith(".py") and "cocotb.test" in text:
            for node in ast.parse(text).body:
                if isinstance(node, ast.AsyncFunctionDef) and any(
                        ast.unparse(d).startswith("cocotb.test") for d in node.decorator_list):
                    tests.append((name, node))
    if len(tests) < 2:
        return None
    for name in {name for name, _ in tests}:
        lines = files[name].splitlines()
        for where, node in tests[1::2]:
            if where == name:
                for i in range(node.decorator_list[0].lineno - 1, node.end_lineno):
                    lines[i] = None
        files[name] = "\n".join(line for line in lines if line is not None) + "\n"
    return {**task, "harness": {"files": files}}


def _sandbox(root: Path) -> list[str]:
    """No network, no writes outside the scratch folder, no reads of the home folder. macOS only."""
    if sys.platform != "darwin":
        return []
    readable = " ".join(f'(subpath "{p}")' for p in {VENV, Path(sys.base_prefix), Path(sys.base_prefix).resolve(),
                                                         Path(sys.executable).resolve().parents[1]})
    profile = (f'(version 1)(allow default)(deny network*)(deny file-write*)'
               f'(allow file-write* (subpath "{root}") (literal "/dev/null") (literal "/dev/tty"))'
               f'(deny file-read* (subpath "/Users"))(allow file-read-metadata (subpath "/Users"))(allow file-read* {readable})')
    return ["/usr/bin/sandbox-exec", "-p", profile]


def run_limited(command: list[str], cwd: Path, env: dict, seconds: int) -> tuple[int | None, str]:
    """Limit CPU seconds, not wall time, so a busy machine cannot change a verdict. The group dies together."""
    limited = ["/bin/sh", "-c", f'ulimit -t {seconds}; exec "$@"', "sh", *command]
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


def _run_tests(task: dict, design: str, seed: int, waves: bool, seconds: int) -> dict:
    with SLOTS, tempfile.TemporaryDirectory(prefix="siliconloop-") as scratch:
        root = Path(scratch).resolve()
        empty = {name: f"// Everything is in {target(task)}\n" for name in left_empty(task)}
        files = {**task["input"]["context"], **empty, target(task): design}
        for name, text in files.items():
            path = root / "code" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        relocate = lambda text: re.sub(r"(?<![\w.}/])/(code|src)(?=[/\s\"':]|$)", lambda m: f"{root}/{m[1]}", text)
        for name, text in task["harness"]["files"].items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(relocate(text))
        rundir = root / "code/rundir"
        rundir.mkdir(parents=True)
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
            [*_sandbox(root), sys.executable, "-c", LAUNCH, str(seed),
             "-p", "no:cacheprovider", "--tb=short", "-s", "-v", "-x", *[f"{root}{t}" for t in tests]], rundir, env, seconds)
        # The build log is a file; the test log is on stdout.
        logs = [p.read_text(errors="replace")[:20_000] for p in sorted(root.rglob("*.log"))]
        text = "\n".join([*logs, text])
        for path in (root, VENV, Path(sys.base_prefix).resolve()):
            text = text.replace(str(path), "")
        built = any(root.rglob("sim.vvp"))
        failed_at = re.search(r"^\s*([\d.]+)(fs|ps|ns|us|ms|s) WARNING .*?(?:assert|Error|FAILED|failed|Traceback)", text, re.M)
        dumps = sorted(root.rglob("*.fst"), key=lambda p: p.stat().st_mtime) if waves else []
        wave = waveform(dumps[-1], failed_at) if dumps else ""
        broken = re.search(r"^.*(?:error|sorry): .*$|syntax error|I give up", text, re.M)
    if code == 0:
        status = "pass"
    elif code is None or re.search(r"SystemExit: -24|exit status -24|SIGXCPU", text):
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
