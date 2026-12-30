"""SiliconLoop on CVDP: write a design, test it, repair it."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from cvdp import MARK, design_files, official_test, setting, targets

MODEL = "claude-haiku-5-5"
VISIBLE_SEEDS = (1, 2)  # Random stimulus the agent may see. Scoring uses other seeds.
SLOTS = threading.BoundedSemaphore(4)
SYSTEM = "You are a senior RTL engineer. You write synthesizable SystemVerilog that Icarus Verilog 13 accepts."


class Model:
    """Claude through the logged-in CLI. Every reply and its listed price is kept on disk, keyed by sample."""

    def __init__(self, folder: Path, cap_usd: float, name: str = MODEL, effort: str = "low"):
        self.folder, self.cap, self.name, self.effort = folder, cap_usd, name, effort
        folder.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        self.spent = sum(json.loads(p.read_text())["cost"] for p in folder.glob("*.json"))

    def ask(self, prompt: str, sample: str) -> dict:
        key = hashlib.sha256(f"{self.name}{self.effort}\n{sample}\n{prompt}".encode()).hexdigest()[:32]
        path = self.folder / f"{key}.json"
        if path.exists():
            return json.loads(path.read_text())
        for _ in range(40):
            if self.spent >= self.cap:
                raise RuntimeError("spend cap reached")
            with SLOTS, tempfile.TemporaryDirectory() as empty:
                try:
                    done = subprocess.run(
                        ["claude", "-p", "--model", self.name, "--setting-sources", "", "--strict-mcp-config",
                         "--tools", "", "--no-session-persistence", "--system-prompt", SYSTEM, "--output-format", "json",
                         *(["--effort", self.effort] if self.effort else [])],
                        input=prompt, cwd=empty, capture_output=True, text=True, timeout=480,
                        env={**os.environ, "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"})
                    reply = json.loads(done.stdout)
                except (subprocess.TimeoutExpired, json.JSONDecodeError):
                    reply = {"is_error": True}
            if not reply.get("is_error") and str(reply.get("result", "")).strip():
                break
            print("model call failed, waiting:", str(reply.get("result", reply))[:200], file=sys.stderr, flush=True)
            time.sleep(20)
        else:
            raise RuntimeError(f"model call failed: {str(reply)[:300]}")
        usage = reply["modelUsage"][self.name]
        saved = {"sample": sample, "text": reply["result"], "cost": usage["costUSD"], "output_tokens": usage["outputTokens"]}
        with self.lock:
            self.spent += reply["total_cost_usd"]
        path.write_text(json.dumps(saved))
        return saved


def code_from(text: str) -> str:
    blocks = re.findall(r"```[\w+-]*\s*\n(.*?)```", text, re.S)
    named = [b.strip() for b in blocks if MARK.match(b.strip())]
    if named:
        return "\n".join(named) + "\n"
    blocks = [b for b in blocks if re.search(r"^\s*(?:module|package)\b", b, re.M)] or blocks
    return (max(blocks, key=len) if blocks else text).strip() + "\n"


def task_prompt(task: dict) -> str:
    files, names = task["input"]["context"], targets(task)
    text = "".join(f"\nFile {name}:\n```\n{files[name]}\n```\n" for name in task["input"].get("shown", files) if files[name])
    if len(names) == 1:
        order = (f"Write the complete contents of the file {names[0]}. Include every module that the file needs. "
                 "Keep the module names, parameters and ports that the specification gives. "
                 "Answer with that one file in a single ```systemverilog block and nothing else.")
    else:
        order = (f"Write the complete contents of these files: {', '.join(names)}. "
                 "Keep the module names, parameters and ports that the specification gives. "
                 "Answer with one ```systemverilog block per file and nothing else. The first line of each block is "
                 "`// FILE: ` and the path, exactly as listed here.")
    return f"{task['input']['prompt']}\n{text}\n{order}"


def test_files(task: dict, limit: int = 40_000) -> str:
    """The user's cocotb tests with the two settings that name the top module and the sources, without the docker files."""
    files = task["harness"]["files"]
    known = [f"{name} = {setting(files, name)}" for name in ("TOPLEVEL", "VERILOG_SOURCES") if setting(files, name)]
    text = "\nTest settings:\n" + "\n".join(known) + "\n" if known else ""
    text += "".join(f"\nTest file {name}:\n```python\n{body}\n```\n" for name, body in files.items()
                    if name.endswith(".py") or f"/{name}" in setting(files, "VERILOG_SOURCES").split())
    return text[:limit]


def failed_check(result: dict) -> str:
    """The first failed check in one line, to see whether two attempts fail in the same way."""
    log = re.sub(r"^.*sorry: constant selects in always_.*$", "", result["log"], flags=re.M)  # a note, not a failure
    found = (re.search(r"^.*\b(?:error|sorry): .*$", log, re.M) or re.search(r"^.*syntax error.*$", log, re.M)
             or re.search(r"^\s*((?:\w*Error|AssertionError)\b.*)$", log, re.M) or re.search(r"^E\s+(.*)$", log, re.M))
    return re.sub(r"\s+", " ", found[0]).strip()[:300] if found else result["status"]


def evidence(task: dict, result: dict) -> str:
    log = result["log"]
    if result["status"] == "compile_error":
        errors = [line for line in log.splitlines() if re.search(r"error|sorry|warning:", line)][:12]
        sources, near = {**task["input"]["context"], **design_files(task, result["design"])}, []
        for name, number in list(dict.fromkeys(re.findall(r"/code/(\S+?\.s?vh?):(\d+):", "\n".join(errors))))[:8]:
            text = sources.get(name, "").splitlines()
            near.append(f"{name}:{number}: {text[int(number) - 1]}" if 0 < int(number) <= len(text) else "")
        return "Icarus Verilog could not build it:\n" + "\n".join(errors) + "\n\nLines named above:\n" + "\n".join(near)
    lines = [line.strip()[:400] for line in log.splitlines()
             if not re.search(r"cocotb\.regression +\*|^\s*\*\*|INFO +(?:gpi|cocotb) |Icarus:runner|^=|site-packages", line)]
    first = next((i for i, line in enumerate(lines) if re.search(r"\bWARNING\b|\bERROR\b|^E  |Traceback", line)), 0)
    text = "Log around the first failed check:\n" + "\n".join(lines[max(0, first - 20):first + 35])[:7000]
    if result["status"] == "timeout":
        text = "The simulation did not finish. Look for a combinational loop or an output the test waits for.\n" + text
    if result.get("wave"):
        text += ("\n\nWaveform of the top module just before that check (hex, one column per time a value changed):\n"
                 + result["wave"][:12_000])
    return text


def repair_prompt(task: dict, attempts: list[dict], tests: bool = True, log: bool = True) -> str:
    history = [a["check"] for a in attempts]
    seen = "".join(f"\n- attempt {i}: {line}" for i, line in enumerate(history, 1)) if log else " not shown."
    if history[-1] in history[:-1]:  # Same failure again: the design is anchored on a wrong idea, so drop it.
        return (task_prompt(task) + (test_files(task) if tests else "") + "\nThe file must pass these tests. "
                f"Earlier versions failed them:{seen}\nStart again from the specification and the tests.")
    return (task_prompt(task) + (test_files(task) if tests else "") +
            f"\nYour last version of {', '.join(targets(task))} failed the project's tests:\n```systemverilog\n{attempts[-1]['design']}```\n\n"
            f"{evidence(task, attempts[-1]) if log else ''}\n\nFailures so far:{seen}\n\n"
            "Find the cause before you write. Compare what the check expected with the waveform, cycle by cycle, and work out "
            "the exact timing, names, widths and reset the tests rely on. Where the specification is silent or disagrees, "
            "follow the tests. Implement the general behaviour: never hard-code test values. "
            + ("Then give the complete corrected file in a single ```systemverilog block." if len(targets(task)) == 1 else
               "Then give every complete corrected file, one ```systemverilog block each, starting with its `// FILE: ` line."))


def attempt(model: Model, task: dict, prompt: str, sample: str, waves: bool = False) -> dict:
    reply = model.ask(prompt, sample)
    design = code_from(reply["text"])
    for seed in VISIBLE_SEEDS:
        result = official_test(task, design, seed, waves)
        if result["status"] != "pass":
            break
    return {"design": design, "cost": reply["cost"], "check": failed_check(result), **result}


def solve(model: Model, task: dict, tries: int = 5, tests: bool = True, log: bool = True,
          waves: bool = True, tests_first: bool = False) -> list[dict]:
    """Write from the specification, test, and repair until the visible run passes or the tries run out."""
    prompt, name = task_prompt(task), "first"
    if tests_first:
        prompt, name = prompt + test_files(task) + "\nThe file must pass these tests.", "tests"
    attempts = [attempt(model, task, prompt, f"{task['id']}:{name}:0", waves)]
    while attempts[-1]["status"] != "pass" and len(attempts) < tries:
        prompt = repair_prompt(task, attempts, tests, log)
        attempts.append(attempt(model, task, prompt, f"{task['id']}:{'t' if tests_first else ''}repair:{len(attempts)}", waves))
    return attempts


def second_opinion(model: Model, task: dict, design: str) -> dict:
    """Do the tests settle this design? Write a second one apart from it, then look for a place where the two differ.

    trusted is True when both pass the visible tests and print the same outputs under new stimulus."""
    others = solve(model, task, tests_first=True)
    result = {"attempts": others, "cost": sum(a["cost"] for a in others), "printed": [], "differences": [], "stimulus": ""}
    if others[-1]["status"] != "pass" or official_test(task, design, VISIBLE_SEEDS[0], True)["status"] != "pass":
        return {**result, "trusted": False, "why": "one of the two fails the visible tests"}
    if others[-1]["design"] == design:
        return {**result, "trusted": True, "why": "the two designs are the same text"}
    files = task["harness"]["files"]
    name = next(n for n, text in files.items() if n.endswith(".py") and "@cocotb.test" in text)
    reply = model.ask(
        task_prompt(task).rsplit("\nWrite the complete contents", 1)[0] + test_files(task) +
        f"\nTwo engineers wrote this design. Both pass the tests above, which cover only part of the description. Write a new version of {name} that shows where the two designs behave differently. "
        "It drives the parts of the description that the tests above do not reach: every mode, corner value, reset in the middle of work, back to back requests, stalls, aborts, several parameter values if the runner allows it. "
        "Keep the way the tests above drive reset, clock, handshakes and sampling. Use 4 to 10 separate @cocotb.test() functions. Assert nothing. Never wait without a limit: bound every wait by a number of clock cycles. "
        "At each point of interest call dut._log.info(f\"PROBE <scenario> cycle <n> inputs <...> outputs <name>={dut.<name>.value} ...\"), at most 40 lines per test. Read only ports, not internal signals. cocotb 2.0. "
        "Answer with that one file in a single ```python block.", f"{task['id']}:probe")
    result["cost"] += reply["cost"]
    blocks = re.findall(r"```(?:python)?\s*\n(.*?)```", reply["text"], re.S)
    if not blocks:
        return {**result, "trusted": False, "why": "no stimulus was written"}
    result["stimulus"] = max(blocks, key=len)
    probe, runs = {**task, "harness": {"files": {**files, name: result["stimulus"]}}}, []
    for one in (design, others[-1]["design"]):
        run = official_test(probe, one, VISIBLE_SEEDS[0])
        runs.append((run["status"], [line[line.index("PROBE"):][:400] for line in run["log"].splitlines() if "PROBE" in line]))
    (status_a, lines_a), (status_b, lines_b) = runs
    result["printed"] = [len(lines_a), len(lines_b)]
    result["differences"] = [pair for pair in zip(lines_a, lines_b) if pair[0] != pair[1]]
    if not lines_a and not lines_b:
        return {**result, "trusted": False, "why": "the stimulus did not run"}
    if result["differences"] or runs[0] != runs[1]:
        return {**result, "trusted": False, "why": "the two designs behave differently"}
    return {**result, "trusted": True, "why": "the two designs printed the same outputs"}


def blind(model: Model, task: dict, money: float, tests: bool = False, most: int = 12) -> list[dict]:
    """Repeat one prompt until a visible pass. A task that keeps failing gets at least `money`."""
    prompt = task_prompt(task) + (test_files(task) + "\nThe file must pass these tests." if tests else "")
    attempts = []
    while not attempts or (attempts[-1]["status"] != "pass" and sum(a["cost"] for a in attempts) < money
                           and len(attempts) < most):
        attempts.append(attempt(model, task, prompt, f"{task['id']}:{'tests' if tests else 'first'}:{len(attempts)}"))
    return attempts
