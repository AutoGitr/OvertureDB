"""Every workflow command runs its main function as a script."""

lazy import runpy
lazy from pathlib import Path

lazy import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def test_each_command_explains_itself(
    subtests: pytest.Subtests,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    for name in ("catalog", "catalog_health", "import_themerrdb", "sync_labels"):
        with subtests.test(name=name):
            monkeypatch.setattr("sys.argv", [f"{name}.py", "--help"])
            with pytest.raises(SystemExit) as stopped:
                runpy.run_path(str(SCRIPTS / f"{name}.py"), run_name="__main__")
            assert stopped.value.code == 0
            assert f"usage: {name}.py" in capsys.readouterr().out


def test_automation_runs_on_main_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GITHUB_REF", "refs/heads/feature")
    with pytest.raises(ValueError, match="must run on main"):
        runpy.run_path(str(SCRIPTS / "automation.py"), run_name="__main__")


def test_the_guard_reads_the_pull_request_event(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(tmp_path / "missing.json"))
    with pytest.raises(FileNotFoundError, match=r"missing\.json"):
        runpy.run_path(str(SCRIPTS / "guard.py"), run_name="__main__")
