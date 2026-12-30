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
SCORING_SEEDS = (101, 102)  # The loop only ever sees seeds 1 and 2.
# The dataset's NOTICE gives no licence for the code behind these tasks, so the designs written for them are not saved here.
NO_LICENCE = ("cvdp_copilot_32_bit_Brent_Kung_PP_adder_0001", "cvdp_copilot_vga_controller_0001", "cvdp_copilot_vga_controller_0006")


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
            ("half_hidden", half, "half_loop", ("one", "half_blind", "half_loop")))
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


def five_calls(model: Model, data: Path) -> None:
    """Added after the final run: the best simple rival with the loop's limit of five calls, not its budget.

    Saved replies stay. A task it had not passed gets the calls it was missing, now with the name of the top module too.
    Cheapest tasks first. If the money ends, the rest counts as passed for the rival."""
    saved = json.loads(gzip.decompress((DATA / "final.json.gz").read_bytes()))
    rows = saved["rows"]
    tasks = {t["id"]: t for t in load_tasks(data, [r["id"] for r in rows])}
    price = lambda row: (cell := row["arms"]["tests_blind"])["cost"] / len(cell["attempts"]) * (5 - len(cell["attempts"]))
    for row in sorted(rows, key=price):
        old, task = row["arms"]["tests_blind"], tasks[row["id"]]
        tries, scores, assumed = list(old["attempts"]), old["scores"], False
        prompt = task_prompt(task) + test_files(task) + "\nThe file must pass these tests."
        try:
            while tries[-1]["status"] != "pass" and len(tries) < 5:
                one = attempt(model, task, prompt, f"{task['id']}:tests:{len(tries)}")
                tries.append({k: one[k] for k in ("status", "check", "cost", "design")})
                scores = [official_test(task, one["design"], seed)["status"] for seed in SCORING_SEEDS]
        except RuntimeError as error:
            print(row["id"], error)
            assumed = True
        row["arms"]["tests_blind_5"] = {"passed": assumed or set(scores) == {"pass"}, "assumed": assumed, "scores": scores,
                                        "cost": round(sum(a["cost"] for a in tries), 6), "attempts": tries}
        if len(tries) > len(old["attempts"]) or assumed:
            print(row["id"], len(tries), scores, "assumed" if assumed else "", round(model.spent, 3), flush=True)
    saved["summary"] = summary(rows)
    (DATA / "final.json.gz").write_bytes(gzip.compress(json.dumps(saved).encode(), mtime=0))
    print(json.dumps(saved["summary"], indent=1))


def again(model: Model, thinker: Model, data: Path, out: Path, jobs: int) -> None:
    """Two checks on the finished result. Neither changes the table or the method.

    second_run: the loop and the best simple rival once more on the tasks of 40 random designs, all calls new.
    medium: each method at medium effort on the tasks it failed in the first run."""
    first = json.loads(gzip.decompress((DATA / "final.json.gz").read_bytes()))["rows"]
    tasks = {t["id"]: t for t in load_tasks(data, [r["id"] for r in first])}
    methods = {"loop": solve, "tests_blind_5": lambda m, t: blind(m, t, float("inf"), tests=True, most=5)}

    def one(job):
        kind, row, arms = job
        path = out / f"{kind}-{row['id']}.json"
        if path.exists():
            return json.loads(path.read_text())
        task, result = tasks[row["id"]], {"id": row["id"], "design": row["design"], "arms": {}}
        for arm in arms:
            try:
                tries = methods[arm](thinker if kind == "medium" else model, task)
            except RuntimeError as error:
                if kind != "medium" or thinker.spent >= thinker.cap:
                    raise
                result["arms"][arm] = {"passed": False, "no_answer": str(error)[:200], "cost": 0, "attempts": []}
                continue
            scores = [official_test(task, tries[-1]["design"], seed)["status"] for seed in SCORING_SEEDS]
            result["arms"][arm] = {"passed": set(scores) == {"pass"}, "scores": scores,
                                   "cost": round(sum(a["cost"] for a in tries), 6), "design": tries[-1]["design"],
                                   "attempts": [{k: a[k] for k in ("status", "check", "cost")} for a in tries]}
        path.write_text(json.dumps(result))
        print(kind, row["id"], {arm: cell["passed"] for arm, cell in result["arms"].items()},
              round(model.spent + thinker.spent, 2), flush=True)
        return result

    plan = [("medium", r, [arm for arm in methods if not r["arms"][arm]["passed"]]) for r in first]
    drawn = random.Random(2).sample(sorted({r["design"] for r in first}), 40)
    plan = [job for job in plan if job[2]] + [("second_run", r, list(methods)) for r in first if r["design"] in drawn]
    with ThreadPoolExecutor(jobs) as pool:
        results = list(pool.map(one, plan))
    saved = {kind: [r for job, r in zip(plan, results) if job[0] == kind] for kind in ("second_run", "medium")}
    for row in saved["second_run"]:
        if row["id"] in NO_LICENCE:
            for cell in row["arms"].values():
                cell["design"] = ""
    saved["summary"] = again_summary(first, saved)
    (DATA / "again.json.gz").write_bytes(gzip.compress(json.dumps(saved).encode(), mtime=0))
    print(json.dumps(saved["summary"], indent=1))


def again_summary(first: list[dict], saved: dict) -> dict:
    arms, second = ("loop", "tests_blind_5"), saved["second_run"]
    count = lambda rows, arm: sum(r["arms"][arm]["passed"] for r in rows if arm in r["arms"])
    cost = lambda rows, arm: round(sum(r["arms"][arm]["cost"] for r in rows if arm in r["arms"]), 3)
    rescued = {r["id"]: r["arms"]["tests_blind_5"] for r in saved["medium"] if "tests_blind_5" in r["arms"]}
    longer = [{"design": r["design"], "arms": {"loop": r["arms"]["loop"], "rival": rescued.get(r["id"], r["arms"]["tests_blind_5"])}}
              for r in first]
    rival = {"passed": count(longer, "rival"), "cost_usd": round(cost(first, "tests_blind_5") + cost(saved["medium"], "tests_blind_5"), 3),
             "loop_minus_this_95": interval(longer, "loop", "rival")}
    first = [{r["id"]: r for r in first}[r["id"]] for r in second]
    return {"tasks": len(second), "designs": len({r["design"] for r in second}),
            "first_run_same_tasks": {arm: {"passed": count(first, arm), "cost_usd": cost(first, arm)} for arm in arms},
            "second_run": {arm: {"passed": count(second, arm), "cost_usd": cost(second, arm)} for arm in arms},
            "changed_verdict": {arm: sum(a["arms"][arm]["passed"] != b["arms"][arm]["passed"] for a, b in zip(first, second, strict=True))
                                for arm in arms},
            "rival_low_then_medium_all_tasks": rival,
            "medium_on_first_run_failures": {arm: {"tasks": sum(arm in r["arms"] for r in saved["medium"]),
                                                   "passed": count(saved["medium"], arm), "cost_usd": cost(saved["medium"], arm)}
                                             for arm in arms}}


def recheck(data: Path, jobs: int) -> None:
    """Run the saved final designs of the loop and its strongest rival again. No model needed."""
    rows = json.loads(gzip.decompress((DATA / "final.json.gz").read_bytes()))["rows"]
    rows = [row for row in rows if row["id"] not in NO_LICENCE]  # Their code is not in the repo.
    tasks = load_tasks(data, [row["id"] for row in rows])

    def verdicts(pair):
        row, task = pair
        return [(arm, [official_test(task, row["arms"][arm]["attempts"][-1]["design"], seed)["status"] for seed in SCORING_SEEDS],
                 row["arms"][arm]["scores"]) for arm in ("tests_blind", "tests_blind_5", "loop")]

    passed, changed = defaultdict(int), []
    with ThreadPoolExecutor(jobs) as pool:
        for row, results in zip(rows, pool.map(verdicts, zip(rows, tasks))):
            for arm, now, saved in results:
                passed[arm] += set(now) == {"pass"}
                if now != saved:
                    changed.append((row["id"], arm, saved, now))
    print(len(rows), "tasks,", dict(passed), "changed verdicts:", changed or "none")
    hint = json.loads((DATA / "cast_hint.json").read_text())["runs"]  # The rival's two extra passes with a warning.
    for task, run in zip(load_tasks(data, [run["id"] for run in hint]), hint):
        print(run["id"], [official_test(task, run["design"], seed)["status"] for seed in SCORING_SEEDS])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", choices=("dev", "final"), default="dev")
    parser.add_argument("--data", type=Path, default=DATA / "cvdp_v1.1.0_nonagentic_code_generation_no_commercial.jsonl")
    parser.add_argument("--out", type=Path, help="Folder for one resumable file per task")
    parser.add_argument("--cap", type=float, default=15, help="Stop at this listed cost in USD")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--ablate", action="store_true", help="Remove one part of the loop at a time")
    parser.add_argument("--five-calls", action="store_true", help="Give the best simple rival of the saved final run five calls")
    parser.add_argument("--recheck", action="store_true", help="Run the saved designs again without a model")
    parser.add_argument("--again", action="store_true", help="A second run of the loop and the best simple rival, and medium effort on their failures")
    parser.add_argument("--jobs", type=int, default=4, help="Tasks at the same time for --recheck and --again")
    args = parser.parse_args()
    if args.recheck:
        return recheck(args.data, args.jobs)
    if not args.out:
        parser.error("--out is required")
    ids = json.loads((DATA / "split.json").read_text())[args.split][:args.limit]
    args.out.mkdir(parents=True, exist_ok=True)
    model = Model(args.out / "replies", args.cap)
    if args.again:
        return again(model, Model(args.out / "medium", 2, effort="medium", patience=2), args.data, args.out, args.jobs)
    if args.five_calls:
        return five_calls(model, args.data)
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
