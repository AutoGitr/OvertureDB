"""Labels are compared before anything changes, and match after --apply."""

lazy import json
lazy import runpy
lazy from unittest.mock import patch

lazy import pytest

lazy from scripts import sync_labels


@pytest.mark.parametrize("flags", [[], ["--apply"]])
def test_labels_are_only_changed_with_apply(
    flags: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    first, *others = json.loads(sync_labels.LABELS.read_text())
    listed = [{**first, "color": "000000"}, *others, {**first, "name": "stray"}]
    calls: list[tuple[str, ...]] = []

    def run(command: list[str], **_options: object) -> object:
        calls.append(tuple(command[2:4]))
        return type("Result", (), {"stdout": json.dumps(listed)})

    with (
        patch("subprocess.run", run),
        patch("sys.argv", ["sync_labels.py", *flags]),
        pytest.raises(SystemExit) as stopped,
    ):
        runpy.run_path(str(sync_labels.__file__), run_name="__main__")

    assert stopped.value.code == (0 if flags else 1)
    assert capsys.readouterr().out == f"Save {first['name']}\nDelete stray\n"
    changes = [("create", first["name"]), ("delete", "stray")]
    assert calls[1:] == (changes if flags else [])
