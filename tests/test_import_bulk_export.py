"""Merging an export of someone's selections into the catalog."""

lazy import json
lazy from pathlib import Path
lazy from typing import Any
lazy from unittest.mock import MagicMock, patch
lazy from zipfile import ZipFile

lazy import pytest

lazy from schema.contract import validate_entry
lazy from scripts.catalog import merge_entry
lazy from scripts.import_bulk_export import (
    NO_THEME,
    Change,
    Outcome,
    ReviewItem,
    change_lines,
    entry_changes,
    format_review_markdown,
    import_bulk_export,
    load_incoming_entries,
)
lazy from tests.builders import (
    collection,
    entry_count,
    movie,
    movie_entry,
    show,
    tmdb,
    write_archive,
    write_entry,
)

THEME, OTHER_THEME, THEMERRDB = "abc123abc12", "newTheme222", "themerr1111"


@pytest.fixture
def root(tmp_path: Path) -> Path:
    (tmp_path / "data").mkdir()
    return tmp_path


def import_entries(
    root: Path, *entries: dict[str, Any], overwrite: bool = False
) -> dict[str, Any]:
    """Plan importing an export of *entries* into the catalog under *root*."""
    archive = write_archive(root / "export.zip", *entries)
    return import_bulk_export(
        overture_dir=root, archive_path=archive, overwrite=overwrite
    )


def added(result: dict[str, Any], name: str) -> dict[str, Any]:
    """The entry an import writes to the file *name* of ``data``."""
    entry: dict[str, Any] = json.loads(result["additions"][f"data/{name}.json"])
    return entry


@pytest.mark.parametrize(
    ("held", "incoming", "filled", "overwritten"),
    [
        (
            movie(background_url=tmdb("bg"), youtube_id_overturedb=THEME),
            {"poster_url": tmdb("new"), "youtube_id_overturedb": OTHER_THEME},
            {},
            {"poster_url": tmdb("new"), "youtube_id_overturedb": OTHER_THEME},
        ),
        (
            movie(poster_url=None, year=None, youtube_id_themerrdb=THEMERRDB),
            {
                "poster_url": tmdb("new"),
                "background_url": tmdb("bg"),
                "imdb_id": "tt1",
                "youtube_id_overturedb": THEME,
            },
            {
                "poster_url": tmdb("new"),
                "background_url": tmdb("bg"),
                "imdb_id": "tt1",
                "year": 2026,
                "youtube_id_overturedb": THEME,
            },
            None,
        ),
        (
            show("s1"),
            {"seasons": show("new", "s2")["seasons"]},
            {"seasons": show("s1", "s2")["seasons"]},
            {"seasons": show("new", "s2")["seasons"]},
        ),
        # The theme ThemerrDB already gives stays its own.
        (
            movie(youtube_id_themerrdb=THEMERRDB),
            {"youtube_id_overturedb": THEMERRDB},
            {},
            None,
        ),
        (
            movie(youtube_id_overturedb=THEME),
            {"no_theme": True},
            {},
            {"youtube_id_overturedb": None, "no_theme": True},
        ),
        (movie(), {"no_theme": True}, {"no_theme": True}, None),
    ],
)
def test_an_export_fills_what_an_entry_lacks_and_an_admins_replaces_the_rest(
    held: dict[str, Any],
    incoming: dict[str, object],
    filled: dict[str, object],
    overwritten: dict[str, object] | None,
) -> None:
    empty = {
        "year": 2026,
        "poster_url": None,
        "background_url": None,
        "youtube_id_overturedb": None,
        "youtube_id_themerrdb": None,
    }
    existing = validate_entry(held)
    given = validate_entry({**held, **empty, **incoming})
    assert merge_entry(existing, given) == {**held, **filled}
    assert merge_entry(existing, given, overwrite=True) == {
        **held,
        **(filled if overwritten is None else overwritten),
    }


def test_a_theme_ends_that_a_title_has_none() -> None:
    given = movie_entry(youtube_id_overturedb=THEME)
    assert merge_entry(movie_entry(no_theme=True), given) == given


def test_an_identifier_that_names_another_title_is_refused() -> None:
    with pytest.raises(
        ValueError, match="Conflicting `tmdb_id`: existing=`1`, incoming=`2`"
    ):
        merge_entry(
            movie_entry(imdb_id="tt1"),
            movie_entry(tmdb_id=2, imdb_id="tt1"),
            overwrite=True,
        )


def test_an_import_counts_what_it_fills(root: Path) -> None:
    write_entry(root, show(tvdb_id=200))
    result = import_entries(
        root,
        show(
            "s1",
            tvdb_id=200,
            poster_url=tmdb("ignored"),
            background_url=tmdb("bg"),
            youtube_id_overturedb=THEME,
        ),
    )
    assert result["errors"] == []
    assert result["entries"]["updated"] == {"show": 1}
    assert result["changes"] == {
        "backgrounds": {"filled": 1},
        "season posters": {"filled": 1},
        "themes": {"filled": 1},
    }
    assert list(result["additions"]) == ["data/shows/tmdb-1.json"]


def test_a_new_entry_counts_what_it_adds(root: Path) -> None:
    matched = collection(
        poster_url_matte="https://theposterdb.com/api/assets/668235",
        poster_url_overlay="https://theposterdb.com/api/assets/229582",
    )
    result = import_entries(
        root, movie(background_url=tmdb("bg"), youtube_id_overturedb=THEME), matched
    )
    assert result["entries"]["new"] == {"movie": 1, "collection": 1}
    assert result["changes"] == {
        "posters": {"added": 3},
        "backgrounds": {"added": 1},
        "themes": {"added": 1},
    }
    # Only the importer supplies ThemerrDB's themes.
    assert added(result, "collections/tmdb-10") == {
        **matched,
        "youtube_id_themerrdb": None,
    }


def test_filled_identifiers_and_years_are_counted_without_a_review(root: Path) -> None:
    write_entry(root, movie(year=None))
    result = import_entries(root, movie(tvdb_id=200, imdb_id="tt100"))
    assert result["changes"] == {
        "identifiers": {"filled": 2},
        "release years": {"filled": 1},
    }
    assert result["review_markdown"] == ""
    assert added(result, "movies/tmdb-1") == movie(tvdb_id=200, imdb_id="tt100")


def test_putting_seasons_in_order_changes_no_value(root: Path) -> None:
    held = show("s1", "s2")
    held["seasons"].reverse()
    write_entry(root, held)
    result = import_entries(root, held)
    assert entry_count(result, "unchanged") == 1
    assert (result["changes"], result["review_markdown"]) == ({}, "")
    assert added(result, "shows/tmdb-1") == show("s1", "s2")


def test_an_entry_needs_artwork_or_a_theme_of_its_own(root: Path) -> None:
    result = import_entries(
        root, movie(poster_url=None, youtube_id_themerrdb=THEMERRDB)
    )
    assert "must include artwork or an OvertureDB theme" in result["errors"][0]
    assert result["additions"] == {}


def test_an_exported_themerrdb_theme_is_ignored(root: Path) -> None:
    own_and_imported = movie(
        youtube_id_overturedb=THEMERRDB, youtube_id_themerrdb=THEMERRDB
    )
    result = import_entries(root, own_and_imported)
    assert result["errors"] == []
    assert added(result, "movies/tmdb-1") == movie(youtube_id_overturedb=THEMERRDB)

    # The theme on main says which one is imported.
    write_entry(root, movie(youtube_id_themerrdb=THEMERRDB))
    result = import_entries(root, own_and_imported)
    assert result["additions"] == {}
    assert entry_count(result, "unchanged") == 1


def test_records_that_cannot_be_read_keep_out_no_others(root: Path) -> None:
    archive = root / "export.zip"
    records = {
        # An archive's file names are never used as paths.
        "../../valid.json": json.dumps(movie()).encode(),
        "broken.json": b"{broken",
        "encoding.json": b"\xff",
        "list.json": b"[]",
        "year.json": json.dumps(movie(tmdb_id=2, year=False)).encode(),
        "host.json": json.dumps(
            movie(tmdb_id=3, poster_url="https://127.0.0.1/private.jpg")
        ).encode(),
        "notes.txt": b"Not a record",
    }
    with ZipFile(archive, "w") as zip_file:
        for name, content in records.items():
            zip_file.writestr(name, content)
    result = import_bulk_export(overture_dir=root, archive_path=archive)
    assert list(result["additions"]) == ["data/movies/tmdb-1.json"]
    assert result["total_incoming"] == 6
    refused = [error.partition(":")[0] for error in result["errors"]]
    assert refused == [
        "broken.json",
        "encoding.json",
        "list.json",
        "year.json",
        "host.json",
    ]


def test_a_record_is_found_by_an_identifier_an_earlier_one_added(root: Path) -> None:
    write_entry(root, movie(poster_url=None))
    result = import_entries(
        root,
        movie(imdb_id="tt1"),
        movie(tmdb_id=None, imdb_id="tt1", background_url=tmdb("bg")),
    )
    assert result["errors"] == []
    assert entry_count(result, "updated") == 1
    assert added(result, "movies/tmdb-1") == movie(
        imdb_id="tt1", background_url=tmdb("bg")
    )


def test_a_catalog_with_two_entries_of_one_title_is_refused(root: Path) -> None:
    write_entry(root, movie())
    (root / "data/movies/imdb-tt1.json").write_text(json.dumps(movie(imdb_id="tt1")))
    with pytest.raises(ValueError, match="Duplicate catalog identity"):
        import_entries(root, movie(tmdb_id=2))


def test_an_archive_has_limits(tmp_path: Path) -> None:
    empty = write_archive(tmp_path / "empty.zip")
    two = write_archive(tmp_path / "two.zip", {}, {})
    module = "scripts.import_bulk_export"
    with pytest.raises(ValueError, match="No JSON entries found"):
        load_incoming_entries(empty)
    for limit, value, message in (
        ("MAX_ARCHIVE_ENTRIES", 1, r"maximum allowed entries \(1\)"),
        ("MAX_TOTAL_UNCOMPRESSED_BYTES", 3, r"uncompressed size \(50 MB\)"),
        ("MAX_SINGLE_ENTRY_BYTES", 1, r"0\.json exceeds maximum size \(1 MB\)"),
    ):
        with (
            patch(f"{module}.{limit}", value),
            pytest.raises(ValueError, match=message),
        ):
            load_incoming_entries(two)
    with (
        patch(f"{module}.ZipFile.read", MagicMock(side_effect=RuntimeError)),
        pytest.raises(ValueError, match="unencrypted ZIP"),
    ):
        load_incoming_entries(two)


def test_the_review_shows_each_changed_entry_once(root: Path) -> None:
    write_entry(root, movie())
    result = import_entries(
        root,
        *([movie()] * 3),
        movie(tmdb_id=2),
        movie(tmdb_id=2, background_url=tmdb("bg")),
    )
    assert result["total_incoming"] == 5
    assert entry_count(result, "unchanged") == 3
    assert (entry_count(result, "new"), entry_count(result, "updated")) == (1, 0)
    assert result["review_markdown"].count("#### A Movie") == 1
    assert "**Poster:**" in result["review_markdown"]
    assert "**Background:**" in result["review_markdown"]


@patch("scripts.import_bulk_export.format_review_markdown")
def test_errors_are_reported_before_a_review_that_does_not_fit(
    format_review: MagicMock, root: Path
) -> None:
    write_entry(root, movie(tvdb_id=1))
    result = import_entries(root, movie(tvdb_id=2), movie(tmdb_id=2))
    assert "Conflicting `tvdb_id`" in result["errors"][0]
    assert result["review_markdown"] == ""
    format_review.assert_not_called()


def test_changes_are_listed_in_entry_order() -> None:
    held = validate_entry(
        show(
            "s1",
            "s2",
            background_url=tmdb("bg"),
            youtube_id_overturedb=THEME,
            year=None,
        )
    )
    updated = validate_entry(
        show("new", "s2", "s3", poster_url=tmdb("poster"), imdb_id="tt1", no_theme=True)
    )
    assert change_lines(entry_changes(held, updated)) == [
        "- **Added:** `imdb_id=tt1, year=2026`",
        f"- **Poster:** [Current](<{tmdb('movie')}>) → [New](<{tmdb('poster')}>)",
        f"- **Background:** [Current](<{tmdb('bg')}>) → _None_",
        f"- **Season 1 poster:** [Current](<{tmdb('s1')}>) → [New](<{tmdb('new')}>)",
        f"- **Season 3 poster:** [View image](<{tmdb('s3')}>)",
        (
            f"- **Theme:** [Current](https://www.youtube.com/watch?v={THEME}) → "
            f"{NO_THEME}"
        ),
    ]
    assert entry_changes(updated, updated) == []
    assert [change.label for change in entry_changes(held, None)] == [
        "Poster",
        "Background",
        "Season 1 poster",
        "Season 2 poster",
        "Theme",
    ]
    added_theme = movie_entry(poster_url=None, youtube_id_overturedb=THEME)
    assert change_lines(entry_changes(None, added_theme)) == [
        (
            f"- **Theme:** [Watch video](https://www.youtube.com/watch?v={THEME}) "
            f"(`{THEME}`)"
        )
    ]


def test_seasons_are_listed_by_number() -> None:
    held, updated = show("s1", "s2", "s3"), show("s1", "s2", "s3")
    del held["seasons"][1]
    changes = entry_changes(None, validate_entry(updated))
    assert [change.new for change in changes[1:]] == [tmdb(f"s{n}") for n in (1, 2, 3)]
    updated["seasons"][2]["poster_url"] = tmdb("new")
    changes = entry_changes(validate_entry(held), validate_entry(updated))
    assert [change.new for change in changes] == [tmdb("s2"), tmdb("new")]


def reviewed(
    title: str, media_type: str, outcome: Outcome, year: int | None = None
) -> ReviewItem:
    poster = Change("posters", "Poster", tmdb("p"))
    return ReviewItem(title, year, media_type, outcome, [poster])


def test_review_groups_entries_by_outcome_then_type_alphabetically() -> None:
    markdown = format_review_markdown(
        [
            reviewed("Zoolander", "movie", "new", 2001),
            reviewed("Avatar", "movie", "new", 2009),
            reviewed("Andor", "show", "new", 2022),
            reviewed("Alien Collection", "collection", "updated"),
            reviewed("Breaking Bad", "show", "overwritten", 2008),
        ]
    )
    headings = [
        line
        for line in markdown.splitlines()
        if line.startswith(("<details", "<summary", "#"))
    ]
    assert headings == [
        "<details open>",
        "<summary><b>Overwritten (1)</b></summary>",
        "### Shows",
        "#### Breaking Bad (2008)",
        "<details>",
        "<summary><b>Filled gaps (1)</b></summary>",
        "### Collections",
        "#### Alien Collection",
        "<details>",
        "<summary><b>New entries (3)</b></summary>",
        "### Movies",
        "#### Avatar (2009)",
        "#### Zoolander (2001)",
        "### Shows",
        "#### Andor (2022)",
    ]


def test_review_that_does_not_fit_is_refused() -> None:
    items = [reviewed(f"Movie {number}", "movie", "new") for number in range(50)]
    with pytest.raises(ValueError, match="Split the export"):
        format_review_markdown(items, max_chars=500)
