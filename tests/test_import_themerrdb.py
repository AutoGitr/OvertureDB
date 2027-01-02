"""Unit tests for the ThemerrDB import script."""

lazy import json
lazy from collections.abc import Callable
lazy from dataclasses import dataclass
lazy from pathlib import Path
lazy from typing import Any
lazy from unittest.mock import MagicMock, patch

lazy import pytest

lazy from schema.contract import validate_entry
lazy from scripts import import_themerrdb as importer
lazy from scripts.catalog import planned_file_changes
lazy from tests.builders import collection, movie, show


def test_parse_year() -> None:
    assert importer.parse_year("2014-10-10") == 2014
    assert importer.parse_year("1995") == 1995
    assert importer.parse_year(None) is None
    assert importer.parse_year("") is None
    assert importer.parse_year("0999-01-01") is None
    assert importer.parse_year("not-a-date") is None


@dataclass(slots=True, frozen=True)
class Checkout:
    """An OvertureDB checkout beside a ThemerrDB export."""

    root: Path

    @property
    def data(self) -> Path:
        return self.root / "data"

    @property
    def movies(self) -> Path:
        return self.data / "movies"

    @property
    def upstream(self) -> Path:
        return self.root / "upstream"

    @property
    def upstream_movies(self) -> Path:
        return self.upstream / "movies" / "themoviedb"

    @property
    def upstream_shows(self) -> Path:
        return self.upstream / "tv_shows" / "themoviedb"

    @property
    def upstream_collections(self) -> Path:
        return self.upstream / "movie_collections" / "themoviedb"

    def write_existing(self, name: str = "tmdb-1.json", **changes: Any) -> Path:
        path = self.movies / name
        path.write_text(json.dumps(movie(**changes)))
        return path

    def write_upstream(self, name: str = "1.json", **changes: Any) -> Path:
        path = self.upstream_movies / name
        path.write_text(json.dumps({**UPSTREAM_RECORD, **changes}))
        return path

    def plan(
        self, *, limit: int | None = None
    ) -> tuple[dict[str, int], dict[str, Any]]:
        """Plan an import; return its counts and file changes."""
        stats, original, planned = importer.plan_import(
            self.upstream, self.root, limit=limit
        )
        additions, deletions = planned_file_changes(original, planned, self.root)
        return stats, {"additions": additions, "deletions": deletions}

    def run_import(self, *, limit: int | None = None) -> dict[str, int]:
        """Plan an import and, when it has no errors, apply it as a commit would."""
        stats, changes = self.plan(limit=limit)
        if not stats["skipped_error"]:
            self.apply(changes)
        return stats

    def apply(self, changes: dict[str, Any]) -> None:
        """Write planned changes to the checkout, as publication commits them."""
        for name, content in changes["additions"].items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)
        for name in changes["deletions"]:
            (self.root / name).unlink()


UPSTREAM_RECORD = {
    "id": 1,
    "title": "Imported movie",
    "youtube_theme_url": "https://youtu.be/4xdyx5NVUhI",
}


@pytest.fixture
def checkout(tmp_path: Path) -> Checkout:
    checkout = Checkout(tmp_path)
    checkout.movies.mkdir(parents=True)
    checkout.upstream_movies.mkdir(parents=True)
    checkout.upstream_shows.mkdir(parents=True)
    checkout.upstream_collections.mkdir(parents=True)
    return checkout


def test_a_theme_and_imdb_id_are_added_to_a_curated_entry(checkout: Checkout) -> None:
    held: dict[str, Any] = {
        "title": "'71",
        "tvdb_id": 4092,
        "youtube_id_overturedb": "original_yt",
    }
    path = checkout.write_existing(**held)
    checkout.write_upstream(imdb_id="tt2614684", poster_path="/upstream.jpg")
    assert checkout.run_import()["updated"] == 1
    assert json.loads(path.read_text()) == movie(
        **held, imdb_id="tt2614684", youtube_id_themerrdb="4xdyx5NVUhI"
    )


def test_a_new_entry_holds_the_theme_and_what_names_the_title(
    checkout: Checkout,
) -> None:
    checkout.write_upstream(
        id=10, release_date="2023-05-12", imdb_id="tt9", backdrop_path="/new.jpg"
    )
    upstream = {
        "id": 10,
        "youtube_theme_url": "https://youtu.be/4xdyx5NVUhI",
        "poster_path": "/poster.jpg",
    }
    for folder, record in (
        (
            checkout.upstream_shows,
            {
                "name": "New Show",
                "first_air_date": "2021-04-01",
                "seasons": [{"season_number": 1, "poster_path": "/s1.jpg"}],
            },
        ),
        (
            checkout.upstream_collections,
            {
                "name": "Star Wars Collection",
                "parts": [{"id": 11, "release_date": "1977-05-25"}],
            },
        ),
    ):
        (folder / "10.json").write_text(json.dumps({**upstream, **record}))

    assert checkout.run_import()["added"] == 3

    named: dict[str, Any] = {
        "tmdb_id": 10,
        "poster_url": None,
        "youtube_id_themerrdb": "4xdyx5NVUhI",
    }
    saved = {
        path.parent.name: json.loads(path.read_text())
        for path in checkout.data.rglob("*.json")
    }
    assert saved == {
        "movies": movie(title="Imported movie", year=2023, imdb_id="tt9", **named),
        "shows": show(title="New Show", year=2021, **named),
        "collections": collection(title="Star Wars Collection"),
    }


def test_a_title_without_a_theme_is_not_added(checkout: Checkout) -> None:
    checkout.write_upstream(youtube_theme_url=None)
    assert checkout.run_import()["skipped_no_theme"] == 1
    assert not list(checkout.data.rglob("*.json"))


def test_a_theme_whose_video_is_gone_is_left_out_until_it_returns(
    checkout: Checkout,
) -> None:
    gone = {"video_id": "4xdyx5NVUhI", "status": "unavailable"}
    stub = checkout.write_existing(poster_url=None, youtube_id_themerrdb="4xdyx5NVUhI")
    curated = checkout.write_existing(
        "tmdb-2.json", tmdb_id=2, youtube_id_themerrdb="4xdyx5NVUhI"
    )
    for tmdb_id in (1, 2, 3):
        checkout.write_upstream(
            f"{tmdb_id}.json", id=tmdb_id, youtube_theme_availability=gone
        )
    stats = checkout.run_import()
    assert (stats["removed"], stats["updated"], stats["skipped_no_theme"]) == (1, 1, 1)
    assert not stub.exists()
    assert json.loads(curated.read_text())["youtube_id_themerrdb"] is None

    checkout.write_upstream(
        "2.json", id=2, youtube_theme_availability={**gone, "status": "available"}
    )
    assert checkout.run_import()["updated"] == 1
    assert json.loads(curated.read_text())["youtube_id_themerrdb"] == "4xdyx5NVUhI"


@pytest.mark.parametrize(
    "availability",
    [
        pytest.param(
            {"video_id": "4xdyx5NVUhI", "status": "available", "embeddable": False},
            id="not embeddable",
        ),
        pytest.param(
            {"video_id": "replaced123", "status": "unavailable"},
            id="result for an earlier theme",
        ),
        pytest.param("unknown", id="malformed"),
    ],
)
def test_a_theme_not_known_to_be_gone_is_imported(
    checkout: Checkout, availability: object
) -> None:
    checkout.write_upstream(youtube_theme_availability=availability)
    assert checkout.run_import()["added"] == 1


def test_boolean_id_cannot_update_numeric_identity(checkout: Checkout) -> None:
    path = checkout.write_existing()
    before = path.read_bytes()
    checkout.write_upstream(id=True)
    stats = checkout.run_import()
    assert stats["skipped_invalid"] == 1
    assert path.read_bytes() == before


def test_conflicting_identifiers_leave_curated_records_unchanged(
    checkout: Checkout, subtests: pytest.Subtests
) -> None:
    first = checkout.write_existing(imdb_id="tt1")
    second = checkout.write_existing("tmdb-2.json", tmdb_id=2, imdb_id="tt2")
    before = [path.read_bytes() for path in (first, second)]
    conflicts: list[dict[str, Any]] = [
        {"imdb_id": "tt2"},
        {"id": 3, "imdb_id": "tt1"},
        {"imdb_id": "tt3"},
    ]
    for changes in conflicts:
        with subtests.test(changes=changes):
            checkout.write_upstream(**changes)
            assert checkout.run_import()["skipped_error"] == 1
            assert [path.read_bytes() for path in (first, second)] == before


def test_imdb_only_match_preserves_identity(checkout: Checkout) -> None:
    path = checkout.write_existing("imdb-tt1.json", tmdb_id=None, imdb_id="tt1")
    checkout.write_upstream(imdb_id="tt1")
    assert checkout.run_import()["updated"] == 1
    saved = json.loads(path.read_text())
    assert saved["tmdb_id"] is None
    assert saved["youtube_id_themerrdb"] == "4xdyx5NVUhI"
    before = path.read_bytes()
    assert checkout.run_import()["skipped_unchanged"] == 1
    assert path.read_bytes() == before
    assert len(list(checkout.data.rglob("*.json"))) == 1


def test_theme_adopted_by_themerrdb_is_cleared_and_reported(checkout: Checkout) -> None:
    path = checkout.write_existing(
        youtube_id_overturedb="4xdyx5NVUhI",
        youtube_id_themerrdb=None,
    )
    checkout.write_upstream(youtube_theme_url="https://youtu.be/4xdyx5NVUhI")
    stats, changes = checkout.plan()
    checkout.apply(changes)
    assert stats["updated"] == 1
    saved = json.loads(path.read_text())
    assert saved["youtube_id_overturedb"] is None
    assert saved["youtube_id_themerrdb"] == "4xdyx5NVUhI"
    validate_entry(saved)


def test_existing_matching_theme_is_skipped_unchanged(checkout: Checkout) -> None:
    checkout.write_existing(youtube_id_themerrdb="4xdyx5NVUhI")
    checkout.write_upstream()
    assert checkout.run_import()["skipped_unchanged"] == 1


def test_planning_and_importing_agree_for_repeated_new_records(
    checkout: Checkout,
) -> None:
    checkout.write_upstream()
    checkout.write_upstream("duplicate.json")
    planned, _ = checkout.plan()
    assert not list(checkout.data.rglob("*.json"))
    assert planned["added"] == 1
    assert planned["skipped_unchanged"] == 1
    assert checkout.run_import() == planned


def test_planning_never_changes_an_existing_file(checkout: Checkout) -> None:
    path = checkout.write_existing()
    before = path.read_bytes()
    checkout.write_upstream()
    assert checkout.plan()[0]["updated"] == 1
    assert path.read_bytes() == before


def test_missing_source_folder_fails_before_any_updates(checkout: Checkout) -> None:
    path = checkout.write_existing()
    before = path.read_bytes()
    checkout.write_upstream()
    checkout.upstream_shows.rmdir()
    with pytest.raises(ValueError, match="directory does not exist"):
        checkout.run_import()
    assert path.read_bytes() == before


def test_invalid_existing_file_is_never_overwritten(checkout: Checkout) -> None:
    path = checkout.movies / "tmdb-1.json"
    path.write_text("{broken")
    checkout.write_upstream()
    with pytest.raises(ValueError, match=r"Expecting property name enclosed in double"):
        checkout.run_import()
    assert path.read_text() == "{broken"


def test_duplicate_existing_identities_fail_before_writing(checkout: Checkout) -> None:
    first = checkout.write_existing()
    checkout.write_existing("imdb-tt1.json", imdb_id="tt1")
    before = first.read_bytes()
    checkout.write_upstream()
    with pytest.raises(ValueError, match="Duplicate catalog identity"):
        checkout.run_import()
    assert first.read_bytes() == before


def test_malformed_records_are_reported_and_other_records_are_processed(
    checkout: Checkout, capsys: pytest.CaptureFixture[str]
) -> None:
    checkout.write_upstream()
    (checkout.upstream_movies / "bad.json").write_text("[]")
    (checkout.upstream_movies / "broken.json").write_text("{broken")
    stats = checkout.run_import()
    reported = capsys.readouterr().err
    assert "bad.json" in reported
    assert "broken.json" in reported
    assert stats["skipped_error"] == 2
    assert stats["added"] == 1
    assert list(checkout.data.rglob("*.json")) == []


def test_limit_is_positive_and_applies_across_media_types(checkout: Checkout) -> None:
    checkout.write_upstream()
    (checkout.upstream_shows / "1.json").write_text(
        json.dumps({**UPSTREAM_RECORD, "name": "Imported show"})
    )
    for limit in (0, -1):
        with pytest.raises(ValueError, match="positive integer"):
            checkout.run_import(limit=limit)
    assert checkout.run_import(limit=1)["scanned"] == 1
    assert not (checkout.data / "shows").exists()
    assert checkout.run_import()["added"] == 1
    assert (checkout.data / "shows" / "tmdb-1.json").exists()


@patch.object(importer.publication, "publish")
def test_an_import_creates_a_signed_commit_only_when_entries_change(
    publish: MagicMock,
    checkout: Checkout,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GITHUB_REPOSITORY", "AutoGitr/OvertureDB")
    checkout.write_upstream()
    importer.import_themerrdb(checkout.upstream, checkout.root)
    args = publish.call_args.args
    assert args[0] == "AutoGitr/OvertureDB"
    assert args[1] == checkout.root
    plan = args[2](checkout.root)
    assert plan[0] == "Import ThemerrDB themes (1 added, 0 updated)"
    assert "data/movies/tmdb-1.json" in plan[2]
    assert args[3]() is True
    assert not list(checkout.movies.glob("*.json"))
    checkout.run_import()
    assert args[2](checkout.root) is None


def test_cli_reports_missing_input_as_failure(
    checkout: Checkout, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_REPOSITORY", "AutoGitr/OvertureDB")

    def publish(
        _repo: str,
        root: Path,
        prepare: Callable[[Path], object],
        _authorize: Callable[[], bool],
    ) -> object:
        return prepare(root)

    with (
        patch(
            "sys.argv",
            ["import_themerrdb.py", "--themerr-dir", str(checkout.root / "missing")],
        ),
        patch.object(
            importer.publication,
            "publish",
            side_effect=publish,
        ),
    ):
        assert importer.main() == 1


@patch.object(
    importer.publication, "publish", MagicMock(side_effect=RuntimeError("head moved"))
)
def test_failed_commit_preserves_local_catalog_for_retry(
    checkout: Checkout,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
    checkout.write_upstream()
    with pytest.raises(RuntimeError, match="head moved"):
        importer.import_themerrdb(checkout.upstream, checkout.root)
    assert not list(checkout.movies.glob("*.json"))


def test_cli_prints_the_import_counts(
    checkout: Checkout,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        "sys.argv", ["import_themerrdb.py", "--themerr-dir", str(checkout.upstream)]
    )
    with patch.object(
        importer, "import_themerrdb", return_value={"added": 2, "updated": 1}
    ) as imported:
        assert importer.main() == 0
    assert imported.call_args.args[0] == checkout.upstream
    assert "added: 2" in capsys.readouterr().out


def test_an_import_with_unreadable_records_publishes_nothing(
    checkout: Checkout, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
    checkout.write_upstream()
    (checkout.upstream_movies / "bad.json").write_text("[]")
    with patch.object(importer.publication, "publish") as publish:
        importer.import_themerrdb(checkout.upstream, checkout.root)
    with pytest.raises(ValueError, match="contains errors; nothing was published"):
        publish.call_args.args[2](checkout.root)


def test_a_new_entry_needs_a_usable_title(checkout: Checkout) -> None:
    for title in (["not", "text"], "   ", None):
        checkout.write_upstream(title=title)
        assert checkout.plan()[0]["skipped_invalid"] == 1
    checkout.write_upstream(title="x" * 250)
    _, changes = checkout.plan()
    created = json.loads(changes["additions"]["data/movies/tmdb-1.json"])
    assert created["title"] == "x" * 200


def test_a_removed_theme_clears_without_an_upstream_imdb_id(
    checkout: Checkout,
) -> None:
    path = checkout.write_existing(youtube_id_themerrdb="4xdyx5NVUhI")
    checkout.write_upstream(youtube_theme_url=None)
    assert checkout.run_import()["updated"] == 1
    saved = json.loads(path.read_text())
    assert (saved["youtube_id_themerrdb"], saved.get("imdb_id")) == (None, None)


def test_upstream_theme_removal_drops_uncurated_stubs_and_clears_curated_entries(
    checkout: Checkout, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub = checkout.write_existing(
        "tmdb-1.json", tmdb_id=1, poster_url=None, youtube_id_themerrdb="4xdyx5NVUhI"
    )
    curated = checkout.write_existing(
        "tmdb-2.json",
        tmdb_id=2,
        poster_url="https://image.tmdb.org/t/p/original/curated.jpg",
        youtube_id_themerrdb="4xdyx5NVUhI",
    )
    untouched = checkout.write_existing(
        "tmdb-3.json", tmdb_id=3, youtube_id_themerrdb=None
    )
    checkout.write_upstream("1.json", id=1, youtube_theme_url=None)
    checkout.write_upstream("2.json", id=2, imdb_id="tt0000002", youtube_theme_url=None)
    checkout.write_upstream("3.json", id=3, youtube_theme_url=None)

    monkeypatch.setenv("GITHUB_REPOSITORY", "AutoGitr/OvertureDB")
    with patch.object(importer.publication, "publish") as publish:
        importer.import_themerrdb(checkout.upstream, checkout.root)
        commit = publish.call_args.args[2](checkout.root)
        assert commit is not None
        assert commit[0] == "Import ThemerrDB themes (0 added, 1 updated, 1 removed)"

    stats = checkout.run_import()
    assert stats["removed"] == 1
    assert stats["updated"] == 1
    assert stats["skipped_no_theme"] == 1
    assert not stub.exists()
    assert untouched.exists()
    saved = json.loads(curated.read_text())
    assert saved["youtube_id_themerrdb"] is None
    assert saved.get("imdb_id") == "tt0000002"
    validate_entry(saved)
