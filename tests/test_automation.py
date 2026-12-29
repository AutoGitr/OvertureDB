"""Security boundaries for public issue input and privileged automation."""

lazy import json
lazy import socket
lazy from collections.abc import Callable
lazy from email.message import Message
lazy from pathlib import Path
lazy from typing import Any
lazy from unittest.mock import MagicMock, patch
lazy from urllib.error import HTTPError, URLError

lazy import pytest

lazy from scripts import automation
lazy from scripts.catalog import TransientError
lazy from tests.builders import (
    form,
    movie,
    movie_entry,
    redirected,
    show,
    tmdb,
    write_archive,
    write_entry,
)


@pytest.fixture(autouse=True)
def theme_problem(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """Every contributed theme plays, unless a test says otherwise."""
    check = MagicMock(return_value=None)
    monkeypatch.setattr(automation, "theme_problem", check)
    return check


@pytest.fixture(autouse=True)
def theme_seconds(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """Every contributed theme lasts a few minutes, unless a test says otherwise."""
    length = MagicMock(return_value=215)
    monkeypatch.setattr(automation, "theme_seconds", length)
    return length


#: The real check, which the autouse fixture below replaces in other tests.
IS_ADMIN = automation.is_admin


@pytest.fixture(autouse=True)
def admin(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """Issues are opened by contributors, unless a test says an admin opened one."""
    check = MagicMock(return_value=False)
    monkeypatch.setattr(automation, "is_admin", check)
    return check


def issue(**changes: Any) -> dict[str, Any]:
    return {
        "number": 12,
        "user": {"login": "contributor"},
        "state": "open",
        "body": "body",
        "title": "Title",
        "labels": [{"name": "movie"}],
        "updated_at": "2026-09-23T10:00:00Z",
        **changes,
    }


def approval_event() -> dict[str, Any]:
    return {
        "issue": issue(),
        "comment": {
            "body": "@OvertureDB-bot approve",
            "user": {"login": "maintainer"},
            "created_at": "2026-09-23T10:00:01Z",
        },
    }


def test_commands_are_exact_and_single_line(subtests: pytest.Subtests) -> None:
    for text in (
        "hello",
        "@OvertureDB-bot rejected",
        "@OvertureDB-bot approve now",
        "@OvertureDB-bot reject\napprove",
        "@OvertureDB-bot approve\nmalicious",
    ):
        with subtests.test(text=text):
            assert automation.parse_command(text) is None
    assert automation.parse_command("  @OvertureDB-bot approve\r\n") == (
        "approve",
        "",
    )
    assert automation.parse_command("@OvertureDB-bot reject wrong artwork") == (
        "reject",
        "wrong artwork",
    )


def test_invalid_issue_state_or_ambiguous_kind_is_rejected(
    subtests: pytest.Subtests,
) -> None:
    invalid: list[dict[str, Any]] = [
        {"state": "closed"},
        {"pull_request": {}},
        {"labels": []},
        {"labels": [{"name": "bug"}]},
        {"labels": issue()["labels"] + [{"name": "show"}]},
    ]
    for changes in invalid:
        with (
            subtests.test(changes=changes),
            pytest.raises(
                ValueError,
                match=r"Use one open movie, show, collection, bulk or preset",
            ),
        ):
            automation.contribution_kind(issue(**changes))


def test_user_text_cannot_close_code_fence() -> None:
    result = automation.fenced("```\n@someone\n````")
    assert result.startswith("`````text\n")
    assert result.endswith("\n`````")


def comment(body: str) -> dict[str, Any]:
    return {"id": 1, "user": {"login": "github-actions[bot]"}, "body": body}


@pytest.fixture
def root(tmp_path: Path) -> Path:
    (tmp_path / "data/movies").mkdir(parents=True)
    return tmp_path


@pytest.fixture
def archive(root: Path) -> Path:
    return root / "export.zip"


@pytest.fixture
def publisher(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Exercise approval orchestration; guard execution has integration tests."""

    def publish(
        repo: str,
        _root: Path,
        prepare: Callable[[Path], automation.publication.Commit | None],
        authorize: Callable[[], bool],
    ) -> str | None:
        plan = prepare(root)
        if plan is None or not authorize():
            return None
        headline, body, additions, deletions = plan
        return automation.github.commit_files(
            repo,
            "main",
            "base-sha",
            headline=headline,
            body=body,
            additions=additions,
            deletions=deletions,
        )

    monkeypatch.setattr(automation.publication, "publish", publish)


@patch.object(automation, "public_https_destination")
@patch.object(automation, "build_opener")
def test_download_enforces_actual_bytes_without_content_length(
    opener: MagicMock,
    destination: MagicMock,
    archive: Path,
) -> None:
    response = MagicMock()
    response.read.side_effect = [b"a" * 6, b"b" * 6, b""]
    opener.return_value.open.return_value.__enter__.return_value = response
    with (
        patch.object(automation, "MAX_ARCHIVE_BYTES", 10),
        pytest.raises(ValueError, match="limit"),
    ):
        automation.download_archive(
            "https://github.com/user-attachments/assets/abc-123", archive
        )
    assert destination.call_args_list[-1].kwargs["allowed_hosts"] == {"github.com"}


@patch.object(
    socket,
    "getaddrinfo",
    MagicMock(return_value=[(2, 1, 6, "", ("93.184.216.34", 443))]),
)
@patch.object(automation, "build_opener")
def test_an_attachment_is_redirected_only_to_githubs_storage(opener: MagicMock) -> None:
    response = opener.return_value.open.return_value.__enter__.return_value
    response.read.return_value = b""
    automation.download_attachment("https://github.com/user-attachments/assets/a", 1)
    [handler] = opener.call_args.args
    target = "https://objects.githubusercontent.com/export.zip"
    assert redirected(handler, target) == target
    for refused in ("https://127.0.0.1/private", "https://image.tmdb.org/a.zip"):
        with pytest.raises(ValueError, match="public HTTPS on an allowed host"):
            redirected(handler, refused)


@patch.object(automation, "public_https_destination", MagicMock())
@patch.object(automation, "build_opener")
def test_an_attachment_within_its_limit_is_read_whole(
    opener: MagicMock, archive: Path
) -> None:
    response = opener.return_value.open.return_value.__enter__.return_value
    response.read.side_effect = [b"a" * 6, b"b" * 4, b""]
    automation.download_archive(
        "https://github.com/user-attachments/assets/abc-123", archive
    )
    assert archive.read_bytes() == b"aaaaaabbbb"


@patch.object(automation, "build_opener")
def test_only_github_attachments_are_downloaded(opener: MagicMock) -> None:
    with pytest.raises(ValueError, match="so GitHub hosts it"):
        automation.download_attachment("https://evil.test/archive.zip", 10)
    opener.assert_not_called()


@patch.object(automation, "build_opener")
def test_non_attachment_or_multiple_links_never_download(
    opener: MagicMock,
    archive: Path,
) -> None:
    for body in (
        "https://evil.test/archive.zip",
        "https://github.com/user-attachments/assets/a https://github.com/user-attachments/assets/b",
    ):
        with pytest.raises(
            ValueError, match=r"Attach exactly one GitHub\-hosted selections ZIP\."
        ):
            automation.download_archive(body, archive)
    opener.assert_not_called()


@patch.object(automation, "check_art_url")
def test_only_submitted_artwork_is_checked(
    probe: MagicMock,
) -> None:
    old = movie_entry()
    new = movie_entry(background_url=tmdb("new"))
    sizes = {old.get("poster_url"): (1000, 1000), new["background_url"]: (1920, 1080)}
    probe.side_effect = sizes.get
    assert automation.check_submission(new, old) == []
    probe.assert_called_once_with(new["background_url"])
    with pytest.raises(ValueError, match="1% rule"):
        automation.check_submission(new, None)


@pytest.mark.parametrize(
    "refusal",
    [
        HTTPError(tmdb("new"), 403, "Forbidden", Message(), None),
        URLError("timed out"),
        ValueError("Artwork response is not a JPEG or PNG image"),
    ],
)
def test_artwork_that_cannot_be_checked_is_named(refusal: Exception) -> None:
    old = movie_entry()
    new = movie_entry(background_url=tmdb("new"))
    with (
        patch.object(automation, "check_art_url", side_effect=refusal),
        pytest.raises(ValueError, match="edit the issue to check again") as raised,
    ):
        automation.check_submission(new, old)
    assert f"The background {tmdb('new')} could not be checked" in str(raised.value)
    assert str(refusal) in str(raised.value)


@patch.object(automation, "check_art_url")
def test_submitted_artwork_below_the_recommended_resolution_is_a_warning(
    probe: MagicMock,
) -> None:
    old = movie_entry()
    new = movie_entry(background_url=tmdb("new"))
    sizes = {old.get("poster_url"): (800, 1200), new["background_url"]: (960, 540)}
    probe.side_effect = sizes.get
    assert automation.check_submission(new, old) == [
        (
            f"The background {new['background_url']}: 960x540 is below the "
            "recommended 1280x720."
        )
    ]


@patch.object(automation, "check_art_url", MagicMock(return_value=None))
def test_unmeasured_artwork_is_not_rejected() -> None:
    automation.check_submission(movie_entry(), None)


@patch.object(automation, "check_art_url", MagicMock(return_value=None))
def test_a_submitted_theme_must_play_on_youtube(theme_problem: MagicMock) -> None:
    old = movie_entry(youtube_id_overturedb="AB96CvvLZKc")
    automation.check_submission(old, old)
    theme_problem.assert_not_called()
    new = movie_entry(youtube_id_overturedb="4xdyx5NVUhI")
    theme_problem.return_value = "removed"
    with pytest.raises(ValueError, match="4xdyx5NVUhI is removed on YouTube"):
        automation.check_submission(new, old)
    theme_problem.side_effect = TransientError("HTTP 500")
    with pytest.raises(ValueError, match="Edit the issue to check again"):
        automation.check_submission(new, None)


@patch.object(automation, "check_art_url", MagicMock(return_value=None))
def test_a_submitted_theme_lasts_20_seconds_to_10_minutes(
    theme_seconds: MagicMock,
) -> None:
    new = movie_entry(youtube_id_overturedb="4xdyx5NVUhI")
    for seconds in (20, 600):
        theme_seconds.return_value = seconds
        automation.check_submission(new, None)
    for seconds in (19, 601):
        theme_seconds.return_value = seconds
        with pytest.raises(ValueError, match=f"is {seconds} seconds long"):
            automation.check_submission(new, None)
    theme_seconds.return_value = None
    assert automation.check_submission(new, None) == [
        (
            "The theme https://www.youtube.com/watch?v=4xdyx5NVUhI: YouTube did not "
            "say how long it is."
        )
    ]


@patch.object(automation, "check_art_url", MagicMock(return_value=None))
def test_an_update_shows_its_reason_changes_and_diff(root: Path) -> None:
    write_entry(root, movie(tmdb_id=None, imdb_id="tt1", poster_url=None))
    update = issue(
        body=form(
            imdb_id="tt1", poster_url=tmdb("p"), title="Renamed", reason="Its name"
        )
    )
    plan = automation.evaluate_issue("AutoGitr/OvertureDB", update, root)
    assert plan.headline == "Update movie: Renamed (2026) (#12)"
    assert plan.is_modification
    assert list(plan.additions) == ["data/movies/tmdb-1.json"]
    assert plan.deletions == ["data/movies/imdb-tt1.json"]
    assert plan.preview_body.startswith(
        "**Reason:** Its name\n\n"
        "- **Added:** `tmdb_id=1`\n"
        f"- **Poster:** [View image](<{tmdb('p')}>)\n\n"
        "```diff\n--- a/data/movies/imdb-tt1.json\n+++ b/data/movies/tmdb-1.json\n"
    )


@patch.object(automation, "check_art_url", MagicMock(return_value=None))
def test_only_a_change_to_what_was_reviewed_needs_another_approval(root: Path) -> None:
    held = show("s1")
    write_entry(root, held)
    update = issue(
        labels=[{"name": "show"}],
        body=form(
            title="A Show",
            background_url=tmdb("bg"),
            seasons=f"2={tmdb('s2')}",
            reason="Better images",
        ),
    )

    def fingerprint(**main: object) -> str:
        write_entry(root, {**held, **main})
        return automation.evaluate_issue("owner/repo", update, root).fingerprint

    reviewed = fingerprint()
    third = [{"season_num": 3, "poster_url": tmdb("s3")}]
    assert fingerprint(youtube_id_themerrdb="AB96CvvLZKc") == reviewed
    assert fingerprint(seasons=third) == reviewed
    assert fingerprint(background_url=tmdb("other")) != reviewed
    assert fingerprint(seasons=show("s1", "other")["seasons"]) != reviewed


@patch.object(automation, "check_art_url", MagicMock(return_value=(800, 1200)))
def test_a_season_poster_below_the_recommended_resolution_is_flagged(
    root: Path,
) -> None:
    write_entry(root, show("s1"))
    update = issue(
        labels=[{"name": "show"}],
        body=form(title="A Show", seasons=f"2={tmdb('s2')}"),
    )
    plan = automation.evaluate_issue("AutoGitr/OvertureDB", update, root)
    assert plan.headline == "Update show: A Show (2026) (#12)"
    assert plan.preview_body.startswith("> [!WARNING]")
    assert f"> - The poster {tmdb('s2')}: 800x1200 is below" in plan.preview_body
    assert tmdb("s1") not in plan.preview_body.split("```diff")[0]


@patch.object(automation, "check_art_url", MagicMock(return_value=None))
def test_a_change_to_no_media_is_previewed_as_its_diff_alone(root: Path) -> None:
    write_entry(root, movie())
    update = issue(body=form(title="Renamed", reason="Official title"))
    plan = automation.evaluate_issue("AutoGitr/OvertureDB", update, root)
    assert plan.preview_body.startswith("**Reason:** Official title\n\n```diff\n")


def test_a_removal_shows_what_leaves(root: Path) -> None:
    write_entry(root, movie())
    remove = issue(body=form(remove=True, reason="Not a film"))
    plan = automation.evaluate_issue("AutoGitr/OvertureDB", remove, root)
    assert plan.headline == "Remove movie: A Movie (2026) (#12)"
    assert plan.additions == {}
    assert plan.deletions == ["data/movies/tmdb-1.json"]
    assert f"- **Poster:** [Current](<{tmdb('movie')}>) → _None_" in plan.preview_body


@patch.object(automation, "download_archive")
def test_evaluate_bulk_success_and_validation_errors(
    download: MagicMock, root: Path
) -> None:
    bulk_issue = issue(
        labels=[{"name": "bulk"}],
        body="https://github.com/user-attachments/assets/abc",
    )

    def write_valid(_body: str, target: Path) -> None:
        write_archive(target, movie())

    def write_invalid(_body: str, target: Path) -> None:
        write_archive(target, movie(tmdb_id=2, year=False))

    download.side_effect = write_valid
    plan = automation.evaluate_issue("AutoGitr/OvertureDB", bulk_issue, root)
    assert plan.headline == "Bulk contribution: 1 added, 0 updated (#12)"
    assert "data/movies/tmdb-1.json" in plan.additions

    # If all entries already exist, NoChangesError is raised
    write_entry(root, movie())
    with pytest.raises(automation.NoChangesError):
        automation.evaluate_issue("AutoGitr/OvertureDB", bulk_issue, root)

    # Malformed record in bulk archive raises ValueError
    download.side_effect = write_invalid
    with pytest.raises(ValueError, match="Bulk validation failed"):
        automation.evaluate_issue("AutoGitr/OvertureDB", bulk_issue, root)


def test_format_bulk_errors_and_conflict_message() -> None:
    errors = [
        "data/movies/tmdb-1.json: Conflicting `tvdb_id`: existing=`10`, incoming=`20`",
        "plain error without separator",
    ]
    formatted = automation.format_bulk_errors(errors)
    assert "Bulk validation failed with 2 errors:" in formatted
    assert (
        "- `data/movies/tmdb-1.json`: Conflicting `tvdb_id`: "
        "existing=`10`, incoming=`20`"
    ) in formatted
    assert "- plain error without separator" in formatted

    many = [f"file-{i}.json: error" for i in range(60)]
    formatted_many = automation.format_bulk_errors(many)
    assert "Bulk validation failed with 60 errors:" in formatted_many
    assert "... and 10 more errors" in formatted_many


def test_format_bulk_summary_table() -> None:
    res: dict[str, Any] = {
        "overwrite": False,
        "total_incoming": 2920,
        "entries": {
            "new": {"movie": 900, "show": 200, "collection": 72},
            "updated": {"movie": 1000, "show": 300, "collection": 68},
            "overwritten": {},
            "unchanged": {"movie": 300, "show": 50, "collection": 30},
        },
        "changes": {
            "identifiers": {"filled": 1368},
            "posters": {"added": 1172, "filled": 1200},
            "themes": {"added": 250, "filled": 50},
        },
    }
    table = automation.format_bulk_summary(res)
    assert table.startswith("This contribution adds new entries and fills only")
    assert "| Entries | Movies | Shows | Collections | Total |" in table
    assert "| **New entries** | 900 | 200 | 72 | 1,172 |" in table
    assert "| **Filled gaps** | 1,000 | 300 | 68 | 1,368 |" in table
    assert "| **Overwritten** | 0 | 0 | 0 | 0 |" in table
    assert "| **Unchanged** | 300 | 50 | 30 | 380 |" in table
    assert "| **Total in export** | 2,200 | 550 | 170 | 2,920 |" in table
    assert "| Changes | In new entries | Filled | Replaced | Total |" in table
    assert "| Identifiers | 0 | 1,368 | 0 | 1,368 |" in table
    assert "| Posters | 1,172 | 1,200 | 0 | 2,372 |" in table
    assert "| **Total** | 1,422 | 2,618 | 0 | 4,040 |" in table
    assert "Backgrounds" not in table

    admin = automation.format_bulk_summary({**res, "overwrite": True})
    assert admin.startswith("> [!IMPORTANT]\n> Opened by an admin")


@patch.object(automation, "download_archive")
def test_an_admins_bulk_contribution_overwrites_and_says_so(
    download: MagicMock, admin: MagicMock, root: Path
) -> None:
    write_entry(root, movie())
    replacement = tmdb("replacement")

    def write(_body: str, target: Path) -> None:
        write_archive(target, movie(poster_url=replacement))

    download.side_effect = write
    bulk = issue(
        labels=[{"name": "bulk"}], body="https://github.com/user-attachments/assets/abc"
    )

    with pytest.raises(automation.NoChangesError):
        automation.evaluate_issue("AutoGitr/OvertureDB", bulk, root)
    admin.return_value = True
    plan = automation.evaluate_issue("AutoGitr/OvertureDB", bulk, root)

    admin.assert_called_with("AutoGitr/OvertureDB", "contributor")
    assert plan.headline == "Bulk contribution: 0 added, 0 updated, 1 overwritten (#12)"
    assert plan.is_modification
    assert "<summary><b>Overwritten (1)</b></summary>" in plan.preview_body
    assert f"[New](<{replacement}>)" in plan.preview_body
    assert json.loads(plan.additions["data/movies/tmdb-1.json"])["poster_url"] == (
        replacement
    )


@patch.object(automation.github, "api")
def test_only_the_admin_permission_is_admin(api: MagicMock) -> None:
    for permission, expected in (("admin", True), ("maintain", False)):
        api.return_value = {"permission": permission}
        assert IS_ADMIN("AutoGitr/OvertureDB", "someone") is expected
    api.assert_called_with("repos/AutoGitr/OvertureDB/collaborators/someone/permission")


@patch.object(automation, "check_art_url", MagicMock(return_value=None))
@patch.object(automation.github, "pages", MagicMock(return_value=[]))
@patch.object(automation.github, "api")
def test_preview_issue_handles_ready_satisfied_and_error_states(
    api: MagicMock,
    root: Path,
) -> None:
    valid_issue = issue(
        labels=[{"name": "movie"}, {"name": "edit"}],
        body=form(year=2026, poster_url=movie()["poster_url"]),
    )
    automation.preview_issue("AutoGitr/OvertureDB", valid_issue, root)
    # Since this is a new entry (not a modification), the 'edit' label is removed
    assert any(
        call.args == ("repos/AutoGitr/OvertureDB/issues/12/labels/edit",)
        and call.kwargs == {"method": "DELETE"}
        for call in api.call_args_list
    )
    posted_body = api.call_args.args[1]["body"]
    assert "Ready for review" not in posted_body
    assert "<!-- fingerprint: " in posted_body

    # Already satisfied
    write_entry(root, movie())
    automation.preview_issue("AutoGitr/OvertureDB", valid_issue, root)
    assert "**Already satisfied**" in api.call_args.args[1]["body"]

    # A preview longer than an error comment takes is cut at a line, if one is near
    for message, kept in (("x" * 6000, 5000), ("x" * 4000 + "\n" + "y" * 2000, 4000)):
        with patch.object(
            automation, "evaluate_issue", side_effect=ValueError(message)
        ):
            automation.preview_issue("AutoGitr/OvertureDB", valid_issue, root)
        posted = api.call_args.args[1]["body"]
        assert posted.endswith("x\n\n... (error message truncated)")
        assert posted.count("x") == kept

    # Invalid issue form
    bad_issue = issue(body="### Title\nOnly title")
    automation.preview_issue("AutoGitr/OvertureDB", bad_issue, root)
    assert "**Needs attention**" in api.call_args.args[1]["body"]


@pytest.mark.usefixtures("publisher")
@patch.object(automation, "approval_is_current", MagicMock(return_value=True))
@patch.object(automation, "check_art_url", MagicMock(return_value=None))
@patch.object(automation.github, "commit_files", return_value="deadbeef")
@patch.object(automation.github, "git", MagicMock(return_value="base-sha"))
@patch.object(automation.github, "pages")
@patch.object(automation.github, "api")
def test_approve_and_reject_issue(
    api: MagicMock,
    pages: MagicMock,
    commit_files: MagicMock,
    root: Path,
) -> None:
    valid_issue = issue(
        body=form(year=2026, poster_url=movie()["poster_url"]),
    )
    plan = automation.evaluate_issue("AutoGitr/OvertureDB", valid_issue, root)
    # 1. Stale / missing preview -> refreshes preview and does not commit
    pages.return_value = []
    automation.approve_issue(
        "AutoGitr/OvertureDB",
        valid_issue,
        {"created_at": "2026-09-23T10:05:00Z"},
        root,
    )
    commit_files.assert_not_called()
    assert "changed since the previous preview" in api.call_args.args[1]["body"]

    # 2. Matching preview -> commits directly and closes issue
    preview_body = (
        f"{automation.MARKER}\n"
        f"<!-- fingerprint: {plan.fingerprint} -->\n"
        "**Ready for review**"
    )
    pages.return_value = [
        {
            "id": 99,
            "user": {"login": automation.github.BOT_LOGIN},
            "updated_at": "2026-09-23T10:00:00Z",
            "body": preview_body,
        }
    ]
    automation.approve_issue(
        "AutoGitr/OvertureDB",
        valid_issue,
        {"created_at": "2026-09-23T10:05:00Z"},
        root,
    )
    commit_files.assert_called_once()
    assert api.call_args.args == (
        "repos/AutoGitr/OvertureDB/issues/12",
        {"state": "closed", "state_reason": "completed"},
    )

    # 3. Already satisfied on approve -> closes issue as completed without committing
    commit_files.reset_mock()
    write_entry(root, movie())
    automation.approve_issue(
        "AutoGitr/OvertureDB",
        valid_issue,
        {"created_at": "2026-09-23T10:05:00Z"},
        root,
    )
    commit_files.assert_not_called()
    assert api.call_args.args == (
        "repos/AutoGitr/OvertureDB/issues/12",
        {"state": "closed", "state_reason": "completed"},
    )

    # 4. Reject issue posts reason and closes as not_planned
    automation.reject_issue("AutoGitr/OvertureDB", valid_issue, "wrong aspect ratio")
    assert api.call_args.args == (
        "repos/AutoGitr/OvertureDB/issues/12",
        {"state": "closed", "state_reason": "not_planned"},
    )


@patch.object(automation.github, "pages")
@patch.object(automation.github, "api")
def test_an_unchanged_comment_is_not_posted_again(
    api: MagicMock, pages: MagicMock
) -> None:
    body = f"{automation.MARKER}\npreview"
    posted = {"id": 9, "user": {"login": automation.github.BOT_LOGIN}, "body": body}
    pages.return_value = [comment(body), posted]
    assert automation.upsert_comment("owner/repo", 12, body) is posted
    api.assert_not_called()


@patch.object(automation.github, "api")
def test_a_modification_is_labelled_an_edit_once(api: MagicMock) -> None:
    automation.sync_edit_label("owner/repo", issue(), is_modification=True)
    api.assert_called_once_with(
        "repos/owner/repo/issues/12/labels", {"labels": ["edit"]}
    )
    api.reset_mock()
    edit = issue(labels=[{"name": "movie"}, {"name": "edit"}])
    automation.sync_edit_label("owner/repo", edit, is_modification=True)
    api.assert_not_called()


@patch.object(automation, "approval_is_current", MagicMock(return_value=False))
@patch.object(automation, "find_preview_comment", MagicMock(return_value=None))
@patch.object(automation, "upsert_comment")
@patch.object(automation, "evaluate_issue")
@patch.object(automation.github, "api")
def test_an_approval_that_cannot_apply_leaves_the_issue_open(
    api: MagicMock, evaluate: MagicMock, upsert: MagicMock, root: Path
) -> None:
    # A withdrawn approval does not close an issue that is already satisfied.
    evaluate.side_effect = automation.NoChangesError("Already there")
    assert automation.approved_plan("owner/repo", issue(), {}, root) is None
    upsert.assert_not_called()
    evaluate.side_effect = ValueError("The poster is gone")
    assert automation.approved_plan("owner/repo", issue(), {}, root) is None
    body = upsert.call_args.args[2]
    assert "**Needs attention**\n\nThe poster is gone" in body
    api.assert_not_called()


@patch.object(automation, "preview_issue")
@patch.object(automation.github, "api")
def test_events_without_an_open_contribution_do_nothing(
    api: MagicMock,
    preview: MagicMock,
    subtests: pytest.Subtests,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    event_path = tmp_path / "event.json"
    event_path.write_text(json.dumps({"issue": {"number": 12}}))
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
    monkeypatch.setenv("GITHUB_REPOSITORY", "AutoGitr/OvertureDB")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event_path))
    for event, requested, live in (
        ("workflow_dispatch", " ", issue()),
        ("workflow_dispatch", "12", issue(state="closed")),
        ("issues", "", issue(state="closed")),
        ("issues", "", issue(labels=[])),
        ("milestone", "", issue()),
    ):
        with subtests.test(event=event, requested=requested, issue=live):
            monkeypatch.setenv("GITHUB_EVENT_NAME", event)
            monkeypatch.setenv("INPUT_ISSUE", requested)
            api.return_value = live
            automation.main()
            preview.assert_not_called()


@patch.object(automation, "approve_issue")
@patch.object(automation, "reject_issue")
@patch.object(automation, "preview_issue")
@patch.object(automation.github, "api")
def test_main_dispatches_events_and_enforces_permissions(
    api: MagicMock,
    preview: MagicMock,
    reject: MagicMock,
    approve: MagicMock,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    event_path = tmp_path / "event.json"
    monkeypatch.setenv("GITHUB_REPOSITORY", "AutoGitr/OvertureDB")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event_path))

    # Rejects non-main ref
    monkeypatch.setenv("GITHUB_REF", "refs/heads/feature")
    with pytest.raises(ValueError, match="must run on main"):
        automation.main()

    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")

    # workflow_dispatch with issue input
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    monkeypatch.setenv("INPUT_ISSUE", "12")
    event_path.write_text("{}")
    api.return_value = issue()
    automation.main()
    assert preview.call_count == 1

    # issues event
    monkeypatch.setenv("GITHUB_EVENT_NAME", "issues")
    event_path.write_text(json.dumps({"issue": {"number": 12}}))
    automation.main()
    assert preview.call_count == 2

    # issue_comment event: unauthorized user ignored, authorized user runs commands
    monkeypatch.setenv("GITHUB_EVENT_NAME", "issue_comment")
    event_path.write_text(json.dumps(approval_event()))
    api.side_effect = [issue(), {"permission": "read"}]
    automation.main()
    approve.assert_not_called()

    api.side_effect = [issue(), {"permission": "write"}]
    automation.main()
    approve.assert_called_once()

    event_path.write_text(
        json.dumps(
            {
                "issue": issue(),
                "comment": {
                    "body": "@OvertureDB-bot reject duplicate",
                    "user": {"login": "maintainer"},
                    "created_at": "2026-09-23T10:00:01Z",
                },
            }
        )
    )
    api.side_effect = [issue(), {"permission": "admin"}]
    automation.main()
    reject.assert_called_once_with("AutoGitr/OvertureDB", issue(), "duplicate")


@patch.object(automation.github, "api")
def test_a_form_issue_without_its_kind_label_gets_it(api: MagicMock) -> None:
    api.return_value = [{"name": "collection"}]
    unlabeled = issue(title="[Collection]: Alien Collection", labels=[])
    labeled = automation.with_kind_label("AutoGitr/OvertureDB", unlabeled)
    assert labeled["labels"] == [{"name": "collection"}]
    api.assert_called_once_with(
        "repos/AutoGitr/OvertureDB/issues/12/labels", {"labels": ["collection"]}
    )

    api.reset_mock()
    for other in (issue(), issue(title="Catalog health", labels=[])):
        assert automation.with_kind_label("AutoGitr/OvertureDB", other) is other
    api.assert_not_called()


@patch.object(automation, "download_archive")
def test_bulk_approval_fingerprint_changes_when_new_writes_become_possible(
    download: MagicMock, root: Path
) -> None:
    def download_export(_body: str, target: Path) -> None:
        # Copy fixed bytes: archive timestamps must not affect this test.
        target.write_bytes(archive.read_bytes())

    archive = root / "export.zip"
    write_archive(archive, movie(), movie(tmdb_id=2))
    download.side_effect = download_export
    path = root / "data/movies/tmdb-1.json"
    path.write_text(json.dumps(movie()))
    bulk = issue(labels=[{"name": "bulk"}])
    before = automation.evaluate_issue("AutoGitr/OvertureDB", bulk, root)
    path.unlink()
    after = automation.evaluate_issue("AutoGitr/OvertureDB", bulk, root)
    assert len(before.additions) == 1
    assert len(after.additions) == 2
    assert before.fingerprint != after.fingerprint


@pytest.mark.parametrize(
    "change",
    [
        {"state": "closed"},
        {"body": "new body"},
        {"title": "new title"},
        {"labels": [{"name": "bulk"}]},
    ],
)
@patch.object(automation.github, "api")
def test_approval_stops_when_issue_changes(
    api: MagicMock, change: dict[str, Any]
) -> None:
    api.return_value = issue(**change)
    assert not automation.approval_is_current("owner/repo", issue(), {})
    assert api.call_count == 1


@pytest.mark.parametrize(
    ("change", "permission", "expected"),
    [
        ({}, "write", True),
        ({}, "read", False),
        ({"body": "withdrawn"}, "write", False),
        ({"updated_at": "later"}, "write", False),
        ({"user": {"login": "other"}}, "write", False),
    ],
)
@patch.object(automation.github, "api")
def test_live_approval_must_be_unchanged_and_authorized(
    api: MagicMock, change: dict[str, Any], permission: str, expected: bool
) -> None:
    approval = {**approval_event()["comment"], "id": 7, "updated_at": "original"}
    # Status labels must not revoke an otherwise valid approval.
    live_issue = issue(labels=[{"name": "movie"}, {"name": "edit"}])
    api.side_effect = [live_issue, {**approval, **change}, {"permission": permission}]
    assert automation.approval_is_current("owner/repo", issue(), approval) is expected


@pytest.mark.usefixtures("publisher")
@patch.object(automation, "evaluate_issue")
@patch.object(automation, "find_preview_comment")
@patch.object(automation, "approval_is_current", return_value=True)
@patch.object(automation, "upsert_comment")
@patch.object(automation.github, "git", MagicMock(return_value="head"))
@patch.object(automation.github, "commit_files", side_effect=RuntimeError("head moved"))
@patch.object(automation.github, "api")
def test_failed_commit_keeps_issue_open_and_explains_recovery(
    api: MagicMock,
    commit: MagicMock,
    upsert: MagicMock,
    current: MagicMock,
    preview: MagicMock,
    evaluate: MagicMock,
    root: Path,
) -> None:
    fingerprint = "a" * 64
    evaluate.return_value = automation.Plan("title", "preview", fingerprint, {}, [])
    preview.return_value = {
        "body": f"<!-- fingerprint: {fingerprint} -->",
        "updated_at": "2026-09-23T10:00:00Z",
    }
    approval = {"created_at": "2026-09-23T10:00:01Z"}
    with pytest.raises(RuntimeError, match="head moved"):
        automation.approve_issue("owner/repo", issue(), approval, root)
    assert "Checks or commit need attention" in upsert.call_args.args[2]
    api.assert_not_called()
    commit.assert_called_once()

    commit.reset_mock()
    current.return_value = False
    automation.approve_issue("owner/repo", issue(), approval, root)
    commit.assert_not_called()


@patch.object(automation, "_evaluate_single")
def test_oversized_preview_is_rejected_before_posting(
    evaluate: MagicMock, root: Path
) -> None:
    evaluate.return_value = automation.Plan("title", "x" * 60_000, "a" * 64, {}, [])
    with pytest.raises(ValueError, match="Split the contribution"):
        automation.evaluate_issue("AutoGitr/OvertureDB", issue(), root)
