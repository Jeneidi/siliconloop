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

from cvdp import left_empty, official_test, target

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
                        input=prompt, cwd=empty, capture_output=True, text=True, timeout=900,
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
    blocks = [b for b in blocks if re.search(r"^\s*(?:module|package)\b", b, re.M)] or blocks
    return (max(blocks, key=len) if blocks else text).strip() + "\n"


def task_prompt(task: dict) -> str:
    files = "".join(f"\nFile {name}:\n```\n{text}\n```\n" for name, text in task["input"]["context"].items() if text)
    others = "".join(f"{name} stays empty, so put its modules in this file too. " for name in left_empty(task))
    return (f"{task['input']['prompt']}\n{files}\n"
            f"Write the complete contents of the file {target(task)}. Include every module that the file needs. {others}"
            "Keep the module names, parameters and ports that the specification gives. "
            "Answer with that one file in a single ```systemverilog block and nothing else.")


def test_files(task: dict, limit: int = 40_000) -> str:
    """The user's cocotb tests, without the docker and runner plumbing."""
    text = "".join(f"\nTest file {name}:\n```python\n{body}\n```\n" for name, body in task["harness"]["files"].items()
                   if name.endswith(".py"))
    return text[:limit]


def failed_check(result: dict) -> str:
    """The first failed check in one line, to see whether two attempts fail in the same way."""
    log = re.sub(r"^.*sorry: constant selects in always_.*$", "", result["log"], flags=re.M)  # a note, not a failure
    found = (re.search(r"^.*\b(?:error|sorry): .*$", log, re.M) or re.search(r"^.*syntax error.*$", log, re.M)
             or re.search(r"^\s*((?:\w*Error|AssertionError)\b.*)$", log, re.M) or re.search(r"^E\s+(.*)$", log, re.M))
    return re.sub(r"\s+", " ", found[0]).strip()[:300] if found else result["status"]


def evidence(result: dict) -> str:
    log = result["log"]
    if result["status"] == "compile_error":
        errors = [line for line in log.splitlines() if re.search(r"error|sorry|warning:", line)][:12]
        source, near = result["design"].splitlines(), []
        for number in sorted({int(n) for line in errors for n in re.findall(r"\.s?vh?:(\d+):", line)})[:8]:
            near.append(f"{number}: {source[number - 1]}" if number <= len(source) else "")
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
            f"\nYour last version of {target(task)} failed the project's tests:\n```systemverilog\n{attempts[-1]['design']}```\n\n"
            f"{evidence(attempts[-1]) if log else ''}\n\nFailures so far:{seen}\n\n"
            "Find the cause before you write. Compare what the check expected with the waveform, cycle by cycle, and work out "
            "the exact timing, names, widths and reset the tests rely on. Where the specification is silent or disagrees, "
            "follow the tests. Implement the general behaviour: never hard-code test values. "
            "Then give the complete corrected file in a single ```systemverilog block.")


def attempt(model: Model, task: dict, prompt: str, sample: str, waves: bool = False) -> dict:
    reply = model.ask(prompt, sample)
    design = code_from(reply["text"])
    for seed in VISIBLE_SEEDS:
        result = official_test(task, design, seed, waves)
        if result["status"] != "pass":
            break
    return {"design": design, "cost": reply["cost"], "check": failed_check(result), **result}


def solve(model: Model, task: dict, tries: int = 5, tests: bool = True, log: bool = True,
          waves: bool = True) -> list[dict]:
    """Write from the specification, test, and repair until the visible run passes or the tries run out."""
    attempts = [attempt(model, task, task_prompt(task), f"{task['id']}:first:0", waves)]
    while attempts[-1]["status"] != "pass" and len(attempts) < tries:
        prompt = repair_prompt(task, attempts, tests, log)
        attempts.append(attempt(model, task, prompt, f"{task['id']}:repair:{len(attempts)}", waves))
    return attempts


def blind(model: Model, task: dict, money: float, tests: bool = False, most: int = 12) -> list[dict]:
    """Repeat one prompt until a visible pass. A task that keeps failing gets at least `money`."""
    prompt = task_prompt(task) + (test_files(task) + "\nThe file must pass these tests." if tests else "")
    attempts = []
    while not attempts or (attempts[-1]["status"] != "pass" and sum(a["cost"] for a in attempts) < money
                           and len(attempts) < most):
        attempts.append(attempt(model, task, prompt, f"{task['id']}:{'tests' if tests else 'first'}:{len(attempts)}"))
    return attempts
