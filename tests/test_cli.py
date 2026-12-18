import runpy

import pytest

from lifecoach import cli


def run(service, capsys, *argv):
    code = cli.main(list(argv), service)
    return code, capsys.readouterr().out


def test_full_flow(service, capsys):
    code, out = run(service, capsys, "domains")
    assert code == 0
    assert "career:" in out
    code, out = run(
        service,
        capsys,
        "add-goal",
        "--title",
        "Promo",
        "--unit",
        "steps",
        "--target",
        "10",
        "--deadline",
        "2026-04-15",
        "--why",
        "growth",
    )
    assert out.strip() == "Added goal id0"
    run(service, capsys, "checkin", "id0", "3", "--note", "ok")
    _, out = run(service, capsys, "goals")
    assert "[id0] Promo: 3/10 steps" in out
    assert "next:" in out
    _, out = run(service, capsys, "review", "--domain", "career")
    assert "Streak: 1 week(s)" in out
    assert "?" in out


def test_goal_line_without_next_milestone(service, capsys):
    run(
        service,
        capsys,
        "add-goal",
        "--title",
        "P",
        "--unit",
        "u",
        "--target",
        "5",
        "--deadline",
        "2026-02-01",
        "--why",
        "w",
    )
    service._today = lambda: __import__("datetime").date(2026, 3, 1)
    _, out = run(service, capsys, "goals")
    assert "next:" not in out


def test_validation_error_exit_code(service, capsys):
    code, out = run(
        service,
        capsys,
        "add-goal",
        "--title",
        "P",
        "--unit",
        "u",
        "--target",
        "5",
        "--deadline",
        "2026-04-01",
    )
    assert code == 1
    assert "Relevant" in out


def test_unknown_goal_exit_code(service, capsys):
    code, out = run(service, capsys, "checkin", "nope", "1")
    assert code == 1
    assert "No goal" in out


def test_main_builds_default_service(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("LIFECOACH_DATA_DIR", str(tmp_path))
    assert cli.main(["goals"]) == 0


def test_module_entrypoint(tmp_path, monkeypatch):
    monkeypatch.setenv("LIFECOACH_DATA_DIR", str(tmp_path))
    monkeypatch.setattr("sys.argv", ["lifecoach", "domains"])
    with pytest.raises(SystemExit) as caught:
        runpy.run_module("lifecoach", run_name="__main__")
    assert caught.value.code == 0
