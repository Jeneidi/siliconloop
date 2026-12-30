"""Write one circuit from your description and your cocotb tests, and repair it until the tests pass.

Exit code 0: every test passed. 1: no design passed. 2: something is wrong with the input or the setup.
The description, the .py files in the test folder and the --source files are sent to Claude."""

from __future__ import annotations

import argparse
import ast
import re
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src")]

from agent import Model, printable, solve, test_files
from cvdp import NoSandbox, official_test

CHECK_SEEDS = (101, 102)  # The loop only ever sees seeds 1 and 2.
SHOWN = 40_000  # Characters of test code that fit in the prompt.
RUNNER = '''import os
from xml.etree import ElementTree
from cocotb_tools.runner import get_runner

def test_design():
    sources, top = os.environ["VERILOG_SOURCES"].split(), os.environ["TOPLEVEL"]
    runner = get_runner("icarus")
    runner.build(sources=sources, includes=[os.path.dirname(sources[-1])], hdl_toplevel=top, always=True, timescale=("1ns", "1ps"))
    results = runner.test(hdl_toplevel=top, test_module=os.environ["TEST_MODULES"].split(","))
    ran = [case for case in ElementTree.parse(results).iter("testcase") if case.find("skipped") is None]
    assert ran, "no cocotb test ran"
'''


class BadInput(Exception):
    pass


def read(path: Path) -> str:
    if path.is_symlink():  # What we read goes to Claude, so a link must not bring in a private file.
        raise BadInput(f"{path} is a link. Put the file itself there.")
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise BadInput(f"Cannot read {path}: {error}") from None


def has_cocotb_test(name: str, text: str) -> bool:
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError) as error:
        raise BadInput(f"The test file {name} is not valid Python: {error}") from None
    return any(ast.unparse(mark).startswith(("cocotb.test", "cocotb.parametrize", "test(", "parametrize("))
               for node in tree.body if isinstance(node, ast.AsyncFunctionDef) for mark in node.decorator_list)


def build_task(spec: Path, tests: Path, top: str, out: Path, sources: list[Path], edit: bool) -> dict:
    """The user's files in the layout of a CVDP task, which is what the loop and the runner take."""
    if not re.fullmatch(r"[A-Za-z_]\w*", top):
        raise BadInput("--top must be the name of a Verilog module.")
    for path in (out, *sources):
        if not re.fullmatch(r"[\w.-]+\.(?:v|sv|vh|svh)", path.name):
            raise BadInput(f"{path.name}: use a name without spaces that ends in .v, .sv, .vh or .svh.")
    if out.suffix not in (".v", ".sv"):
        raise BadInput("--out must end in .v or .sv.")
    names = [path.name for path in (*sources, out)]
    if len(set(names)) < len(names):
        raise BadInput("Two circuit files have the same name.")
    if out.exists() and not edit:
        raise BadInput(f"{out} exists. Use --edit to start from it and replace it when the tests pass.")
    if not read(spec).strip():
        raise BadInput(f"{spec} is empty.")

    folder = tests if tests.is_dir() else tests.parent
    found = [tests] if tests.is_file() else sorted(
        p for p in tests.rglob("*") if p.is_file() and not re.search(r"(?:^|/)(?:\.|__pycache__|sim_build)", str(p.relative_to(tests))))
    if sum(p.stat().st_size for p in found) > 5_000_000:
        raise BadInput(f"{tests} holds more than 5 MB. Point --tests at the folder with the tests only.")
    files = {str(p.relative_to(folder)): read(p) for p in found}
    if "siliconloop_runner.py" in files:
        raise BadInput("Rename siliconloop_runner.py in your tests: that name is used here.")
    modules = [name[:-3] for name, text in files.items()
               if re.fullmatch(r"[A-Za-z_]\w*\.py", name) and has_cocotb_test(name, text)]
    if not modules:
        raise BadInput(f"No cocotb test found in {tests}. It needs a .py file with an `async def` marked @cocotb.test().")

    compiled = [f"/code/rtl/{name}" for name in names if name.endswith((".v", ".sv"))]
    settings = {"TOPLEVEL": top, "VERILOG_SOURCES": " ".join(compiled), "TEST_MODULES": ",".join(modules)}
    context = {f"rtl/{path.name}": read(path) for path in sources}
    if edit:
        context[f"rtl/{out.name}"] = read(out)
    return {"id": top, "input": {"prompt": f"{read(spec).strip()}\n\nThe top module is named `{top}`.", "context": context},
            "output": {"context": {f"rtl/{out.name}": ""}},
            "harness": {"files": {**{f"src/{name}": text for name, text in files.items()}, "src/siliconloop_runner.py": RUNNER,
                                  "src/.env": "".join(f"{k} = {v}\n" for k, v in settings.items()),
                                  "docker-compose.yml": "command : pytest /src/siliconloop_runner.py"}}}


def check_tests(task: dict, top: str) -> None:
    """Before any money is spent: the tests must load, and they must fail on a design that is not done."""
    current = next((text for name, text in task["input"]["context"].items() if name in task["output"]["context"]), "")
    result = official_test(task, current or f"module {top};\nendmodule\n", 1)
    if result["status"] == "pass":
        raise BadInput(f"Your tests already pass with {'the current file' if current else 'an empty module'}, so they cannot "
                       "show whether the work is done. Add a test that fails first.")
    broken = re.search(r"^\W*((?:ModuleNotFound|Import|Syntax|Indentation|Name)Error: .*)$|^.*(no cocotb test ran).*$", result["log"], re.M)
    if broken:
        raise BadInput(f"Your tests do not run: {broken[1] or broken[2]}")


def run(model: Model, task: dict, out: Path, tries: int = 5) -> bool:
    attempts: list[dict] = []

    def report(attempt: dict) -> None:
        attempts.append(attempt)
        verdict = {"pass": "all tests passed", "compile_error": "did not compile", "timeout": "did not finish",
                   "wrong_output": "a test failed"}[attempt["status"]]
        detail = "" if attempt["status"] == "pass" else f": {printable(attempt['check'])[:160]}"
        print(f"Attempt {len(attempts)}: {verdict}{detail} (${attempt['cost']:.4f})", flush=True)

    stopped = ""
    try:
        solve(model, task, tries=tries, report=report)
    except RuntimeError as error:  # The spend cap, or a model that does not answer.
        stopped = f" Stopped early: {printable(error)}."
    cost = f"{len(attempts)} call{'s' * (len(attempts) != 1)}, ${sum(a['cost'] for a in attempts):.4f} at list price."
    if not attempts:
        print(f"No design was written.{stopped}")
        return False
    design, passed = attempts[-1]["design"], attempts[-1]["status"] == "pass"
    if passed:
        passed = all(official_test(task, design, seed)["status"] == "pass" for seed in CHECK_SEEDS)
        if not passed:
            print("It failed when the tests ran again with new random seeds.")
    path = out if passed else out.with_name(f"{out.stem}.failed{out.suffix}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(design, encoding="utf-8")
    if passed:
        print(f"Passed, also with two random seeds it had not seen. Wrote {printable(path)}. {cost}")
    else:
        print(f"NOT DONE: your tests still fail.{stopped} The last design is in {printable(path)}. {cost}")
    return passed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--spec", type=Path, required=True, help="Text file that says what the circuit does")
    parser.add_argument("--tests", type=Path, required=True, help="cocotb test file, or a folder with tests and helpers")
    parser.add_argument("--top", required=True, help="Name of the top module")
    parser.add_argument("--out", type=Path, required=True, help="File to write, .v or .sv")
    parser.add_argument("--source", type=Path, action="append", default=[], help="Circuit file the design uses. Repeat for more, in compile order")
    parser.add_argument("--edit", action="store_true", help="Change the file at --out instead of writing a new one")
    parser.add_argument("--cap", type=float, default=0.25, help="Start no new call after this many dollars at list price (default 0.25)")
    args = parser.parse_args(argv)
    try:
        if not args.cap > 0:
            raise BadInput("--cap must be above 0.")
        task = build_task(args.spec, args.tests, args.top, args.out, args.source, args.edit)
        for program, hint in (("iverilog", "Install Icarus Verilog"), ("claude", "Install the Claude Code CLI and sign in")):
            if not shutil.which(program):
                raise BadInput(f"{program} was not found. {hint}.")
        check_tests(task, args.top)
        if len(test_files(task, 10**9)) > SHOWN:
            print(f"Note: Claude sees only the first {SHOWN:,} characters of your tests. All of them still run.")
    except (BadInput, NoSandbox) as error:
        print(printable(error), file=sys.stderr)
        return 2
    with tempfile.TemporaryDirectory(prefix="siliconloop-replies-") as replies:
        return 0 if run(Model(Path(replies), args.cap, patience=3), task, args.out) else 1


if __name__ == "__main__":
    sys.exit(main())
