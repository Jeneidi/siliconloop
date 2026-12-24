import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import run_experiment as run
from siliconloop import JudgeResult


DATA = Path(__file__).resolve().parents[1] / "site/data"


def test_cast_breakdown():
    rows = json.loads((DATA / "comparison.json").read_text())["rows"]
    failures = [row for row in rows if row["initial"]["judge"]["status"] == "compile_error"]
    assert len(failures) == 14
    for row in failures:
        first = row["initial"]
        assert "requires an explicit cast" in first["judge"]["output"]
        assert row["cast_only"]["candidate"] == run.cast_only(first["candidate"]) != first["candidate"]
        assert row["feedback"][0][-1]["judge"]["status"] == "pass"
    assert [r["problem_id"] for r in failures if r["cast_only"]["judge"]["status"] != "pass"] == ["Prob155"]


def test_rejudged_attempts():
    original = json.loads((DATA / "results.json").read_text())
    comparison = json.loads((DATA / "comparison.json").read_text())
    assert comparison["model"] == original["model"]
    changed = []
    for old, row in zip(original["rows"], comparison["rows"], strict=True):
        assert row["problem_id"] == old["problem_id"]
        rechecked = [row["initial"], *row["feedback"][0]]
        for i, attempt in enumerate(old["attempts"]):
            assert attempt["candidate"] == rechecked[i]["candidate"]
            if attempt["judge"]["status"] != rechecked[i]["judge"]["status"]:
                changed.append(row["problem_id"])
                for check in (rechecked[i], row["reference"]):
                    assert check["judge"]["status"] == "timeout"
                    assert "TIMEOUT" in check["judge"]["output"]
                    assert "Mismatches: 0" in check["judge"]["output"]
    assert sorted(changed) == ["Prob082", "Prob141", "Prob156"]


def test_blind_samples_and_budget(monkeypatch, tmp_path):
    calls = []

    def sample(command, **kwargs):
        calls.append(command[-1])
        return SimpleNamespace(returncode=0, stdout=json.dumps({"result": str(len(calls))}))

    monkeypatch.setattr(run.subprocess, "run", sample)
    adapter = run.ClaudeAdapter("test", tmp_path, 2)
    assert adapter.call("spec", sample="blind-1") == ("1", False)
    assert adapter.call("spec", sample="blind-2") == ("2", False)
    assert adapter.call("spec", sample="blind-2") == ("2", True)
    with pytest.raises(RuntimeError, match="budget"):
        adapter.call("spec", sample="blind-3")
    assert calls == ["spec", "spec"]


@pytest.mark.parametrize("feedback,passes,budget,used", [
    (True, True, 2, 1), (False, False, 2, 2), (True, False, 1, 1),
])
def test_retry_stop(monkeypatch, feedback, passes, budget, used):
    problem = SimpleNamespace(problem_id="P", prompt="spec")
    prompts = []
    keys = set()

    def call(prompt, sample=""):
        keys.add(sample)
        prompts.append(prompt)
        return "candidate", False

    adapter = SimpleNamespace(call=call, can_make_new_call=lambda: len(prompts) < budget)
    monkeypatch.setattr(run, "judge", lambda *_: JudgeResult("pass" if passes else "wrong_output", "oops"))
    first = {"attempt": 0, "candidate": "original", "judge": {"status": "compile_error", "output": "bad"}}
    retries = []
    completed = run.retry(adapter, problem, first, retries, 2, feedback=feedback)
    assert len(retries) == len(prompts) == len(keys) == used
    assert (retries[-1]["judge"]["status"] == "pass") == passes
    assert completed == (budget == 2)
    if feedback:
        assert "original" in prompts[0] and "bad" in prompts[0]
    else:
        assert prompts == [run.prompt_for_initial("spec")] * used


def test_selection(monkeypatch):
    problems = [SimpleNamespace(problem_id=k, title=k) for k in "CBAD"]
    monkeypatch.setattr(run, "compatibility_check", lambda p: (p.title != "D", "bad"))
    monkeypatch.setattr(run, "metadata_score", lambda p: {"problem_id": p.title, "score": int(p.title == "C")})
    selected, _, excluded = run.select_hardest(problems, 2)
    assert [p.title for p in selected] == ["C", "A"]
    assert [p["problem_id"] for p in excluded] == ["D"]


def test_cli_error_is_retried(monkeypatch, tmp_path):
    responses = iter([{"is_error": True, "result": "busy"}, {"result": "module"}])
    monkeypatch.setattr(run.time, "sleep", lambda _: None)
    monkeypatch.setattr(run.subprocess, "run", lambda *a, **kw: SimpleNamespace(
        returncode=0, stdout=json.dumps(next(responses))))
    adapter = run.ClaudeAdapter("test", tmp_path, 2)
    assert adapter.call("spec") == ("module", False)
    assert adapter.actual_calls == 2
    assert adapter.call("spec") == ("module", True)


def test_paired_comparison(monkeypatch, tmp_path):
    problem = SimpleNamespace(problem_id="P", prompt="spec")
    prompts = []

    def sample(self, prompt):
        prompts.append(prompt)
        return "fresh"

    def judge(_, candidate):
        return JudgeResult("wrong_output", "mismatch") if candidate == "old" else JudgeResult("pass", "ok")

    monkeypatch.setattr(run.ClaudeAdapter, "_sample", sample)
    monkeypatch.setattr(run, "judge", judge)
    published = {"rows": [{"problem_id": "P", "attempts": [{"candidate": "old"}, {"candidate": "fixed"}]}]}
    data = {"model": "test", "rows": run.rejudge(published, {"P": problem})}
    run.compare(data, {"P": problem}, tmp_path / "results.json")
    row = data["rows"][0]
    initial = run.prompt_for_initial("spec")
    assert prompts == [initial, initial, run.prompt_for_retry("spec", "old", "mismatch", 1),
                       initial + run.CAST_WARNING]
    assert row["initial"]["candidate"] == "old"
    assert [a["candidate"] for a in row["feedback"][0]] == ["fixed"]
    assert data["new_calls"] == 4


def test_feedback_budget_on_last_row():
    problem = SimpleNamespace(problem_id="P", prompt="spec")
    first = {"candidate": "old", "judge": {"status": "wrong_output", "output": "bad"}}
    row = dict(problem_id="P", attempts=[first], one_shot_status="wrong_output")
    adapter = run.ClaudeAdapter("test", None, 0)
    run.apply_feedback_loop(adapter, {"P": problem}, [row], 2)
    assert row["retry_budget_exhausted"] and row["retry_count"] == 0
    assert row["looped_status"] == "wrong_output" and not row["fixed_by_retry"]


def test_published_comparison():
    data = json.loads((DATA / "comparison.json").read_text())
    rows = data["rows"]
    assert len(rows) == len({r["problem_id"] for r in rows}) == 60
    assert data["cast_warning"] == run.CAST_WARNING
    assert sum(r["initial"]["judge"]["status"] == "pass" for r in rows) == 41
    retry_count = 0
    for arm, totals in (("blind", [48, 49]), ("feedback", [56, 55])):
        for i, expected in enumerate(totals):
            passes = 0
            for row in rows:
                trials = [row["initial"], *row[arm][i]]
                retry_count += len(trials) - 1
                assert len(trials) <= 3
                assert all(t["judge"]["status"] != "pass" for t in trials[:-1])
                passed = trials[-1]["judge"]["status"] == "pass"
                assert passed or len(trials) == 3
                passes += passed
            assert passes == expected
    # Only the 18 original feedback retries came from the archive.
    assert retry_count - 18 + len(rows) <= data["new_calls"] <= 180
    assert sum(r["warning"]["judge"]["status"] == "pass" for r in rows) == 54
    assert all(r["warning"]["judge"]["status"] == "pass" for r in rows if "cast_only" in r)
