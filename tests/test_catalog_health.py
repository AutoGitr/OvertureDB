"""The health check must check few entries at a time and report what it finds."""

lazy import io
lazy from datetime import UTC, datetime
lazy from email.message import Message
lazy from pathlib import Path
lazy from typing import Any
lazy from unittest.mock import MagicMock, patch
lazy from urllib.error import HTTPError

lazy import pytest

lazy from scripts import catalog, github
lazy from scripts import catalog_health as health
lazy from tests.builders import POSTER, TMDB, movie_entry, preset

NOW = datetime(2026, 10, 13, 12, tzinfo=UTC)


def http_error(code: int) -> HTTPError:
    return HTTPError("https://example.test", code, "error", Message(), io.BytesIO())


def checked(**changes: object) -> health.Checked:
    return health.Checked.of_entry(movie_entry(**changes))


def files(**entries: health.Checked) -> dict[str, tuple[str, health.Checked]]:
    return {
        f"data/movies/{name}.json": (f"hash-{name}", entry)
        for name, entry in entries.items()
    }


def test_changed_problem_entries_are_extra_and_checked_even_with_zero_limit() -> None:
    known: dict[str, health.EntryState] = {
        "fixed": {
            "checked": "2026-10-12",
            "hash": "before",
            "problems": ["dead"],
            "warnings": [],
        },
        "older_fix": {
            "checked": "2026-01-01",
            "hash": "before",
            "problems": ["dead"],
            "warnings": [],
        },
        "unchanged": {
            "checked": "2026-01-01",
            "hash": "h",
            "problems": ["dead"],
            "warnings": [],
        },
        "healthy": {
            "checked": "2026-01-01",
            "hash": "before",
            "problems": [],
            "warnings": [],
        },
        "deleted": {
            "checked": "2026-01-01",
            "hash": "h",
            "problems": ["dead"],
            "warnings": [],
        },
        "upscaled": {
            "checked": "2026-01-01",
            "hash": "before",
            "problems": [],
            "warnings": ["low"],
        },
    }
    hashes = {
        "new": "h",
        "fixed": "after",
        "older_fix": "after",
        "unchanged": "h",
        "healthy": "after",
        "upscaled": "after",
    }
    assert health.select_entries(hashes, known, 0) == [
        "fixed",
        "older_fix",
        "upscaled",
    ]
    assert health.select_entries(hashes, known, 2) == [
        "fixed",
        "older_fix",
        "upscaled",
        "new",
        "healthy",
    ]


def test_negative_limit_is_rejected() -> None:
    with pytest.raises(ValueError, match="zero or greater"):
        health.select_entries({}, {}, -1)


def test_new_entries_come_first_then_changed_then_the_oldest_checked() -> None:
    known: dict[str, health.EntryState] = {
        "old": {"checked": "2026-01-01", "hash": "h", "problems": [], "warnings": []},
        "recent": {
            "checked": "2026-10-01",
            "hash": "h",
            "problems": [],
            "warnings": [],
        },
        "changed": {
            "checked": "2026-10-12",
            "hash": "before",
            "problems": [],
            "warnings": [],
        },
    }
    hashes = {"recent": "h", "old": "h", "changed": "after", "new": "h"}
    assert health.select_entries(hashes, known, 3) == ["new", "changed", "old"]
    assert health.select_entries(hashes, known, 10)[-1] == "recent"


BACKGROUND_ONLY = {
    "poster_url": None,
    "background_url": "https://image.tmdb.org/t/p/original/bg.jpg",
}


@patch.object(health, "check_art_url")
def test_broken_artwork_is_a_problem_and_low_resolution_a_warning(
    probe: MagicMock,
    subtests: pytest.Subtests,
) -> None:
    for entry, result, problem, warning in (
        (checked(), (2000, 3000), None, None),
        (checked(), (1000, 1500), None, None),
        (checked(), (800, 1200), None, "800x1200 is below the recommended 1000x1500"),
        (checked(), (1000, 1490), None, "1000x1490 is below the recommended"),
        (checked(**BACKGROUND_ONLY), (1280, 720), None, None),
        (checked(**BACKGROUND_ONLY), (960, 540), None, "960x540 is below"),
        (checked(**BACKGROUND_ONLY), (1280, 715), None, "1280x715 is below"),
        (checked(), (1000, 1000), "outside 1%", None),
        (checked(), http_error(404), "HTTP 404", None),
        (checked(), ValueError("not a JPEG"), "not a JPEG", None),
        (checked(), None, None, None),
    ):
        with subtests.test(result=result):
            probe.side_effect = [result]
            findings = health.artwork_findings(entry)
            for found, expected in (
                (findings.problems, problem),
                (findings.warnings, warning),
            ):
                if expected is None:
                    assert found == []
                else:
                    assert len(found) == 1
                    assert expected in found[0]


@patch.object(health, "theme_problem")
@patch.object(health, "check_art_url", MagicMock(return_value=None))
def test_each_theme_an_entry_holds_is_checked(theme_problem: MagicMock) -> None:
    entry = movie_entry(youtube_id_overturedb="4xdyx5NVUhI")
    theme_problem.return_value = None
    assert health.entry_findings(health.Checked.of_entry(entry)) == health.Findings(
        [], []
    )
    theme_problem.assert_called_once_with("4xdyx5NVUhI")
    theme_problem.return_value = "removed"
    entry["youtube_id_themerrdb"] = "AB96CvvLZKc"
    assert health.entry_findings(health.Checked.of_entry(entry)).problems == [
        "youtube_id_overturedb 4xdyx5NVUhI: removed",
        "youtube_id_themerrdb AB96CvvLZKc: removed",
    ]


@patch.object(health, "theme_problem", MagicMock(return_value=catalog.NOT_EMBEDDABLE))
def test_only_a_contributed_theme_has_to_be_embeddable() -> None:
    entry = movie_entry(
        poster_url=None,
        youtube_id_overturedb="4xdyx5NVUhI",
        youtube_id_themerrdb="AB96CvvLZKc",
    )
    assert health.entry_findings(health.Checked.of_entry(entry)).problems == [
        "youtube_id_overturedb 4xdyx5NVUhI: not embeddable"
    ]


@patch.object(health, "check_art_url")
def test_rate_limits_and_outages_are_retried_later(
    probe: MagicMock, subtests: pytest.Subtests
) -> None:
    for error in (http_error(429), http_error(503), TimeoutError("slow")):
        with subtests.test(error=error):
            probe.side_effect = [error]
            with pytest.raises(health.TransientError):
                health.artwork_findings(checked())


@patch.object(catalog, "urlopen")
def test_theme_availability_uses_oembed(urlopen: MagicMock) -> None:
    assert catalog.theme_problem("4xdyx5NVUhI") is None
    assert "4xdyx5NVUhI" in urlopen.call_args.args[0].full_url
    assert urlopen.call_args.args[0].full_url.startswith(
        "https://www.youtube.com/oembed?"
    )
    for code, expected in (
        (404, "removed"),
        (403, "private"),
        (401, catalog.NOT_EMBEDDABLE),
    ):
        urlopen.side_effect = http_error(code)
        assert catalog.theme_problem("4xdyx5NVUhI") == expected
    for error in (http_error(500), TimeoutError("slow")):
        urlopen.side_effect = error
        with pytest.raises(catalog.TransientError):
            catalog.theme_problem("4xdyx5NVUhI")


@patch.object(catalog, "urlopen")
def test_theme_length_comes_from_the_watch_page(urlopen: MagicMock) -> None:
    page = urlopen.return_value.__enter__.return_value
    page.read.return_value = b'..."lengthSeconds":"215"...'
    assert catalog.theme_seconds("4xdyx5NVUhI") == 215
    assert (
        urlopen.call_args.args[0].full_url
        == "https://www.youtube.com/watch?v=4xdyx5NVUhI"
    )
    page.read.return_value = b"<html>Sign in</html>"
    assert catalog.theme_seconds("4xdyx5NVUhI") is None
    page.read.side_effect = OSError("reset")
    assert catalog.theme_seconds("4xdyx5NVUhI") is None


@patch.object(health, "entry_findings")
def test_fix_rechecks_clear_resolved_problems_and_keep_transient_failures(
    problems: MagicMock,
) -> None:
    state: health.State = {
        "entries": {
            f"data/movies/{name}.json": {
                "checked": "2026-01-01",
                "hash": "before",
                "problems": ["poster: HTTP 404"],
                "warnings": [],
            }
            for name in ("a", "b")
        }
    }
    entries = files(a=checked(), b=checked(tmdb_id=2), c=checked(tmdb_id=3))
    problems.side_effect = [health.Findings([], []), health.TransientError("slow")]
    result = health.check_health(state, entries, NOW, limit=0)
    assert problems.call_count == 2
    assert result["entries"]["data/movies/a.json"]["problems"] == []
    assert result["entries"]["data/movies/a.json"]["hash"] == "hash-a"
    assert (
        result["entries"]["data/movies/b.json"]
        == state["entries"]["data/movies/b.json"]
    )
    assert "data/movies/c.json" not in result["entries"]
    problems.reset_mock(side_effect=True)
    problems.return_value = health.Findings([], [])
    retried = health.check_health(result, entries, NOW, limit=0)
    problems.assert_called_once_with(entries["data/movies/b.json"][1])
    assert retried["entries"]["data/movies/b.json"]["problems"] == []


@patch.object(health, "entry_findings")
def test_health_records_results_and_keeps_retries_for_next_run(
    problems: MagicMock,
) -> None:
    state = health.empty_state()
    state["entries"] = {
        "data/movies/a.json": {
            "checked": "2026-01-01",
            "hash": "hash-a",
            "problems": ["poster: HTTP 404"],
            "warnings": [],
        },
        "data/movies/gone.json": {
            "checked": "x",
            "hash": "y",
            "problems": [],
            "warnings": [],
        },
    }
    # b is new, so it is checked before a.
    problems.side_effect = [
        health.Findings(["theme: removed"], ["poster: low"]),
        health.TransientError("slow"),
    ]
    result = health.check_health(
        state,
        files(a=checked(), b=checked(tmdb_id=2)),
        NOW,
        limit=10,
    )
    assert (
        result["entries"]["data/movies/a.json"]
        == state["entries"]["data/movies/a.json"]
    )
    assert result["entries"]["data/movies/b.json"] == {
        "checked": "2026-10-13",
        "hash": "hash-b",
        "problems": ["theme: removed"],
        "warnings": ["poster: low"],
    }
    assert "data/movies/gone.json" not in result["entries"]


def test_report_describes_the_selected_rotation_limit() -> None:
    body = health.render(health.empty_state(), {}, limit=0)
    assert "all changed entries with reported findings" in body
    assert "up to 0 entries" in body
    assert body.count("None found.") == 3


def test_report_lists_themerrdb_and_low_resolution_apart_from_curated_problems() -> (
    None
):
    state = health.empty_state()
    state["entries"]["data/movies/a.json"] = {
        "checked": "2026-10-13",
        "hash": "h",
        "problems": ["youtube_id_themerrdb 4xdyx5NVUhI: video was removed"],
        "warnings": ["poster x: 800x1200 is below the recommended 1000x1500"],
    }
    state["entries"]["data/presets/holidays.json"] = {
        "checked": "2026-10-13",
        "hash": "h",
        "problems": [f"poster {TMDB}: HTTP 404"],
        "warnings": [],
    }
    body = health.render(
        state,
        {
            "data/movies/a.json": checked(),
            "data/presets/holidays.json": health.Checked.of_preset(preset()),
        },
    )
    problems, rest = body.split("### ThemerrDB themes")
    themerrdb, warnings = rest.split("### Below the recommended resolution")
    assert "### Problems" in problems
    assert "`data/presets/holidays.json` Holidays" in problems
    assert "youtube_id_themerrdb" not in problems
    assert "`data/movies/a.json` A Movie (2026)" in themerrdb
    assert "video was removed" in themerrdb
    assert "`data/movies/a.json`" in warnings
    assert "800x1200 is below the recommended 1000x1500" in warnings


@patch.object(health, "check_art_url")
def test_preset_findings_check_only_external_artwork(probe: MagicMock) -> None:
    probe.return_value = (1000, 1500)
    base_collection = preset()["collections"][0]
    local_preset = preset(
        collections=[{**base_collection, "art": {"poster": {"url": POSTER}}}]
    )
    assert health.entry_findings(
        health.Checked.of_preset(local_preset)
    ) == health.Findings([], [])
    probe.assert_not_called()

    external_preset = preset(
        collections=[{**base_collection, "art": {"poster": {"url": TMDB}}}]
    )
    assert health.entry_findings(
        health.Checked.of_preset(external_preset)
    ) == health.Findings([], [])
    probe.assert_called_once_with(TMDB)


def test_report_lists_problems_and_stays_within_issue_limit() -> None:
    state = health.empty_state()
    entries = {"data/movies/a.json": checked()}
    for index in range(2000):
        path = f"data/movies/tmdb-{index}.json"
        entries[path] = checked(tmdb_id=index + 2)
        state["entries"][path] = {
            "checked": "2026-10-13",
            "hash": "h",
            "problems": ["poster https://image.tmdb.org/t/p/original/x.jpg: " * 3],
            "warnings": [],
        }
    body = health.render(state, entries)
    assert "`data/movies/tmdb-0.json`" in body
    assert "more entries" in body
    assert len(body) <= health.MAX_ISSUE_BODY


@patch.object(health, "api")
@patch.object(health, "pages")
def test_report_updates_the_bot_issue_and_ignores_lookalikes(
    pages: MagicMock, api: MagicMock
) -> None:
    lookalike: dict[str, Any] = {
        "number": 1,
        "user": {"login": "someone"},
        "title": health.HEALTH_TITLE,
        "body": "report",
    }
    pages.return_value = [lookalike]
    health.publish_report("owner/repo", "report")
    assert api.call_args.args[0] == "repos/owner/repo/issues"
    assert api.call_args.args[1]["labels"] == [health.HEALTH_LABEL]
    pages.return_value = [
        lookalike,
        {
            "number": 2,
            "user": {"login": github.BOT_LOGIN},
            "title": "An older title",
            "body": "report",
        },
    ]
    health.publish_report("owner/repo", "report")
    assert api.call_args.args[0] == "repos/owner/repo/issues/2"
    assert api.call_args.args[1] == {"title": health.HEALTH_TITLE, "body": "report"}
    assert api.call_args.kwargs["method"] == "PATCH"
    api.reset_mock()
    pages.return_value[1]["title"] = health.HEALTH_TITLE
    health.publish_report("owner/repo", "report")
    api.assert_not_called()


@pytest.fixture
def run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, MagicMock]:
    """Stub everything main reaches beyond the catalog; return the stubs."""
    entry = tmp_path / "data/movies/tmdb-1.json"
    entry.parent.mkdir(parents=True)
    entry.write_text("{}")
    stubs = {
        "load_state": MagicMock(return_value=({}, "parent-sha")),
        "entry_files": MagicMock(return_value=[(entry, movie_entry())]),
        "preset_files": MagicMock(return_value=[]),
        "entry_findings": MagicMock(
            return_value=health.Findings(["poster: HTTP 404"], [])
        ),
        "publish_report": MagicMock(),
        "save_state": MagicMock(),
    }
    for name, stub in stubs.items():
        monkeypatch.setattr(health, name, stub)
    monkeypatch.setattr(health, "ROOT", tmp_path)
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
    return stubs


def test_a_run_publishes_the_report_and_saves_what_it_learned(
    run: dict[str, MagicMock], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("sys.argv", ["catalog_health.py"])

    assert health.main() == 0

    repo, report = run["publish_report"].call_args.args
    assert (repo, "poster: HTTP 404" in report) == ("owner/repo", True)
    branch, state, parent, _message = run["save_state"].call_args.args
    assert (branch, parent) == (health.STATE_BRANCH, "parent-sha")
    assert state["entries"]["data/movies/tmdb-1.json"]["problems"] == [
        "poster: HTTP 404"
    ]


def test_a_run_that_learns_nothing_saves_no_state(
    run: dict[str, MagicMock], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("sys.argv", ["catalog_health.py", "--limit", "0"])

    assert health.main() == 0

    run["publish_report"].assert_called_once()
    run["save_state"].assert_not_called()


def test_a_saved_record_missing_a_field_is_checked_again(
    run: dict[str, MagicMock], monkeypatch: pytest.MonkeyPatch
) -> None:
    incomplete: dict[str, Any] = {"checked": "2026-10-12", "hash": "h", "problems": []}
    run["load_state"].return_value = (
        {"entries": {"data/movies/tmdb-1.json": incomplete}},
        "parent-sha",
    )
    monkeypatch.setattr("sys.argv", ["catalog_health.py", "--limit", "1"])

    assert health.main() == 0

    run["entry_findings"].assert_called_once()
    state = run["save_state"].call_args.args[1]
    assert state["entries"]["data/movies/tmdb-1.json"]["warnings"] == []


def test_a_failed_run_reports_why(
    run: dict[str, MagicMock],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr("sys.argv", ["catalog_health.py"])
    run["load_state"].side_effect = RuntimeError("state branch unreadable")

    assert health.main() == 1

    assert "state branch unreadable" in capsys.readouterr().err
