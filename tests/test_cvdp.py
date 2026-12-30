import gzip
import json

import agent
import cvdp
import run_cvdp
import run_trust
import pytest

# A made-up task in the CVDP layout, so the tests need no download and no model.
RUNNER = """
import os
from cocotb_tools.runner import get_runner
def test_runner():
    runner = get_runner("icarus")
    runner.build(sources=os.getenv("VERILOG_SOURCES").split(), hdl_toplevel="inc", always=True, timescale=("1ns", "1ns"))
    runner.test(hdl_toplevel="inc", test_module="test_inc")
"""
TESTS = """
import cocotb, random
from cocotb.triggers import Timer

@cocotb.test()
async def test_small(dut):
    dut.a.value = 3
    await Timer(5, unit="ns")
    assert int(dut.y.value) == 4

@cocotb.test()
async def test_wrap(dut):
    dut.a.value = 255
    await Timer(5, unit="ns")
    assert int(dut.y.value) == 0
"""
TASK = {
    "id": "cvdp_copilot_inc_0001", "categories": ["cid003", "easy"],
    "input": {"prompt": "Add one to an 8-bit number.", "context": {}},
    "output": {"context": {"rtl/inc.sv": ""}},
    "harness": {"files": {
        "docker-compose.yml": "services:\n  direct:\n    command : pytest /src/test_runner.py -v\n",
        "src/.env": "VERILOG_SOURCES = /code/rtl/inc.sv\n", "src/test_runner.py": RUNNER, "src/test_inc.py": TESTS}},
}
GOOD = "module inc(input [7:0] a, output [7:0] y); assign y = a + 8'd1; endmodule\n"
SATURATES = "module inc(input [7:0] a, output [7:0] y); assign y = (a == 8'hff) ? a : a + 8'd1; endmodule\n"


def test_verdicts_and_waveform():
    assert cvdp.official_test(TASK, GOOD, 1)["status"] == "pass"
    assert cvdp.official_test(TASK, GOOD.replace("endmodule", "x y"), 1)["status"] == "compile_error"
    wrong = cvdp.official_test(TASK, SATURATES, 1, waves=True)
    assert wrong["status"] == "wrong_output"
    rows = {line.split()[0]: line.split()[1:] for line in wrong["wave"].splitlines()}
    assert rows["a"][-1] == rows["y"][-1] == "ff"


def with_files(files):
    return {**TASK, "harness": {"files": {**TASK["harness"]["files"], **files}}}


def test_a_task_file_cannot_leave_the_scratch_folder(tmp_path):
    for name in ("../../out.txt", str(tmp_path / "out.txt")):
        with pytest.raises(ValueError, match="leave the scratch folder"):
            cvdp.official_test(with_files({name: "x"}), GOOD, 1)
    assert not (tmp_path / "out.txt").exists()


def test_a_log_that_links_to_another_file_is_not_read(tmp_path):
    (tmp_path / "private.txt").write_text("do not show this")
    link = f'import os; os.symlink("{tmp_path}/private.txt", "sneaky.log"); open("real.log", "w").write("shown to the model")\n'
    result = cvdp.official_test(with_files({"src/test_inc.py": link + TESTS}), SATURATES, 1)
    assert result["status"] == "wrong_output" and "shown to the model" in str(result) and "do not show this" not in str(result)


def test_half_written_waveform_is_read(tmp_path):
    dump = tmp_path / "x.fst"
    dump.write_text("$timescale 1ns $end\n$scope module inc $end\n$var wire 1 ! a $end\n$upscope $end\n#0\n0!\n#5\n1!\n#")
    assert cvdp.waveform(dump, None).splitlines()[1].split() == ["a", "0", "1"]


def test_hanging_design_is_a_timeout():
    hangs = GOOD.replace("endmodule", "initial while (1) #0; endmodule")
    assert cvdp.official_test(TASK, hangs, 1, seconds=3)["status"] == "timeout"


def test_hidden_half_is_not_visible():
    half = cvdp.hide_half(TASK)
    assert "test_small" in agent.test_files(half) and "test_wrap" not in agent.test_files(half)
    assert cvdp.official_test(half, SATURATES, 1)["status"] == "pass"
    assert cvdp.official_test(TASK, SATURATES, 1)["status"] == "wrong_output"


class Scripted:
    """Stands in for the model: returns set replies and records what it was asked."""

    def __init__(self, *designs):
        self.designs, self.prompts = list(designs), []

    def ask(self, prompt, sample):
        self.prompts.append(prompt)
        text = self.designs.pop(0)
        return {"text": text if "```" in text else f"Here it is.\n```systemverilog\n{text}```", "cost": 0.01}


def test_loop_repairs_from_evidence_and_stops():
    model = Scripted(SATURATES, GOOD, "never asked for")
    attempts = agent.solve(model, TASK)
    assert [a["status"] for a in attempts] == ["wrong_output", "pass"]
    assert "test_wrap" not in model.prompts[0]  # The first try sees the specification only.
    for evidence in ("test_wrap", "assert 255 == 0", "Waveform of the top module", SATURATES.strip()):
        assert evidence in model.prompts[1]


def test_blind_retries_get_the_same_prompt_and_at_least_the_money():
    model = Scripted(*[SATURATES] * 9)
    attempts = agent.blind(model, TASK, money=0.025)
    assert len(attempts) == 3 and len(set(model.prompts)) == 1


STIMULUS = """```python
import cocotb
from cocotb.triggers import Timer

@cocotb.test()
async def test_corner(dut):
    dut.a.value = 255
    await Timer(5, unit="ns")
    dut._log.info(f"PROBE corner cycle 1 inputs a=255 outputs y={dut.y.value}")
```"""


def test_second_opinion_finds_what_the_visible_tests_do_not_settle():
    half = cvdp.hide_half(TASK)
    doubted = run_trust.second_opinion(Scripted(GOOD, STIMULUS), half, SATURATES)
    assert not doubted["trusted"] and "y=11111111" in doubted["differences"][0][0] and "y=00000000" in doubted["differences"][0][1]
    settled = run_trust.second_opinion(Scripted(GOOD.replace("8'd1", "1'b1"), STIMULUS), half, GOOD)
    assert settled["trusted"] and settled["printed"] == [1, 1]
    silent = run_trust.second_opinion(Scripted(GOOD.replace("8'd1", "1'b1"), STIMULUS.replace("PROBE", "")), half, GOOD)
    assert not silent["trusted"]


def test_trust_numbers():
    row = lambda design, right, trusted, score: {
        "design": design, "right": right, "opinion": {"trusted": trusted}, "review": {"score": score}}
    rows = [row("a", True, True, 90), row("b", True, True, 50), row("c", False, False, 90), row("d", False, False, 10)]
    assert run_trust.shares(rows) == {"trusted": 1.0, "all": 0.5, "review": 0.5, "wrong_caught": 1.0}
    rows[0]["review"]["score"] = 95
    assert run_trust.shares(rows)["review"] == 0.5
    assert run_trust.top([row("a", True, True, 70), row("b", False, True, 70)], 1) == 0.5  # Ties share.


def test_split_keeps_every_design_on_one_side():
    for name, sizes in (("split.json", (84, 178)), ("split_agent.json", (90, 84))):
        split = json.loads((cvdp.ROOT / "data/cvdp" / name).read_text())
        designs = {side: {cvdp.design_of(i) for i in ids} for side, ids in split.items()}
        assert not designs["dev"] & designs["final"]
        assert (len(split["dev"]), len(split["final"])) == sizes


def test_published_numbers_match_the_saved_runs():
    read = lambda name: json.loads(gzip.decompress((cvdp.ROOT / "data/cvdp" / name).read_bytes()))
    rows = read("final.json.gz")["rows"]
    arms = ("one", "old", "blind", "tests_blind", "tests_blind_5", "loop")
    passed = {arm: sum(row["arms"][arm]["passed"] for row in rows) for arm in arms}
    assert (len(rows), passed) == (178, {"one": 98, "old": 136, "blind": 117, "tests_blind": 154, "tests_blind_5": 165, "loop": 175})
    site = json.loads((cvdp.ROOT / "site/data/cvdp.json").read_text())["rows"]
    assert all(sum(row[arm] for row in site) == passed[arm] for arm in ("one", "blind", "tests_blind_5", "loop"))
    again = read("again.json.gz")
    assert again["summary"] == json.loads(json.dumps(run_cvdp.again_summary(rows, again)))
    rival = again["summary"]["rival_low_then_medium_all_tasks"]
    assert (rival["passed"], rival["cost_usd"], rival["loop_minus_this_95"]) == (172, 3.211, [-0.0172, 0.0565])
    assert {arm: cell["passed"] for arm, cell in again["summary"]["second_run"].items()} == {"loop": 63, "tests_blind_5": 60}
    unlicensed = [cell["design"] for row in rows if row["id"] in run_cvdp.NO_LICENCE for arm in row["arms"].values() for cell in arm["attempts"]]
    assert unlicensed and not any(unlicensed)
    trust = read("trust.json.gz")
    assert trust["summary"] == json.loads(json.dumps(run_trust.summary(trust["rows"])))
    assert trust["summary"]["unseen_tests"] == {
        "loop": 65, "retry_with_tests": 62, "loop_visible": 80, "retry_visible": 75, "loop_minus_retry_95": [-0.0217, 0.1034]}
    assert [trust["summary"][k] for k in ("trusted", "trusted_right", "right", "pass_visible_tests")] == [31, 26, 65, 80]
