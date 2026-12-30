"""Turn the saved final run into the small file that the website reads."""

import gzip
import json
import re
from collections import Counter

from run_cvdp import DATA, ROOT, summary
from agent import failed_check
from cvdp import load_tasks, official_test, targets

ARMS = ("one", "blind", "tests_blind", "tests_blind_5", "loop")


def main() -> None:
    final = json.loads(gzip.decompress((DATA / "final.json.gz").read_bytes()))
    rows = final["rows"]
    fixed = [r for r in rows if r["arms"]["loop"]["passed"] and [a["status"] for a in r["arms"]["loop"]["attempts"]] ==
             ["wrong_output", "pass"] and r["arms"]["loop"]["attempts"][0]["check"].startswith("AssertionError")]
    tasks = {t["id"]: t for t in load_tasks(DATA / "cvdp_v1.1.0_nonagentic_code_generation_no_commercial.jsonl",
                                            [r["id"] for r in fixed])}

    fixed = [r for r in fixed if not re.search(r"^\s*\|", tasks[r["id"]]["input"]["prompt"], re.M)]  # The page draws no tables.

    def size(row):  # The shortest repair of a wrong value, chosen by length alone.
        return len(tasks[row["id"]]["input"]["prompt"]) + sum(len(a["design"]) for a in row["arms"]["loop"]["attempts"])

    names = re.compile("no child object named|find the root module|Unable to bind")
    first = [r["arms"]["one"]["attempts"][0] for r in rows if not r["arms"]["one"]["passed"]]
    kinds = Counter("missing name" if names.search(a["check"]) else a["status"] for a in first)
    print("why the first try failed:", dict(kinds))
    print("all arms without the missing-name tasks:", json.dumps(summary(
        [r for r in rows if not names.search(r["arms"]["one"]["attempts"][0]["check"])])["all"]))
    pick = min(fixed, key=size)
    task, attempts = tasks[pick["id"]], pick["arms"]["loop"]["attempts"]
    for seed in (1, 2):
        first = official_test(task, attempts[0]["design"], seed, waves=True)
        if first["status"] != "pass":
            break
    data = {"summary": summary(rows),
            "rows": [{"id": r["id"].removeprefix("cvdp_copilot_"), "category": r["category"],
                      **{arm: r["arms"][arm]["passed"] for arm in ARMS}} for r in rows],
            "replay": {"id": pick["id"], "file": targets(task)[0], "prompt": task["input"]["prompt"],
                       "evidence": failed_check(first) + "\n\n" + first["wave"], "first": attempts[0]["design"],
                       "second": attempts[1]["design"]}}
    (ROOT / "site/data/cvdp.json").write_text(json.dumps(data) + "\n")
    print("replay:", pick["id"])


if __name__ == "__main__":
    main()
