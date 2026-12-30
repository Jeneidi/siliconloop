"""Which finished designs can be trusted? Half of the checks are hidden, the full test suite decides.

Three signals on the same designs: the visible tests alone, a second opinion, and the same model asked to review the design."""

from __future__ import annotations

import argparse
import gzip
import json
import random
import re
import sys
import traceback
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "scripts")]

from agent import VISIBLE_SEEDS, Model, blind, solve, task_prompt, test_files
from cvdp import design_of, hide_half, load_tasks, official_test
from run_cvdp import DATA, SCORING_SEEDS, interval

FILES = {"cvdp_copilot": "cvdp_v1.1.0_nonagentic_code_generation_no_commercial.jsonl",
         "cvdp_agentic_heavy": "cvdp_v1.1.0_agentic_heavy_code_generation_no_commercial.jsonl",
         "cvdp_agentic": "cvdp_v1.1.0_agentic_code_generation_no_commercial.jsonl"}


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


def review(model: Model, task: dict, design: str) -> dict:
    """The simple rival: the same model reads everything, thinks harder, and says how sure it is."""
    reply = model.ask(
        task_prompt(task).rsplit("\nWrite the complete contents", 1)[0] + test_files(task) +
        f"\nThis design passes the tests above:\n```systemverilog\n{design}```\n\n"
        "The tests above cover only part of the description. The same author has more tests that check the rest, with exact "
        "values and exact cycles. Check the design against the description one requirement at a time: names, reset values, "
        "latency, corner values, every mode, every parameter value. Look also for points that the description leaves open, "
        "where the author may expect something else. Then say how likely it is that the design passes every hidden test. "
        "Finish with one line: PROBABILITY: <0 to 100>", f"{task['id']}:review", effort="medium")
    found = re.findall(r"PROBABILITY:\W*(\d+)", reply["text"])
    return {"score": int(found[-1]) if found else 50, "cost": reply["cost"], "text": reply["text"]}


def run_task(model: Model, task: dict, out: Path) -> dict | None:
    path = out / f"{task['id']}.json"
    if path.exists():
        return json.loads(path.read_text())
    half = hide_half(task)
    if not half:
        return None
    loop = solve(model, half)
    design = loop[-1]["design"]
    row = {"id": task["id"], "design": design_of(task["id"]), "category": task["categories"][0], "design_text": design,
           "visible": loop[-1]["status"], "loop_cost": sum(a["cost"] for a in loop), "loop_calls": len(loop)}
    if row["visible"] == "pass":
        opinion = second_opinion(model, half, design)
        row["opinion"] = {k: opinion[k] for k in ("trusted", "why", "cost", "printed", "stimulus")}
        row["opinion"]["differences"] = opinion["differences"][:20]
        row["opinion"]["second_design"] = opinion["attempts"][-1]["design"]
        row["review"] = review(model, half, design)
    retries = blind(model, half, money=0, tests=True)  # The first call is the second opinion's first call too.
    while retries[-1]["status"] != "pass" and len(retries) < 5:
        retries = blind(model, half, money=99, tests=True, most=5)
    row["retry"] = {"design": retries[-1]["design"], "visible": retries[-1]["status"], "calls": len(retries), "cost": sum(a["cost"] for a in retries)}
    passes = lambda text: [official_test(task, text, seed)["status"] for seed in SCORING_SEEDS]
    row["scores"], row["retry"]["scores"] = passes(design), passes(retries[-1]["design"])
    row["right"], row["retry"]["right"] = set(row["scores"]) == {"pass"}, set(row["retry"]["scores"]) == {"pass"}
    path.write_text(json.dumps(row))
    return row


def top(rows: list[dict], count: int) -> float:
    """Right designs among the `count` that the review rates highest. Ties share their places."""
    groups, right = defaultdict(list), 0.0
    for row in rows:
        groups[row["review"]["score"]].append(row["right"])
    for score in sorted(groups, reverse=True):
        taken = min(count, len(groups[score]))
        right += taken * sum(groups[score]) / len(groups[score])
        count -= taken
    return right


def shares(rows: list[dict]) -> dict:
    trusted = [r for r in rows if r["opinion"]["trusted"]]
    wrong = [r for r in rows if not r["right"]]
    good = len(trusted) or 1
    return {"trusted": sum(r["right"] for r in trusted) / good, "all": sum(r["right"] for r in rows) / len(rows),
            "review": top(rows, len(trusted)) / good,
            "wrong_caught": sum(not r["opinion"]["trusted"] for r in wrong) / (len(wrong) or 1)}


def summary(rows: list[dict], draws: int = 10_000) -> dict:
    done = [r for r in rows if r["visible"] == "pass"]
    now = shares(done)
    groups = defaultdict(list)
    for row in done:
        groups[row["design"]].append(row)
    groups, rng, gains = list(groups.values()), random.Random(0), defaultdict(list)
    for _ in range(draws):
        one = shares([row for group in rng.choices(groups, k=len(groups)) for row in group])
        for rival in ("all", "review"):
            gains[rival].append(one["trusted"] - one[rival])
        for name in ("trusted", "wrong_caught"):
            gains[name].append(one[name])
    span = lambda values: [round(sorted(values)[int(draws * q)], 4) for q in (0.025, 0.975)]
    trusted = [r for r in done if r["opinion"]["trusted"]]
    first = [r for r in done if r["loop_calls"] == 1]
    cost = lambda values: round(sum(values), 3)
    return {
        "tasks": len(rows), "designs": len({r["design"] for r in rows}), "pass_visible_tests": len(done),
        "right": sum(r["right"] for r in done), "wrong": sum(not r["right"] for r in done),
        "trusted": len(trusted), "trusted_right": sum(r["right"] for r in trusted),
        "wrong_caught": sum(not r["right"] and not r["opinion"]["trusted"] for r in done),
        "right_doubted": sum(r["right"] and not r["opinion"]["trusted"] for r in done),
        "share_right": {k: round(v, 4) for k, v in now.items()},
        "trusted_share_95": span(gains["trusted"]), "wrong_caught_95": span(gains["wrong_caught"]),
        "trusted_minus_all_95": span(gains["all"]), "trusted_minus_review_95": span(gains["review"]),
        "passed_first_time": {"n": len(first), "right": sum(r["right"] for r in first)},
        "cost_usd": {"loop": cost(r["loop_cost"] for r in rows), "second_opinion": cost(r["opinion"]["cost"] for r in done),
                     "review": cost(r["review"]["cost"] for r in done), "retry": cost(r["retry"]["cost"] for r in rows)},
        "unseen_tests": {"loop": sum(r["right"] for r in rows), "retry_with_tests": sum(r["retry"]["right"] for r in rows),
                         "loop_visible": len(done), "retry_visible": sum(r["retry"]["visible"] == "pass" for r in rows),
                         "loop_minus_retry_95": interval([{"design": r["design"], "arms": {
                             "loop": {"passed": r["right"]}, "retry": {"passed": r["retry"]["right"]}}} for r in rows], "loop", "retry")}}


def recheck(folder: Path) -> None:
    """Run the saved designs and the saved stimulus again. No model needed."""
    rows = json.loads(gzip.decompress((DATA / "trust.json.gz").read_bytes()))["rows"]
    tasks = {t["id"]: t for t in load(folder, [r["id"] for r in rows])}

    def again(row):
        found, task = [], tasks[row["id"]]
        if [official_test(task, row["design_text"], s)["status"] for s in SCORING_SEEDS] != row["scores"]:
            found.append((row["id"], "score"))
        stimulus = row.get("opinion", {}).get("stimulus")
        if stimulus:
            files = hide_half(task)["harness"]["files"]
            name = next(n for n, text in files.items() if n.endswith(".py") and "@cocotb.test" in text)
            probe, seen = {**task, "harness": {"files": {**files, name: stimulus}}}, []
            for text in (row["design_text"], row["opinion"]["second_design"]):
                run = official_test(probe, text, 1)
                seen.append((run["status"], [line[line.index("PROBE"):][:400] for line in run["log"].splitlines() if "PROBE" in line]))
            if (seen[0] == seen[1] and bool(seen[0][1])) != row["opinion"]["trusted"]:
                found.append((row["id"], "second opinion"))
        return found

    with ThreadPoolExecutor(2) as pool:
        print(len(rows), "designs, changed:", [x for found in pool.map(again, rows) for x in found] or "none")


def load(folder: Path, ids: list[str]) -> list[dict]:
    part = lambda i: next(start for start in FILES if i.startswith(start))
    return [task for start, name in FILES.items() if (mine := [i for i in ids if part(i) == start])
            for task in load_tasks(folder / name, mine, folder / "repos")]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", choices=("dev", "final"), default="dev")
    parser.add_argument("--data", type=Path, default=DATA)
    parser.add_argument("--out", type=Path, help="Folder for one resumable file per task")
    parser.add_argument("--cap", type=float, default=5, help="Stop at this listed cost in USD")
    parser.add_argument("--recheck", action="store_true", help="Run the saved designs again without a model")
    args = parser.parse_args()
    if args.recheck:
        return recheck(args.data)
    if not args.out:
        parser.error("--out is required")
    ids = json.loads((DATA / "split_agent.json").read_text())[args.split]
    args.out.mkdir(parents=True, exist_ok=True)
    model, rows = Model(args.out / "replies", args.cap), []

    def one(task):
        try:
            return run_task(model, task, args.out)
        except Exception:
            traceback.print_exc()  # The pool would hide it until this task's turn comes.
            raise

    with ThreadPoolExecutor(6) as pool:
        for row in pool.map(one, load(args.data, ids)):
            if row:
                rows.append(row)
                print(len(rows), row["id"], flush=True)
    result = {"model": model.name, "split": args.split, "summary": summary(rows), "rows": rows}
    (args.out / "result.json").write_text(json.dumps(result) + "\n")
    print(json.dumps(result["summary"], indent=1))


if __name__ == "__main__":
    main()
