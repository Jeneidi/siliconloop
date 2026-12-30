import gzip
import json

import agent
import cvdp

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
        return {"text": f"Here it is.\n```systemverilog\n{self.designs.pop(0)}```", "cost": 0.01}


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


def test_split_keeps_every_design_on_one_side():
    split = json.loads((cvdp.ROOT / "data/cvdp/split.json").read_text())
    designs = {side: {cvdp.design_of(i) for i in ids} for side, ids in split.items()}
    assert not designs["dev"] & designs["final"]
    assert (len(split["dev"]), len(split["final"])) == (84, 178)


def test_published_numbers_match_the_saved_run():
    rows = json.loads(gzip.decompress((cvdp.ROOT / "data/cvdp/final.json.gz").read_bytes()))["rows"]
    passed = {arm: sum(row["arms"][arm]["passed"] for row in rows) for arm in ("one", "old", "blind", "tests_blind", "loop")}
    assert (len(rows), passed) == (178, {"one": 98, "old": 136, "blind": 117, "tests_blind": 154, "loop": 175})
    site = json.loads((cvdp.ROOT / "site/data/cvdp.json").read_text())["rows"]
    assert all(sum(row[arm] for row in site) == passed[arm] for arm in ("one", "blind", "tests_blind", "loop"))
