"""Compare one try, equal-money blind retries, the 2026-10 loop and the current loop on CVDP tasks."""

from __future__ import annotations

import argparse
import gzip
import json
import random
import sys
import traceback
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "scripts")]

from agent import Model, attempt, blind, solve, task_prompt, test_files
from cvdp import design_of, hide_half, load_tasks, official_test, targets
from run_experiment import prompt_for_retry

DATA = ROOT / "data/cvdp"
SCORING_SEEDS = (101, 102)  # The loop only ever sees seed 1.


def old_loop(model: Model, task: dict, first: dict, retries: int = 2) -> list[dict]:
    """The method behind the VerilogEval result: the last design plus the first 6,000 characters of raw log."""
    attempts = [first]
    while attempts[-1]["status"] != "pass" and len(attempts) <= retries:
        number = len(attempts)
        prompt = prompt_for_retry(task["input"]["prompt"], attempts[-1]["design"], attempts[-1]["log"], number)
        prompt = prompt.replace("exactly one complete standalone SystemVerilog module named TopModule and nothing else",
                                f"the complete contents of {targets(task)[0]} and nothing else")
        attempts.append(attempt(model, task, prompt, f"{task['id']}:old:{number}"))
    return attempts


def run_task(model: Model, task: dict, out: Path) -> dict:
    path = out / f"{task['id']}.json"
    if path.exists():
        return json.loads(path.read_text())
    loop = solve(model, task)
    money = sum(a["cost"] for a in loop)
    arms = {"loop": loop, "one": loop[:1], "blind": blind(model, task, money), "old": old_loop(model, task, loop[0]),
            "tests_blind": blind(model, task, money, tests=True)}
    arms["tests_one"] = arms["tests_blind"][:1]
    half = hide_half(task)
    if half:
        arms["half_loop"] = solve(model, half)
        arms["half_blind"] = blind(model, half, sum(a["cost"] for a in arms["half_loop"]))
    scored = {}
    row = {"id": task["id"], "design": design_of(task["id"]), "category": task["categories"][0], "arms": {}}
    for arm, attempts in arms.items():
        design = attempts[-1]["design"]
        if design not in scored:
            scored[design] = [official_test(task, design, seed)["status"] for seed in SCORING_SEEDS]
        row["arms"][arm] = {"passed": set(scored[design]) == {"pass"}, "scores": scored[design],
                            "cost": round(sum(a["cost"] for a in attempts), 6),
                            "attempts": [{k: a[k] for k in ("status", "check", "cost", "design")} for a in attempts]}
    path.write_text(json.dumps(row))
    return row


def ablate(model: Model, task: dict, out: Path) -> dict:
    """The full loop, then the loop with one part of the repair prompt taken away."""
    path = out / f"{task['id']}.json"
    if path.exists():
        return json.loads(path.read_text())
    row = {"id": task["id"], "design": design_of(task["id"]), "arms": {}}
    for arm, removed in (("loop", {}), ("no_tests", {"tests": False}), ("no_log_or_waveform", {"log": False}),
                         ("no_waveform", {"waves": False})):
        attempts = solve(model, task, **removed)
        scores = [official_test(task, attempts[-1]["design"], seed)["status"] for seed in SCORING_SEEDS]
        row["arms"][arm] = {"passed": set(scores) == {"pass"}, "cost": round(sum(a["cost"] for a in attempts), 6),
                            "attempts": [{k: a[k] for k in ("status", "check", "cost")} for a in attempts]}
    path.write_text(json.dumps(row))
    return row


def interval(rows: list[dict], new: str, old: str, draws: int = 10_000) -> list[float]:
    """95% range of the paired gain, resampling whole designs because tasks on one design are related."""
    groups = defaultdict(list)
    for row in rows:
        groups[row["design"]].append(row["arms"][new]["passed"] - row["arms"][old]["passed"])
    groups, rng, gains = list(groups.values()), random.Random(0), []
    for _ in range(draws):
        picked = [gain for group in rng.choices(groups, k=len(groups)) for gain in group]
        gains.append(sum(picked) / len(picked))
    gains.sort()
    return [round(gains[int(draws * q)], 4) for q in (0.025, 0.975)]


def summary(rows: list[dict]) -> dict:
    """Every arm on all tasks, then the arms that saw half of the tests on the tasks that have two or more."""
    half = [row for row in rows if "half_loop" in row["arms"]]
    result = {}
    plan = (("all", rows, "loop", ("one", "old", "blind", "tests_one", "tests_blind", "tests_blind_5", "loop")),
            ("half_hidden", half, "half_loop", ("one", "half_blind", "half_tests_blind", "half_tests_blind_5", "half_loop")))
    plan = tuple((name, chosen, new, [arm for arm in arms if chosen and arm in chosen[0]["arms"]]) for name, chosen, new, arms in plan)
    if "no_tests" in rows[0]["arms"]:
        plan = (("parts_removed", rows, "loop", tuple(rows[0]["arms"])),)
    for name, chosen, new, arms in plan:
        part = result[name] = {"tasks": len(chosen), "designs": len({row["design"] for row in chosen}), "arms": {}}
        for arm in arms if chosen else ():
            cells = [row["arms"][arm] for row in chosen]
            part["arms"][arm] = {"passed": sum(c["passed"] for c in cells), "cost_usd": round(sum(c["cost"] for c in cells), 3),
                                 "calls": sum(len(c["attempts"]) for c in cells)}
            if arm != new:
                part["arms"][arm]["loop_minus_this_95"] = interval(chosen, new, arm)
    return result


def stronger_rivals(model: Model, data: Path, out: Path) -> None:
    """Added after the final run: the best simple rival with the loop's limit of five calls, and with half of the tests.

    The saved replies stay. A rival that had not passed gets the calls it was missing, now with the name of the top module too."""
    saved = json.loads(gzip.decompress((DATA / "final.json.gz").read_bytes()))
    tasks = {t["id"]: t for t in load_tasks(data, [r["id"] for r in saved["rows"]])}
    brief = lambda attempts: [{k: a[k] for k in ("status", "check", "cost", "design")} for a in attempts]

    def arm(task, attempts, seen=None):
        design = attempts[-1]["design"]
        scores = seen or [official_test(task, design, seed)["status"] for seed in SCORING_SEEDS]
        return {"passed": set(scores) == {"pass"}, "scores": scores, "cost": round(sum(a["cost"] for a in attempts), 6),
                "attempts": brief(attempts)}

    def one(row):
        path, task, arms = out / f"{row['id']}.json", tasks[row["id"]], row["arms"]
        if path.exists():
            return json.loads(path.read_text())
        old = arms["tests_blind"]
        prompt = lambda t: task_prompt(t) + test_files(t) + "\nThe file must pass these tests."
        tries = [dict(a) for a in old["attempts"]]
        while tries[-1]["status"] != "pass" and len(tries) < 5:
            tries.append(attempt(model, task, prompt(task), f"{task['id']}:tests:{len(tries)}"))
        new = {"tests_blind_5": arm(task, tries, old["scores"] if len(tries) == len(old["attempts"]) else None)}
        if "half_loop" in arms:
            half, money, tries, equal = hide_half(task), arms["half_loop"]["cost"], [], None
            while not tries or (tries[-1]["status"] != "pass" and (len(tries) < 5 or not equal) and len(tries) < 12):
                tries.append(attempt(model, half, prompt(half), f"{task['id']}:tests:{len(tries)}"))
                if not equal and (tries[-1]["status"] == "pass" or sum(a["cost"] for a in tries) >= money):
                    equal = len(tries)
            new["half_tests_blind"] = arm(task, tries[:equal])
            new["half_tests_blind_5"] = arm(task, tries[:5])
        path.write_text(json.dumps(new))
        print(row["id"], {k: v["passed"] for k, v in new.items()}, flush=True)
        return new

    with ThreadPoolExecutor(6) as pool:
        for row, new in zip(saved["rows"], pool.map(one, saved["rows"])):
            row["arms"].update(new)
    saved["summary"] = summary(saved["rows"])
    (DATA / "final.json.gz").write_bytes(gzip.compress(json.dumps(saved).encode(), mtime=0))
    print(json.dumps(saved["summary"], indent=1))


def recheck(data: Path) -> None:
    """Run the saved final designs of the loop and its strongest rival again. No model needed."""
    rows = json.loads(gzip.decompress((DATA / "final.json.gz").read_bytes()))["rows"]
    tasks = load_tasks(data, [row["id"] for row in rows])

    def verdicts(pair):
        row, task = pair
        return [(arm, [official_test(task, row["arms"][arm]["attempts"][-1]["design"], seed)["status"] for seed in SCORING_SEEDS],
                 row["arms"][arm]["scores"]) for arm in ("tests_blind", "loop")]

    passed, changed = defaultdict(int), []
    with ThreadPoolExecutor(4) as pool:
        for row, results in zip(rows, pool.map(verdicts, zip(rows, tasks))):
            for arm, now, saved in results:
                passed[arm] += set(now) == {"pass"}
                if now != saved:
                    changed.append((row["id"], arm, saved, now))
    print(dict(passed), "changed verdicts:", changed or "none")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", choices=("dev", "final"), default="dev")
    parser.add_argument("--data", type=Path, default=DATA / "cvdp_v1.1.0_nonagentic_code_generation_no_commercial.jsonl")
    parser.add_argument("--out", type=Path, help="Folder for one resumable file per task")
    parser.add_argument("--cap", type=float, default=15, help="Stop at this listed cost in USD")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--ablate", action="store_true", help="Remove one part of the loop at a time")
    parser.add_argument("--rivals", action="store_true", help="Add the stronger rivals to the saved final run")
    parser.add_argument("--recheck", action="store_true", help="Run the saved designs again without a model")
    args = parser.parse_args()
    if args.recheck:
        return recheck(args.data)
    if not args.out:
        parser.error("--out is required")
    ids = json.loads((DATA / "split.json").read_text())[args.split][:args.limit]
    args.out.mkdir(parents=True, exist_ok=True)
    model = Model(args.out / "replies", args.cap)
    if args.rivals:
        return stronger_rivals(model, args.data, args.out)
    def run(model, task, out):
        try:
            return (ablate if args.ablate else run_task)(model, task, out)
        except Exception:
            traceback.print_exc()  # The pool would hide it until this task's turn comes.
            raise

    with ThreadPoolExecutor(10) as pool:
        rows = []
        for row in pool.map(lambda task: run(model, task, args.out), load_tasks(args.data, ids)):
            rows.append(row)
            print(len(rows), row["id"], {arm: cell["passed"] for arm, cell in row["arms"].items()}, flush=True)
    result = {"model": model.name, "split": args.split, "summary": summary(rows), "rows": rows}
    (args.out / "result.json").write_text(json.dumps(result, indent=1) + "\n")
    print(json.dumps(result["summary"], indent=1))


if __name__ == "__main__":
    main()
