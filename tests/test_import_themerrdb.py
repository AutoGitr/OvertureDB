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
lazy from scripts.catalog import EntryIndex, planned_file_changes
lazy from tests.builders import movie
lazy from tests.changes import apply_changes


def test_parse_year() -> None:
    assert importer.parse_year("2014-10-10") == 2014
    assert importer.parse_year("1995") == 1995
    assert importer.parse_year(None) is None
    assert importer.parse_year("") is None
    assert importer.parse_year("0999-01-01") is None
    assert importer.parse_year("not-a-date") is None


def test_process_themerr_item_updates_existing_entry(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    movies_dir = data_dir / "movies"
    movies_dir.mkdir(parents=True)

    existing_file = movies_dir / "tmdb-252178.json"
    existing_data = {
        "media_type": "movie",
        "title": "'71",
        "year": 2014,
        "tmdb_id": 252178,
        "tvdb_id": 4092,
        "imdb_id": None,
        "poster_url": "https://image.tmdb.org/t/p/original/curated.jpg",
        "background_url": "https://image.tmdb.org/t/p/original/bg.jpg",
        "youtube_id_overturedb": "original_yt",
        "youtube_id_themerrdb": None,
    }
    existing_file.write_text(json.dumps(existing_data))

    index = EntryIndex.load(data_dir.parent)

    themerr_record = {
        "id": 252178,
        "imdb_id": "tt2614684",
        "title": "'71",
        "release_date": "2014-10-10",
        "youtube_theme_url": "https://www.youtube.com/watch?v=themerr_sec",
        "poster_path": "/themerr_poster.jpg",
    }

    status = importer.process_themerr_item(
        themerr_record,
        "movie",
        index,
        data_dir,
    )

    assert status == "updated"

    assert json.loads(existing_file.read_text()) == existing_data
    updated_data = index.entries[existing_file]
    assert updated_data["youtube_id_overturedb"] == "original_yt"
    assert updated_data["youtube_id_themerrdb"] == "themerr_sec"
    assert updated_data.get("imdb_id") == "tt2614684"
    assert (
        updated_data.get("poster_url")
        == "https://image.tmdb.org/t/p/original/curated.jpg"
    )
    validate_entry(updated_data)


def test_process_themerr_item_adds_new_movie(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True)

    index = EntryIndex.load(data_dir.parent)

    themerr_record = {
        "id": 99999,
        "imdb_id": "tt9999999",
        "title": "New Film",
        "release_date": "2023-05-12",
        "youtube_theme_url": "https://youtu.be/newfilmthem",
        "poster_path": "/new_poster.jpg",
        "backdrop_path": "/new_bg.jpg",
    }

    status = importer.process_themerr_item(
        themerr_record,
        "movie",
        index,
        data_dir,
    )

    assert status == "added"

    target_file = data_dir / "movies" / "tmdb-99999.json"
    assert not target_file.exists()

    saved = index.entries[target_file]
    assert saved["media_type"] == "movie"
    assert saved["title"] == "New Film"
    assert saved.get("year") == 2023
    assert saved["tmdb_id"] == 99999
    assert saved["youtube_id_overturedb"] is None
    assert saved["youtube_id_themerrdb"] == "newfilmthem"
    assert saved.get("imdb_id") == "tt9999999"
    assert saved.get("tvdb_id") is None
    assert saved.get("poster_url") is None
    assert saved["background_url"] is None
    validate_entry(saved)


def test_process_themerr_item_adds_new_show_with_empty_seasons(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True)

    index = EntryIndex.load(data_dir.parent)

    themerr_record = {
        "id": 88888,
        "imdb_id": "tt8888888",
        "name": "New Anime Show",
        "first_air_date": "2021-04-01",
        "youtube_theme_url": "https://www.youtube.com/watch?v=anime_theme",
        "poster_path": "/show_poster.jpg",
        "backdrop_path": None,
        "seasons": [
            {"season_number": 0, "poster_path": "/s0.jpg"},
            {"season_number": 1, "poster_path": "/s1.jpg"},
        ],
    }

    status = importer.process_themerr_item(
        themerr_record,
        "show",
        index,
        data_dir,
    )

    assert status == "added"

    target_file = data_dir / "shows" / "tmdb-88888.json"
    assert not target_file.exists()

    saved = index.entries[target_file]
    assert saved["media_type"] == "show"
    assert saved["title"] == "New Anime Show"
    assert saved.get("year") == 2021
    assert saved["youtube_id_themerrdb"] == "anime_theme"
    assert saved["youtube_id_overturedb"] is None
    assert saved.get("poster_url") is None
    assert saved["background_url"] is None
    assert saved.get("imdb_id") == "tt8888888"
    assert saved.get("tvdb_id") is None
    assert saved.get("seasons") == []
    validate_entry(saved)


def test_process_themerr_item_skips_when_no_theme_or_invalid(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True)

    index = EntryIndex.load(data_dir.parent)

    assert (
        importer.process_themerr_item(
            {"id": 123, "youtube_theme_url": None},
            "movie",
            index,
            data_dir,
        )
    ) == "skipped_no_theme"

    assert (
        importer.process_themerr_item(
            {"id": "not_an_int", "youtube_theme_url": "4xdyx5NVUhI"},
            "movie",
            index,
            data_dir,
        )
    ) == "skipped_invalid"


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
    ) -> tuple[dict[str, int], list[str], dict[str, Any]]:
        """Plan an import; return its counts, lost themes and file changes."""
        stats, lost, original, planned = importer.plan_import(
            self.upstream, self.root, limit=limit
        )
        additions, deletions = planned_file_changes(original, planned, self.root)
        return stats, lost, {"additions": additions, "deletions": deletions}

    def run_import(self, *, limit: int | None = None) -> dict[str, int]:
        """Plan an import and, when it has no errors, apply it as a commit would."""
        stats, _, changes = self.plan(limit=limit)
        if not stats["skipped_error"]:
            apply_changes(self.root, changes)
        return stats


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
    stats, lost_themes, changes = checkout.plan()
    apply_changes(checkout.root, changes)
    assert stats["updated"] == 1
    assert lost_themes == ["A Movie"]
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
    planned, _, _ = checkout.plan()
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


def test_cli_prints_and_writes_the_import_counts(
    checkout: Checkout,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    output = checkout.root / "import.json"
    arguments = ["import_themerrdb.py", "--themerr-dir", str(checkout.upstream)]
    result = ({"added": 2, "updated": 1}, ["Alien"])
    with patch.object(importer, "import_themerrdb", return_value=result) as imported:
        monkeypatch.setattr("sys.argv", arguments)
        assert importer.main() == 0
        assert "added: 2" in capsys.readouterr().out
        assert not output.exists()
        monkeypatch.setattr("sys.argv", [*arguments, "--output", str(output)])
        assert importer.main() == 0
    assert imported.call_args.kwargs["themerr_dir"] == checkout.upstream
    assert json.loads(output.read_text()) == {
        "added": 2,
        "updated": 1,
        "lost_themes": ["Alien"],
    }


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
    _, _, changes = checkout.plan()
    created = json.loads(changes["additions"]["data/movies/tmdb-1.json"])
    assert created["title"] == "x" * 200


def test_an_entry_written_since_indexing_is_not_overwritten(
    checkout: Checkout,
) -> None:
    index = EntryIndex.load(checkout.root)
    checkout.write_existing()
    with pytest.raises(ValueError, match="Refusing to overwrite unmatched entry"):
        importer.process_themerr_item(UPSTREAM_RECORD, "movie", index, checkout.data)


def test_a_removed_theme_clears_without_an_upstream_imdb_id(
    checkout: Checkout,
) -> None:
    path = checkout.write_existing(youtube_id_themerrdb="4xdyx5NVUhI")
    checkout.write_upstream(youtube_theme_url=None)
    assert checkout.run_import()["updated"] == 1
    saved = json.loads(path.read_text())
    assert (saved["youtube_id_themerrdb"], saved.get("imdb_id")) == (None, None)


def test_collections_are_imported_by_tmdb_collection_id(checkout: Checkout) -> None:
    (checkout.upstream_collections / "10.json").write_text(
        json.dumps(
            {
                "id": 10,
                "name": "Star Wars Collection",
                "poster_path": "/poster.jpg",
                "parts": [{"id": 11, "release_date": "1977-05-25"}],
                "youtube_theme_url": "https://youtu.be/4xdyx5NVUhI",
            }
        )
    )
    checkout.write_upstream(id=10)

    assert checkout.run_import()["added"] == 2

    collection = json.loads(
        (checkout.data / "collections" / "tmdb-10.json").read_text()
    )
    assert collection == {
        "media_type": "collection",
        "title": "Star Wars Collection",
        "tmdb_id": 10,
        "poster_url_individual": None,
        "poster_url_matte": None,
        "poster_url_overlay": None,
        "background_url": None,
        "youtube_id_overturedb": None,
        "youtube_id_themerrdb": "4xdyx5NVUhI",
    }
    assert (checkout.movies / "tmdb-10.json").exists()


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
