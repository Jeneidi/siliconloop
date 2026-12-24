"""Run a bounded Claude plus Icarus Verilog evaluation."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
import tempfile
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from threading import Lock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from siliconloop import as_dict, extract_top_module, judge, load_problems, pass_rate, patch_icarus13_testbench, simulator_tool


SELECTION_RULE = (
    "Compatible problems are ranked before any model call by score = 100 * FSM indicator "
    "+ 50 * sequential indicator + 10 * temporal/state keyword count + prompt line count "
    "+ 0.5 * reference line count + 0.25 * testbench line count. Ties use problem ID. "
    "FSM indicators are state machine, FSM, Moore, Mealy, or transition table. Sequential "
    "indicators are posedge, clock, reset, sequential, flip-flop, latch, counter, or timer."
)
FSM_TERMS = ("state machine", "fsm", "moore", "mealy", "transition table")
SEQUENTIAL_TERMS = ("posedge", "clock", "reset", "sequential", "flip-flop", "latch", "counter", "timer")
TEMPORAL_TERMS = ("state", "cycle", "count", "edge", "shift", "delay", "sequence", "ack")


def prompt_for_initial(problem_prompt: str) -> str:
    return f"""You are the RTL implementation agent in SiliconLoop.
Write exactly one standalone SystemVerilog module named TopModule that satisfies the English specification below.
Return only compilable source code, with no Markdown fences and no explanation.
Do not write a testbench, reference module, or wrapper. Use only the ports required by the specification.

English specification:
{problem_prompt}
"""


def prompt_for_retry(problem_prompt: str, candidate: str, feedback: str, retry_number: int) -> str:
    return f"""You are repairing your RTL implementation in SiliconLoop, retry {retry_number}.
Return exactly one complete standalone SystemVerilog module named TopModule and nothing else.
The original English specification is below. The simulator feedback is the only judge evidence you may use.
Do not write a testbench, reference module, or wrapper.

English specification:
{problem_prompt}

Your previous attempt:
{candidate}

Icarus Verilog simulator feedback:
{feedback[:6000]}
"""


def _named_top_ports(testbench: str) -> list[str]:
    match = re.search(r"TopModule\s+top_module1\s*\((.*?)\);", testbench, re.DOTALL)
    if not match:
        return []
    return sorted(set(re.findall(r"\.([A-Za-z_]\w*)\s*(?:\(|,|$)", match.group(1))))


def compatibility_check(problem) -> tuple[bool, str]:
    """Compile the official reference and testbench with a harmless TopModule stub."""
    testbench = patch_icarus13_testbench(problem.test_path.read_text())
    ports = _named_top_ports(testbench)
    if not ports:
        return False, "Could not identify named TopModule ports in the official testbench"
    declarations = ", ".join(f"input wire {port}" for port in ports)
    stub = f"module TopModule({declarations}); endmodule\n"
    with tempfile.TemporaryDirectory(prefix="siliconloop-compat-") as scratch:
        scratch_path = Path(scratch)
        ref_path = scratch_path / "reference.sv"
        test_path = scratch_path / "test.sv"
        stub_path = scratch_path / "stub.sv"
        output_path = scratch_path / "compat.out"
        ref_path.write_text(problem.reference_path.read_text())
        test_path.write_text(testbench)
        stub_path.write_text(stub)
        result = subprocess.run(
            [simulator_tool("iverilog"), "-g2012", "-o", str(output_path), str(stub_path), str(ref_path), str(test_path)],
            capture_output=True,
            text=True,
            timeout=10,
        )
    output = (result.stdout + result.stderr).strip()
    return result.returncode == 0, output


def metadata_score(problem) -> dict:
    prompt = problem.prompt.lower()
    reference = problem.reference_path.read_text()
    testbench = problem.test_path.read_text()
    fsm_hits = sum(prompt.count(term) for term in FSM_TERMS)
    sequential_hits = sum(prompt.count(term) for term in SEQUENTIAL_TERMS)
    temporal_hits = sum(prompt.count(term) for term in TEMPORAL_TERMS)
    fsm_indicator = int(fsm_hits > 0)
    sequential_indicator = int(sequential_hits > 0)
    score = round(
        100 * fsm_indicator
        + 50 * sequential_indicator
        + 10 * temporal_hits
        + len(problem.prompt.splitlines())
        + 0.5 * len(reference.splitlines())
        + 0.25 * len(testbench.splitlines()),
        2,
    )
    return {
        "problem_id": problem.problem_id,
        "title": problem.title,
        "score": score,
        "fsm_indicator": fsm_indicator,
        "sequential_indicator": sequential_indicator,
        "temporal_keyword_count": temporal_hits,
        "prompt_lines": len(problem.prompt.splitlines()),
        "reference_lines": len(reference.splitlines()),
        "testbench_lines": len(testbench.splitlines()),
    }


def select_hardest(problems: list, count: int) -> tuple[list, list[dict], list[dict]]:
    compatible = []
    excluded = []
    for problem in problems:
        ok, output = compatibility_check(problem)
        if ok:
            compatible.append(problem)
        else:
            excluded.append({"problem_id": problem.problem_id, "title": problem.title, "reason": output})
    scored = [metadata_score(problem) for problem in compatible]
    scores_by_id = {row["problem_id"]: row for row in scored}
    ranked = sorted(compatible, key=lambda problem: (-scores_by_id[problem.problem_id]["score"], problem.problem_id))
    selected = ranked[:count]
    return selected, [scores_by_id[problem.problem_id] for problem in selected], excluded


class ClaudeAdapter:
    def __init__(self, model: str, cache_dir: Path | None, max_new_calls: int = 130):
        self.model = model
        self.cache_dir = cache_dir
        if cache_dir:
            cache_dir.mkdir(parents=True, exist_ok=True)
        self.lock = Lock()
        self.actual_calls = 0
        self.cached_calls = 0
        self.max_new_calls = max_new_calls

    def can_make_new_call(self) -> bool:
        return self.actual_calls < self.max_new_calls

    def call(self, prompt: str, sample: str = "") -> tuple[str, bool]:
        request = f"{sample}\n{prompt}" if sample else prompt
        key = hashlib.sha256(f"{self.model}\n{request}".encode()).hexdigest()
        cache_path = self.cache_dir / f"{key}.json" if self.cache_dir else None
        if cache_path and cache_path.exists():
            payload = json.loads(cache_path.read_text())
            self.cached_calls += 1
            return payload["result"], True
        for attempt in range(3):
            with self.lock:
                if not self.can_make_new_call():
                    raise RuntimeError("LLM call budget reached before the evaluation completed")
                self.actual_calls += 1
            try:
                result = self._sample(prompt)
                break
            except (RuntimeError, subprocess.TimeoutExpired, json.JSONDecodeError, KeyError) as exc:
                if attempt == 2:
                    raise
                print(f"Retrying CLI error: {exc}", file=sys.stderr, flush=True)
                time.sleep(2 ** attempt)
        if cache_path:
            cache_path.write_text(json.dumps({"model": self.model, "result": result}, indent=2) + "\n")
        return result, False

    def _sample(self, prompt: str) -> str:
        completed = subprocess.run(
            ["claude", "-p", "--tools", "", "--no-session-persistence",
             "--model", self.model, "--output-format", "json", prompt],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=120,
        )
        if completed.returncode != 0:
            raise RuntimeError(f"Claude CLI failed with exit {completed.returncode}: {completed.stderr[-500:]}")
        payload = json.loads(completed.stdout)
        result = payload["result"]
        if payload.get("is_error") or not isinstance(result, str) or not result.strip():
            raise RuntimeError(f"Claude CLI returned an error: {str(result)[:200]}")
        return result


def check(problem, candidate: str) -> dict:
    return {"candidate": candidate, "judge": as_dict(judge(problem, candidate))}


def initial_row(adapter: ClaudeAdapter, problem) -> dict:
    started = time.perf_counter()
    initial_text, initial_cached = adapter.call(prompt_for_initial(problem.prompt))
    first = check(problem, extract_top_module(initial_text))
    return {
        "problem_id": problem.problem_id,
        "title": problem.title,
        "one_shot_status": first["judge"]["status"],
        "looped_status": first["judge"]["status"],
        "retry_count": 0,
        "fixed_by_retry": False,
        "elapsed_seconds": round(time.perf_counter() - started, 3),
        "initial_response_cached": initial_cached,
        "attempts": [{"attempt": 0, **first}],
    }


def retry(adapter, problem, first, retries, max_retries, feedback=True, repeat=0) -> bool:
    """Append attempts up to the first pass. Return False if the budget ran out."""
    previous = retries[-1] if retries else first
    arm = "feedback" if feedback else "blind"
    while previous["judge"]["status"] != "pass" and len(retries) < max_retries:
        if not adapter.can_make_new_call():
            return False
        number = len(retries) + 1
        if feedback:
            prompt = prompt_for_retry(problem.prompt, previous["candidate"], previous["judge"]["output"], number)
        else:
            prompt = prompt_for_initial(problem.prompt)
        text, _ = adapter.call(prompt, sample=f"{problem.problem_id}:{arm}:{repeat}:{number}")
        previous = {"attempt": number, **check(problem, extract_top_module(text))}
        retries.append(previous)
    return True


def apply_feedback_loop(adapter: ClaudeAdapter, problem_by_id: dict, rows: list[dict], max_retries: int) -> None:
    for row in rows:
        first, *retries = row["attempts"]
        if not retry(adapter, problem_by_id[row["problem_id"]], first, retries, max_retries):
            row["retry_budget_exhausted"] = True
        row["attempts"] = [first, *retries]
        row["retry_count"] = len(retries)
        row["looped_status"] = row["attempts"][-1]["judge"]["status"]
        row["fixed_by_retry"] = row["one_shot_status"] != "pass" and row["looped_status"] == "pass"


def cast_only(candidate: str) -> str:
    """Keep the enum constants and width, relaxing only the type of the state variables."""
    return re.sub(r"typedef enum (logic(?:\s*\[\d+:0\])?)\s*(\{[^}]+\}) state_t;",
                  r"typedef enum \1 \2 constants_t;\n    typedef \1 state_t;", candidate, count=1)


def rejudge(published: dict, problems: dict) -> list[dict]:
    rows = []
    for old in published["rows"]:
        problem = problems[old["problem_id"]]
        attempts = [{"attempt": i, **check(problem, a["candidate"])} for i, a in enumerate(old["attempts"])]
        first = attempts[0]
        row = {"problem_id": problem.problem_id, "initial": first, "feedback": [attempts[1:]], "blind": []}
        if first["judge"]["status"] == "timeout":
            source = problem.reference_path.read_text().replace("module RefModule", "module TopModule", 1)
            row["reference"] = check(problem, source)
        if "requires an explicit cast" in first["judge"]["output"]:
            row["cast_only"] = check(problem, cast_only(first["candidate"]))
        rows.append(row)
    return rows


CAST_WARNING = (
    "Icarus Verilog may require explicit enum casts in conditional assignments. "
    "Use logic and localparam constants instead of enum state variables.\n"
)


def compare(data: dict, problems: dict, output: Path) -> None:
    # No disk cache for fresh samples. Resume only from recorded, judged attempts.
    adapter = ClaudeAdapter(data["model"], None, 180)
    adapter.actual_calls = data.get("new_calls", 0)
    data["cast_warning"] = CAST_WARNING

    def evaluate(row):
        problem = problems[row["problem_id"]]
        if arm == "warning":
            if arm not in row:
                response, _ = adapter.call(prompt_for_initial(problem.prompt) + CAST_WARNING)
                row[arm] = check(problem, extract_top_module(response))
            return
        if len(row[arm]) <= repeat:
            row[arm].append([])
        if not retry(adapter, problem, row["initial"], row[arm][repeat], 2, arm == "feedback", repeat):
            raise RuntimeError("Incomplete comparison: call budget exhausted")

    for arm, repeat in [("blind", 0), ("feedback", 0), ("blind", 1), ("feedback", 1), ("warning", 0)]:
        try:
            with ThreadPoolExecutor(max_workers=6) as pool:
                list(pool.map(evaluate, data["rows"]))
        finally:
            data["new_calls"] = adapter.actual_calls
            output.write_text(json.dumps(data, indent=2) + "\n")
        print(f"{arm} repeat={repeat} calls={adapter.actual_calls}", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run SiliconLoop's bounded agentic Verilog experiment.")
    parser.add_argument("--data-dir", type=Path, default=Path("data/verilog_eval"))
    parser.add_argument("--output", type=Path, default=Path("site/data/results.json"))
    parser.add_argument("--cache-dir", type=Path, default=Path("data/claude_cache"))
    parser.add_argument("--problems", type=int, default=60)
    parser.add_argument("--retries", type=int, default=2)
    parser.add_argument("--model", default="claude-haiku-5-5")
    parser.add_argument("--compare", type=Path, help="Rejudge --output and write paired controls to a new file")
    args = parser.parse_args()

    problems = load_problems(args.data_dir)
    if not problems:
        raise SystemExit(f"No complete VerilogEval problems found in {args.data_dir}")
    try:
        for name in ("iverilog", "vvp"):
            simulator_tool(name)
    except FileNotFoundError as exc:
        parser.error(str(exc))
    if args.compare:
        if args.compare.exists():
            raise SystemExit("Choose a new comparison file to preserve recorded results.")
        published = json.loads(args.output.read_text())
        by_id = {p.problem_id: p for p in problems}
        data = dict(model=published["model"], recorded_on=str(datetime.now().date()), rows=rejudge(published, by_id))
        compare(data, by_id, args.compare)
        return
    selected, selection, excluded = select_hardest(problems, args.problems)
    if len(selected) < args.problems:
        raise SystemExit(f"Only {len(selected)} compatible problems found, requested {args.problems}")
    problem_by_id = {problem.problem_id: problem for problem in selected}
    adapter = ClaudeAdapter(args.model, args.cache_dir, max_new_calls=130)

    started = time.perf_counter()
    rows = []
    print(f"selection={','.join(problem.problem_id for problem in selected)}", flush=True)
    for problem in selected:
        print(f"one_shot problem={problem.problem_id}", flush=True)
        rows.append(initial_row(adapter, problem))
    apply_feedback_loop(adapter, problem_by_id, rows, args.retries)
    elapsed_seconds = round(time.perf_counter() - started, 3)

    one_shot = [{"status": row["one_shot_status"]} for row in rows]
    looped = [{"status": row["looped_status"]} for row in rows]
    one_shot_breakdown = Counter(row["one_shot_status"] for row in rows)
    looped_breakdown = Counter(row["looped_status"] for row in rows)
    replay_row = next((row for row in rows if row["fixed_by_retry"]), None)
    if replay_row is None:
        replay_row = next((row for row in rows if row["one_shot_status"] != "pass"), rows[0])
    replay = dict(replay_row)
    replay["prompt"] = problem_by_id[replay_row["problem_id"]].prompt
    replay["replay_note"] = (
        "Natural run evidence: the first candidate failed and the next candidate passed after simulator feedback."
        if replay_row["fixed_by_retry"]
        else "This run had no natural one-shot failure fixed by feedback. The displayed attempts are real failures from the selected run."
    )
    output = {
        "project": "SiliconLoop",
        "recorded_with": f"Claude Haiku 5.5 via Claude Code, {datetime.now().date().isoformat()}",
        "model": args.model,
        "dataset": "NVlabs VerilogEval dataset_spec-to-rtl",
        "dataset_target_problems": 156,
        "compatible_problem_count": len(problems) - len(excluded),
        "excluded_compatibility_problems": excluded,
        "selection_rule": SELECTION_RULE,
        "selected_problem_count": len(selected),
        "selection": selection,
        "max_retries": args.retries,
        "one_shot_pass_rate": pass_rate(one_shot),
        "looped_pass_rate": pass_rate(looped),
        "one_shot_passes": sum(row["status"] == "pass" for row in one_shot),
        "looped_passes": sum(row["status"] == "pass" for row in looped),
        "evaluated_attempts": len(rows),
        "fixed_by_retries": sum(row["fixed_by_retry"] for row in rows),
        "one_shot_failure_breakdown": dict(sorted(one_shot_breakdown.items())),
        "looped_failure_breakdown": dict(sorted(looped_breakdown.items())),
        "elapsed_seconds": elapsed_seconds,
        "mean_seconds_per_problem": round(sum(row["elapsed_seconds"] for row in rows) / len(rows), 3),
        "direct_api_cost_usd": 0,
        "llm_calls_used": adapter.actual_calls + adapter.cached_calls,
        "llm_calls_executed": adapter.actual_calls,
        "llm_cache_hits": adapter.cached_calls,
        "new_call_budget": adapter.max_new_calls,
        "retry_budget_exhausted": any(row.get("retry_budget_exhausted") for row in rows),
        "rows": rows,
        "replay": replay,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(output, indent=2) + "\n")
    print(json.dumps({key: output[key] for key in ("one_shot_pass_rate", "looped_pass_rate", "fixed_by_retries", "llm_calls_used", "llm_calls_executed", "elapsed_seconds")}, indent=2))


if __name__ == "__main__":
    main()
