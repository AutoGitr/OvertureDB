"""Reading a contribution's issue form, and planning what it changes."""

lazy import json
lazy from pathlib import Path
lazy from typing import Any

lazy import pytest
lazy import yaml

lazy from schema.contract import ART_FIELDS, entry_fields
lazy from scripts.catalog import ROOT
lazy from scripts.contribution import (
    Contribution,
    NoChangesError,
    clean_art_url,
    clean_youtube_id,
    extract_field,
    parse_issue_form,
    process_contribution,
)
lazy from scripts.preset_contribution import HEADINGS
lazy from tests.builders import (
    FORM_HEADINGS,
    collection,
    form,
    movie,
    show,
    tmdb,
    write_entry,
)

THEME, OTHER_THEME, THEMERRDB = "abc123abc12", "newTheme222", "themerr1111"


@pytest.fixture
def root(tmp_path: Path) -> Path:
    (tmp_path / "data").mkdir()
    return tmp_path


def contribute(root: Path, kind: str = "movie", **fields: object) -> Contribution:
    """Plan what a *kind* form filled with *fields* does to the catalog."""
    return process_contribution(parse_issue_form(form(**fields), [kind]), root)


def test_a_field_is_the_text_under_its_heading() -> None:
    body = (
        "### Title\n\n\n  Inception\n\n### Year\n\n2010\n### TVDB ID\n\n_No response_"
    )
    assert extract_field(body, "Title") == "Inception"
    assert extract_field(body, "Year") == "2010"
    assert extract_field(body, "TVDB ID") is None
    assert extract_field(body, "Nonexistent") is None


def issue_form(name: str) -> set[str]:
    """The headings of the issue form called *name*."""
    path = ROOT / f".github/ISSUE_TEMPLATE/{name}.yml"
    template = yaml.safe_load(path.read_text(encoding="utf-8"))
    return {field["attributes"]["label"] for field in template["body"] if "id" in field}


@pytest.mark.parametrize("kind", ["movie", "show", "collection"])
def test_every_field_an_issue_form_has_is_read(kind: str) -> None:
    headings = issue_form(kind)
    values: dict[str, object] = {
        "title": "Interstellar",
        "year": 2014,
        "tmdb_id": 157336,
        "tvdb_id": 131,
        "imdb_id": "tt0816692",
        **{name: tmdb(name) for name in ART_FIELDS},
        "seasons": f"1={tmdb('s1')}",
        "theme": THEME,
        "reason": "Wrong film.",
        "remove": True,
    }
    fields = {
        name: value for name, value in values.items() if FORM_HEADINGS[name] in headings
    }
    assert {FORM_HEADINGS[name] for name in (*fields, "no_theme")} == headings

    parsed = parse_issue_form(form(**fields), [kind])

    entry = {
        name: value for name, value in fields.items() if name in entry_fields(kind)
    }
    if "seasons" in entry:
        entry["seasons"] = show("s1")["seasons"]
    assert parsed.entry == {
        "media_type": kind,
        **entry,
        "youtube_id_overturedb": THEME,
        "youtube_id_themerrdb": None,
    }
    assert (parsed.reason, parsed.remove) == ("Wrong film.", True)


def test_the_preset_form_has_the_headings_its_parser_reads() -> None:
    assert issue_form("preset") == {*HEADINGS.values(), "Additional Notes"}


@pytest.mark.parametrize(
    ("kind", "fields", "message"),
    [
        ("bulk", {}, "exactly one movie, show or collection label"),
        ("movie", {"title": None}, "Missing Title field"),
        ("movie", {"year": "'99"}, "four-digit release year"),
        ("movie", {"tmdb_id": "abc"}, "TMDB ID must contain digits only"),
        ("movie", {"tmdb_id": 0}, r"TMDB ID must be a positive integer below 2\^63"),
        (
            "movie",
            {"tmdb_id": "https://evil.test/themoviedb.org/movie/123"},
            "TMDB ID must contain digits only",
        ),
        (
            "show",
            {"tvdb_id": "https://notthetvdb.com/series/123"},
            "TVDB ID must contain digits only",
        ),
        ("movie", {"imdb_id": "unrelated-tt123-suffix"}, "IMDb ID must use the format"),
        ("movie", {"tmdb_id": None}, "need a TMDB, TVDB, or IMDb ID"),
        ("movie", {"theme": "http://yt.com"}, "Invalid YouTube theme ID or URL"),
        ("movie", {"theme": THEME, "no_theme": True}, "not both"),
        (
            "movie",
            {"poster_url": "https://example.com/poster.jpg"},
            "(?i)artwork (links? )?must",
        ),
        ("movie", {"poster_url_overlay": tmdb("o")}, "Only collections"),
        ("movie", {"seasons": f"1={tmdb('a')}"}, "cannot be added to a movie"),
        ("collection", {"tmdb_id": None}, "TMDB collection ID only"),
        ("collection", {"imdb_id": "tt1"}, "TMDB collection ID only"),
        ("collection", {"year": 1977}, "no release year"),
        ("collection", {"poster_url": tmdb("p")}, "Individual, Matte or Overlay"),
        ("collection", {"seasons": f"1={tmdb('a')}"}, "cannot be added to a coll"),
        ("show", {"seasons": f"1={tmdb('a')}\nS1={tmdb('b')}"}, "Duplicate season"),
        ("show", {"seasons": f"Season 1 {tmdb('a')}"}, "must use format season_num"),
        ("show", {"seasons": f"one={tmdb('a')}"}, "Invalid season number 'one'"),
        ("show", {"seasons": "1="}, "Missing or invalid artwork URL"),
    ],
)
def test_a_form_that_cannot_be_read_says_why(
    kind: str, fields: dict[str, object], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        parse_issue_form(form(**fields), [kind])


def test_a_title_can_be_named_by_its_page() -> None:
    entry = parse_issue_form(
        form(
            tmdb_id="https://www.themoviedb.org/movie/157336-interstellar",
            tvdb_id="https://thetvdb.com/dereferrer/series/74205",
            imdb_id="https://www.imdb.com/title/TT0109424/?ref_=fn_al_tt_1",
        ),
        ["movie"],
    ).entry
    assert (entry["tmdb_id"], entry.get("tvdb_id"), entry.get("imdb_id")) == (
        157336,
        74205,
        "tt0109424",
    )


def test_season_posters_are_read_from_any_list_style() -> None:
    lines = f"""- Season 1 = {tmdb("s1")}
-
* s2 = {tmdb("s2")}
1. Season Specials = {tmdb("s0")}"""
    entry = parse_issue_form(form(seasons=lines), ["show"]).entry
    assert entry.get("seasons") == [
        {"season_num": number, "poster_url": tmdb(f"s{number}")} for number in (1, 2, 0)
    ]


@pytest.mark.parametrize(
    "wrapped",
    [
        "{}",
        '"{}"',
        "'{}'",
        "<{}>",
        "[Its name]({})",
        "[Its name](  {}  )",
    ],
)
def test_a_pasted_link_is_unwrapped(wrapped: str) -> None:
    assert clean_art_url(wrapped.format(tmdb("test"))) == tmdb("test")
    video = f"https://youtu.be/{THEME}?si=xyz&t=15s"
    assert clean_youtube_id(wrapped.format(video)) == THEME


@pytest.mark.parametrize("empty", [None, "", "   ", '""', "_No response_"])
def test_an_empty_field_gives_no_link(empty: str | None) -> None:
    assert clean_art_url(empty) is None
    assert clean_youtube_id(empty) is None


def test_a_new_title_is_added_in_the_file_its_identifier_names(root: Path) -> None:
    plan = contribute(root, year=2026, poster_url=tmdb("movie"))
    assert plan.previous is None
    assert plan.entry == movie()
    assert plan.reason is None
    assert plan.deletions == []
    [(name, content)] = plan.additions.items()
    assert name == "data/movies/tmdb-1.json"
    assert json.loads(content) == movie()
    assert plan.diff.startswith(f"--- /dev/null\n+++ b/{name}\n")

    matched = contribute(
        root,
        "collection",
        title="Star Wars Collection",
        tmdb_id="https://www.themoviedb.org/collection/10-star-wars-collection",
        theme=THEME,
        reason="Not needed to add one",
    )
    assert list(matched.additions) == ["data/collections/tmdb-10.json"]
    assert matched.entry == collection(
        title="Star Wars Collection",
        youtube_id_overturedb=THEME,
        youtube_id_themerrdb=None,
    )
    assert matched.reason is None


def test_a_new_title_needs_artwork_or_a_theme(root: Path) -> None:
    with pytest.raises(ValueError, match="at least one artwork URL"):
        contribute(root)
    plan = contribute(root, no_theme=True)
    assert plan.entry
    assert plan.entry.get("no_theme")


@pytest.mark.parametrize(
    ("held", "fields"),
    [
        (movie(), {"poster_url": tmdb("new")}),
        (movie(), {"title": "Localized Title"}),
        (movie(), {"year": 2025}),
        (movie(youtube_id_overturedb=THEME), {"theme": OTHER_THEME}),
        (movie(youtube_id_overturedb=THEME), {"no_theme": True}),
        (show("s1"), {"title": "A Show", "seasons": f"1={tmdb('new')}"}),
        (collection(poster_url_matte=tmdb("m")), {"poster_url_matte": tmdb("new")}),
        (movie(), {"remove": True}),
    ],
)
def test_replacing_or_removing_a_held_value_needs_a_reason(
    root: Path, held: dict[str, Any], fields: dict[str, object]
) -> None:
    write_entry(root, held)
    fields = {"title": held["title"], "tmdb_id": held["tmdb_id"], **fields}
    for reason in (None, "   ", '""', "none", "N/A"):
        with pytest.raises(ValueError, match="needs a reason"):
            contribute(root, held["media_type"], **fields, reason=reason)
    plan = contribute(root, held["media_type"], **fields, reason="It is better.")
    assert plan.previous == held
    assert plan.reason == "It is better."


@pytest.mark.parametrize(
    ("held", "fields", "changed"),
    [
        (
            movie(poster_url=None, youtube_id_themerrdb=THEMERRDB),
            {"poster_url": tmdb("p"), "tvdb_id": 4982, "imdb_id": "tt0109424"},
            {"poster_url": tmdb("p"), "tvdb_id": 4982, "imdb_id": "tt0109424"},
        ),
        # The theme ThemerrDB already gives stays its own.
        (
            movie(youtube_id_themerrdb=THEMERRDB),
            {"background_url": tmdb("b"), "theme": THEMERRDB},
            {"background_url": tmdb("b")},
        ),
        (
            movie(youtube_id_themerrdb=THEMERRDB),
            {"theme": THEME},
            {"youtube_id_overturedb": THEME},
        ),
        (movie(), {"no_theme": True}, {"no_theme": True}),
        (
            show("s1"),
            {"title": "A Show", "seasons": f"2={tmdb('s2')}"},
            {"seasons": show("s1", "s2")["seasons"]},
        ),
    ],
)
def test_filling_what_an_entry_lacks_needs_no_reason(
    root: Path,
    held: dict[str, Any],
    fields: dict[str, object],
    changed: dict[str, object],
) -> None:
    path = write_entry(root, held)
    plan = contribute(root, held["media_type"], **fields, reason="Not needed")
    assert plan == contribute(root, held["media_type"], **fields)
    assert plan.reason is None
    assert plan.entry == {**held, **changed}
    assert list(plan.additions) == [path.relative_to(root).as_posix()]
    assert plan.deletions == []


def test_a_theme_ends_that_a_title_has_none(root: Path) -> None:
    write_entry(root, movie(no_theme=True))
    plan = contribute(root, theme=THEME)
    assert plan.entry == movie(youtube_id_overturedb=THEME)


def test_correcting_an_identifier_renames_the_file(root: Path) -> None:
    write_entry(root, movie(imdb_id="tt1"))
    plan = contribute(root, tmdb_id=2, imdb_id="tt1", reason="Another film.")
    assert plan.entry == movie(tmdb_id=2, imdb_id="tt1")
    assert list(plan.additions) == ["data/movies/tmdb-2.json"]
    assert plan.deletions == ["data/movies/tmdb-1.json"]
    assert plan.diff.startswith(
        "--- a/data/movies/tmdb-1.json\n+++ b/data/movies/tmdb-2.json\n"
    )


def test_removing_an_entry_deletes_its_file(root: Path) -> None:
    write_entry(root, movie())
    with pytest.raises(ValueError, match="identifiers of an existing entry"):
        contribute(root, tmdb_id=2, remove=True, reason="Not a film.")
    plan = contribute(root, remove=True, reason="Not a film.")
    assert plan.entry is None
    assert (plan.additions, plan.deletions) == ({}, ["data/movies/tmdb-1.json"])
    assert "+++ /dev/null" in plan.diff


def test_a_form_that_changes_nothing_says_so(root: Path) -> None:
    write_entry(root, movie(youtube_id_themerrdb=THEMERRDB))
    with pytest.raises(NoChangesError, match="All submitted values match"):
        contribute(root, year=2026, poster_url=tmdb("movie"), remove=False)
    with pytest.raises(NoChangesError, match="already active via ThemerrDB"):
        contribute(root, theme=THEMERRDB)
