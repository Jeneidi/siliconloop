import shutil

import pytest

import solve
from test_cvdp import GOOD, SATURATES, TESTS, Scripted


@pytest.fixture
def user(tmp_path, monkeypatch):
    """A user's folder with a description and tests, and a scripted model instead of Claude."""
    (tmp_path / "spec.md").write_text("Add one to an 8-bit number.")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_inc.py").write_text(TESTS)
    find = shutil.which
    monkeypatch.setattr(solve.shutil, "which", lambda name: find(name) or name)  # CI has no Claude.

    def command(*replies, extra=()):
        model = Scripted(*replies)
        monkeypatch.setattr(solve, "Model", lambda *a, **k: model)
        code = solve.main(["--spec", str(tmp_path / "spec.md"), "--tests", str(tmp_path / "tests"), "--top", "inc",
                           "--out", str(tmp_path / "rtl/inc.sv"), *extra])
        return code, model
    command.folder = tmp_path
    return command


def test_repairs_and_writes_the_file(user, capsys):
    code, model = user(SATURATES, GOOD)
    assert code == 0 and (user.folder / "rtl/inc.sv").read_text().strip() == GOOD.strip()
    assert "`inc`" in model.prompts[0] and "test_wrap" not in model.prompts[0] and "test_wrap" in model.prompts[1]
    said = capsys.readouterr().out
    assert "Attempt 1: a test failed" in said and "2 calls, $0.0200" in said


def test_a_failed_design_is_never_the_result(user, capsys):
    evil = SATURATES.replace("endmodule", "initial $display(\"\\033[2J\"); endmodule")
    code, _ = user(*[evil] * 5)
    assert code == 1 and "NOT DONE" in capsys.readouterr().out
    assert [p.name for p in (user.folder / "rtl").iterdir()] == ["inc.failed.sv"]


def test_edit_keeps_the_old_file_until_the_tests_pass(user):
    (user.folder / "rtl").mkdir()
    target = user.folder / "rtl/inc.sv"
    target.write_text(SATURATES)
    assert user(GOOD)[0] == 2  # Never replaces a file without being told to.
    assert user(*[SATURATES] * 5, extra=["--edit"])[0] == 1 and target.read_text() == SATURATES
    code, model = user(GOOD, extra=["--edit"])
    assert code == 0 and target.read_text().strip() == GOOD.strip() and SATURATES.strip() in model.prompts[0]


def test_new_seeds_decide(user, capsys):
    (user.folder / "tests/test_inc.py").write_text(
        TESTS + "\n@cocotb.test()\nasync def test_seed(dut):\n    import os\n    assert os.environ['RANDOM_SEED'] != '102'\n")
    assert user(GOOD)[0] == 1 and "new random seeds" in capsys.readouterr().out


@pytest.mark.parametrize("tests, message", [
    ("x = 1\n", "No cocotb test"),
    ("import nothere\n" + TESTS, "nothere"),
    (TESTS.replace("cocotb.test()", "cocotb.test(skip=True)"), "no cocotb test ran"),
    ("import cocotb\n@cocotb.test()\nasync def test_nothing(dut):\n    pass\n", "already pass"),
    ("def broken(:\n", "not valid Python"),
], ids=["no test", "missing package", "all skipped", "checks nothing", "bad Python"])
def test_useless_tests_stop_before_the_first_call(user, capsys, tests, message):
    (user.folder / "tests/test_inc.py").write_text(tests)
    code, model = user(GOOD)
    assert code == 2 and not model.prompts and message in capsys.readouterr().err


def test_outside_text_cannot_control_the_terminal():
    assert solve.printable("a\x1b[2J\n\u202eb") == "a\\x1b[2J\\n\\u202eb"


def test_the_shipped_example(tmp_path, monkeypatch, capsys):
    example = solve.ROOT / "examples/fifo"
    model = Scripted((example / "result/fifo.sv").read_text())
    monkeypatch.setattr(solve, "Model", lambda *a, **k: model)
    find = shutil.which
    monkeypatch.setattr(solve.shutil, "which", lambda name: find(name) or name)
    assert solve.main(["--spec", str(example / "spec.md"), "--tests", str(example / "tests"), "--top", "fifo",
                       "--out", str(tmp_path / "fifo.sv")]) == 0


def test_a_link_to_a_private_file_is_refused(user, capsys):
    (user.folder / "private.txt").write_text("do not send this")
    (user.folder / "tests/helper.py").symlink_to(user.folder / "private.txt")
    code, model = user(GOOD)
    assert code == 2 and not model.prompts and "is a link" in capsys.readouterr().err
    (user.folder / "tests/helper.py").unlink()
    (user.folder / "spec.md").unlink()
    (user.folder / "spec.md").symlink_to(user.folder / "private.txt")
    code, model = user(GOOD)
    assert code == 2 and not model.prompts


def test_without_a_sandbox_nothing_runs(user, capsys, monkeypatch):
    monkeypatch.setattr("cvdp.sys.platform", "linux")
    monkeypatch.delenv("SILICONLOOP_IN_CONTAINER", raising=False)
    monkeypatch.setattr("cvdp._seen", {})
    code, model = user(GOOD)
    assert code == 2 and not model.prompts and "SILICONLOOP_IN_CONTAINER=1" in capsys.readouterr().err
