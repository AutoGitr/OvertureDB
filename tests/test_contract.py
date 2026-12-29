"""The shared artwork link contract."""

lazy from typing import Any

lazy import pytest

lazy from schema.contract import (
    ART_HOSTS,
    ENTRY_FOLDERS,
    ENTRY_SCHEMA,
    OPTIONAL_ENTRY_FIELDS,
    Entry,
    Identifiers,
    art_source,
    canonical_art_url,
    catalog_art_url,
    check_catalog_art_url,
    entry_fields,
    entry_file_stem,
    entry_repo_path,
    parse_entry_file_stem,
    preview_art_url,
    replaced_fields,
    validate_entry,
    validate_header,
)
lazy from tests.builders import collection, movie

TMDB = "https://image.tmdb.org/t/p/original/zgZRJZvZn5cpsWAB0zMUdad3iZd.jpg"
OLD, NEW = (f"https://image.tmdb.org/t/p/original/{name}.jpg" for name in "ab")
TPDB = "https://theposterdb.com/api/assets/207889"
FANART = "https://assets.fanart.tv/fanart/movies/603/movieposter/matrix-52b3.jpg"
TVDB = "https://artworks.thetvdb.com/banners/v4/movie/6521/posters/63d3eab3.jpg"
PLEX = "https://metadata-static.plex.tv/0/gracenote/0962f1d53ca0.jpg"
MEDIUX = (
    "https://img.mediux.io/assets/original/b9c4eac5-781e-412d-913c-fc1db5e2d92c.jpg"
)
AMAZON = "https://m.media-amazon.com/images/M/MV5BNzQzOTk3OTAtNDQ0Zi00@.jpg"


def test_every_link_form_becomes_the_full_size_image(subtests: pytest.Subtests) -> None:
    cases = {
        TMDB: (
            TMDB,
            "http://image.tmdb.org/t/p/original/zgZRJZvZn5cpsWAB0zMUdad3iZd.jpg",
            "https://image.tmdb.org/t/p/w342/zgZRJZvZn5cpsWAB0zMUdad3iZd.jpg",
            (
                "https://image.tmdb.org/t/p/w600_and_h900_bestv2/"
                "zgZRJZvZn5cpsWAB0zMUdad3iZd.jpg?language=en"
            ),
            (
                "https://media.themoviedb.org/t/p/w300_and_h450_face/"
                "zgZRJZvZn5cpsWAB0zMUdad3iZd.jpg"
            ),
            (
                "https://www.themoviedb.org/t/p/original/"
                "zgZRJZvZn5cpsWAB0zMUdad3iZd.jpg#zoom"
            ),
        ),
        TPDB: (
            TPDB,
            "http://theposterdb.com/poster/207889",
            "https://www.theposterdb.com/poster/207889/?section=posters",
            "https://theposterdb.com/api/assets/207889/view/",
            "  https://THEPOSTERDB.com/api/assets/207889  ",
        ),
        FANART: (
            FANART,
            "https://assets.fanart.tv/preview/movies/603/movieposter/matrix-52b3.jpg",
            "https://fanart.tv/fanart/movies/603/movieposter/matrix-52b3.jpg",
        ),
        "https://assets.fanart.tv/fanart/20000-days-on-earth-53fb21cfa4b4c.jpg": (
            "https://assets.fanart.tv/preview/20000-days-on-earth-53fb21cfa4b4c.jpg",
        ),
        TVDB: (
            TVDB,
            "https://artworks.thetvdb.com/banners/v4/movie/6521/posters/63d3eab3_t.jpg",
            "https://thetvdb.com/banners/v4/movie/6521/posters/63d3eab3.jpg",
        ),
        "https://artworks.thetvdb.com/banners/posters/81189-1.jpg": (
            "https://artworks.thetvdb.com/banners/_cache/posters/81189-1.jpg",
            "https://www.thetvdb.com/banners/posters/81189-1_t.jpg",
        ),
        PLEX: (PLEX, "http://metadata-static.plex.tv/0/gracenote/0962f1d53ca0.jpg"),
        MEDIUX: (MEDIUX, MEDIUX.replace("https", "http") + "?v=1"),
        AMAZON: (
            AMAZON,
            (
                "https://m.media-amazon.com/images/M/MV5BNzQzOTk3OTAtNDQ0Zi00@"
                "._V1_QL75_UX380_CR0,0,380,562_.jpg"
            ),
            (
                "https://images-na.ssl-images-amazon.com/images/M/"
                "MV5BNzQzOTk3OTAtNDQ0Zi00@._V1_SX300.jpg"
            ),
            "https://ia.media-imdb.com/images/M/MV5BNzQzOTk3OTAtNDQ0Zi00@.jpg",
        ),
    }
    for canonical, links in cases.items():
        for link in links:
            with subtests.test(link=link):
                assert canonical_art_url(link) == canonical


def test_known_sources_must_name_an_image(subtests: pytest.Subtests) -> None:
    for url in (
        "https://image.tmdb.org/t/p/original/logo.svg",
        "https://image.tmdb.org/zgZRJZvZn5cpsWAB0zMUdad3iZd.jpg",
        "https://www.themoviedb.org/movie/603-the-matrix/images/posters",
        "https://theposterdb.com/set/12345",
        "https://theposterdb.com/api/assets/abc",
        "https://fanart.tv/movie/603/the-matrix/",
        "https://artworks.thetvdb.com/banners/",
        "https://metadata-static.plex.tv/",
        "https://mediux.io/sets/53527",
        MEDIUX.replace("original", "w300").replace(".jpg", ".avif"),
        MEDIUX.replace("original", "jpg"),
        MEDIUX.replace(".jpg", ".avif"),
        "https://img.mediux.io/assets/original/poster.jpg",
        "https://m.media-amazon.com/images/I/81abc.jpg",
        "https://image.tmdb.org:8443/t/p/original/a.jpg",
    ):
        with (
            subtests.test(url=url),
            pytest.raises(ValueError, match=r"artwork links must"),
        ):
            canonical_art_url(url)


def test_other_hosts_only_get_the_general_checks(subtests: pytest.Subtests) -> None:
    url = "http://images.example.com/poster.webp?size=large#top"
    assert canonical_art_url(f" {url} ") == url
    assert art_source(url) is None
    for bad in (
        "ftp://example.com/poster.jpg",
        "/relative/poster.jpg",
        "https://user:secret@example.com/poster.jpg",
        "https://example.com/my poster.jpg",
        "https://example.com\\@image.tmdb.org/t/p/original/a.jpg",
        "https://[::1/poster.jpg",
    ):
        with subtests.test(url=bad), pytest.raises(ValueError, match=r"Artwork link"):
            canonical_art_url(bad)


def test_art_source_names_every_host_alias(subtests: pytest.Subtests) -> None:
    for url, name in (
        ("https://media.themoviedb.org/t/p/w92/a.jpg", "tmdb"),
        ("https://www.theposterdb.com/poster/1", "tpdb"),
        ("https://fanart.tv/fanart/a.jpg", "fanart"),
        ("https://thetvdb.com/banners/a.jpg", "tvdb"),
        (PLEX, "plex"),
        (MEDIUX, "mediux"),
        ("https://ia.media-imdb.com/images/M/a.jpg", "amazon"),
    ):
        with subtests.test(url=url):
            assert art_source(url) == name


def test_catalog_accepts_only_canonical_links_of_catalog_sources(
    subtests: pytest.Subtests,
) -> None:
    assert {art_source(url) for url in (TMDB, TPDB, FANART, TVDB, PLEX, MEDIUX)} == {
        "tmdb",
        "tpdb",
        "fanart",
        "tvdb",
        "plex",
        "mediux",
    }
    for url in (TMDB, TPDB, FANART, TVDB, PLEX, MEDIUX):
        with subtests.test(url=url):
            check_catalog_art_url(url)
            assert url.split("/")[2] in ART_HOSTS
    assert (
        catalog_art_url("https://image.tmdb.org/t/p/w342/a.jpg")
        == "https://image.tmdb.org/t/p/original/a.jpg"
    )
    for url in (
        AMAZON,
        "https://example.com/poster.jpg",
        "https://image.tmdb.org/t/p/w342/zgZRJZvZn5cpsWAB0zMUdad3iZd.jpg",
        "https://www.theposterdb.com/api/assets/207889",
        f"{TPDB}/view",
        f"{TMDB}?language=en",
    ):
        with subtests.test(url=url), pytest.raises(ValueError, match=r"Artwork"):
            check_catalog_art_url(url)


def test_entries_name_the_offending_artwork_field() -> None:
    season: dict[str, object] = {"season_num": 1, "poster_url": TPDB}
    entry: dict[str, object] = {
        "media_type": "show",
        "title": "Show",
        "year": 2020,
        "tmdb_id": 1,
        "tvdb_id": None,
        "imdb_id": None,
        "poster_url": TMDB,
        "background_url": None,
        "youtube_id_overturedb": None,
        "youtube_id_themerrdb": None,
        "seasons": [season],
    }
    assert validate_entry(entry) == entry
    season["poster_url"] = f"{TPDB}/view"
    with pytest.raises(ValueError, match=r"seasons\.0\.poster_url"):
        validate_entry(entry)


def test_entries_are_named_by_their_preferred_identifier(
    subtests: pytest.Subtests,
) -> None:
    cases: tuple[tuple[Identifiers, str], ...] = (
        ({"imdb_id": "tt3", "tvdb_id": 2, "tmdb_id": 1}, "tmdb-1"),
        ({"imdb_id": "tt3", "tvdb_id": 2}, "tvdb-2"),
        ({"imdb_id": "tt3"}, "imdb-tt3"),
    )
    for identifiers, stem in cases:
        with subtests.test(stem=stem):
            assert entry_file_stem(identifiers) == stem
    with pytest.raises(
        ValueError,
        match=r"An entry needs a TMDB, TVDB or IMDb ID to be named after",
    ):
        entry_file_stem({})


def test_the_entry_type_names_the_fields_the_schema_accepts() -> None:
    assert list(Entry.__annotations__) == list(ENTRY_SCHEMA["properties"])
    assert Entry.__required_keys__ == set(ENTRY_SCHEMA["required"])


def test_every_media_type_has_a_folder_and_its_own_fields() -> None:
    assert set(ENTRY_FOLDERS) == set(ENTRY_SCHEMA["properties"]["media_type"]["enum"])
    movie_fields = tuple(movie())
    assert entry_fields("movie") == movie_fields
    assert entry_fields("show") == (*movie_fields[:-2], "seasons", *movie_fields[-2:])
    assert entry_fields("collection") == tuple(collection())


def test_collections_are_identified_by_a_tmdb_collection_id_only(
    subtests: pytest.Subtests,
) -> None:
    assert validate_entry(collection()) == collection()
    assert (
        entry_repo_path(validate_entry(collection())) == "data/collections/tmdb-10.json"
    )
    invalid_changes: tuple[dict[str, object], ...] = (
        {"tmdb_id": None},
        {"year": 1977},
        {"tvdb_id": None},
        {"imdb_id": "tt1"},
        {"seasons": []},
    )
    for invalid in invalid_changes:
        with (
            subtests.test(invalid=invalid),
            pytest.raises(ValueError, match=r"Catalog contract violation at"),
        ):
            validate_entry(collection(**invalid))
    with pytest.raises(ValueError, match="'year' is a required property"):
        validate_entry({k: v for k, v in movie().items() if k != "year"})


def test_entry_file_stems_parse_back_to_their_identity(
    subtests: pytest.Subtests,
) -> None:
    entries: tuple[Identifiers, ...] = (
        {"tmdb_id": 603},
        {"tvdb_id": 81189},
        {"imdb_id": "tt0133093"},
    )
    for entry in entries:
        with subtests.test(entry=entry):
            [identity] = entry.items()
            assert parse_entry_file_stem(entry_file_stem(entry)) == identity
    for stem in ("tmdb-0", "tmdb-01", "tmdb-x", "imdb-123", "plex-1", "tmdb-", ""):
        with (
            subtests.test(stem=stem),
            pytest.raises(ValueError, match=r"Not an entry name:"),
        ):
            parse_entry_file_stem(stem)


def test_no_theme_flags_an_entry_without_an_overturedb_theme() -> None:
    assert validate_entry(movie(no_theme=True)).get("no_theme") is True
    for invalid in (
        movie(no_theme=True, youtube_id_overturedb="aaaaaaaaaaa"),
        movie(no_theme=False),
    ):
        with pytest.raises(ValueError, match="contract"):
            validate_entry(invalid)
    assert all(fields == ("no_theme",) for fields in OPTIONAL_ENTRY_FIELDS.values())


@pytest.mark.parametrize(
    ("held", "given", "replaced"),
    [
        ({"title": "Old"}, {"title": "New"}, ["title"]),
        ({"year": 1999}, {"year": 2000}, ["year"]),
        ({"imdb_id": "tt0000001"}, {"imdb_id": "tt0000002"}, ["imdb_id"]),
        ({"poster_url": OLD}, {"poster_url": NEW}, ["poster_url"]),
        ({"poster_url": OLD}, {"poster_url": OLD}, []),
        ({"poster_url": OLD}, {"poster_url": None}, []),
        ({"poster_url": None}, {"poster_url": NEW}, []),
        (
            {"seasons": [{"season_num": 1, "poster_url": OLD}]},
            {
                "seasons": [
                    {"season_num": 1, "poster_url": NEW},
                    {"season_num": 2, "poster_url": NEW},
                ]
            },
            ["seasons.1"],
        ),
        (
            {"youtube_id_overturedb": "a" * 11},
            {"youtube_id_overturedb": "b" * 11},
            ["youtube_id_overturedb"],
        ),
        (
            {"youtube_id_overturedb": "a" * 11, "youtube_id_themerrdb": "c" * 11},
            {"youtube_id_overturedb": "c" * 11},
            [],
        ),
        (
            {"youtube_id_overturedb": "a" * 11},
            {"no_theme": True},
            ["youtube_id_overturedb"],
        ),
        ({"youtube_id_themerrdb": "c" * 11}, {"no_theme": True}, []),
    ],
)
def test_a_value_is_replaced_only_by_another_one(
    held: dict[str, Any], given: dict[str, Any], replaced: list[str]
) -> None:
    def show(**fields: Any) -> Entry:
        same: dict[str, Any] = {
            "media_type": "show",
            "year": None,
            "poster_url": None,
            "seasons": [],
        }
        return validate_entry(movie(**{**same, **fields}))

    assert replaced_fields(show(**held), show(**given)) == replaced


def test_a_consistent_poster_is_a_collections_on_tmdb_or_theposterdb() -> None:
    for field in ("poster_url_matte", "poster_url_overlay"):
        for url in (
            "https://image.tmdb.org/t/p/original/a.jpg",
            "https://theposterdb.com/api/assets/7",
        ):
            validate_entry(collection(**{field: url}))
        with pytest.raises(ValueError, match="TMDB or TPDb"):
            validate_entry(
                collection(**{field: "https://assets.fanart.tv/fanart/a.jpg"})
            )
        with pytest.raises(ValueError, match="contract"):
            validate_entry(
                movie(**{field: "https://image.tmdb.org/t/p/original/a.jpg"})
            )
    validate_entry(
        collection(poster_url_individual="https://assets.fanart.tv/fanart/a.jpg")
    )
    with pytest.raises(ValueError, match="contract"):
        validate_entry(
            collection(poster_url="https://image.tmdb.org/t/p/original/a.jpg")
        )


def test_previews_are_the_smaller_rendition_a_source_serves(
    subtests: pytest.Subtests,
) -> None:
    for url, preview in (
        (TMDB, TMDB.replace("original", "w342")),
        (TMDB.replace("original", "w92"), TMDB.replace("original", "w342")),
        (FANART, FANART.replace("/fanart/", "/preview/")),
        (TVDB, TVDB.replace(".jpg", "_t.jpg")),
        (MEDIUX, MEDIUX.replace("original", "w342").replace(".jpg", ".avif")),
        (TPDB, None),
        ("https://example.com/poster.jpg", None),
        ("https://[::1/poster.jpg", None),
    ):
        with subtests.test(url=url):
            assert preview_art_url(url, size="w342") == preview
    with pytest.raises(ValueError, match="must point at an image"):
        preview_art_url("https://image.tmdb.org/t/p/w342/logo.svg", size="w342")


def test_a_malformed_link_has_no_art_source() -> None:
    assert art_source("https://[::1/poster.jpg") is None


def test_a_catalog_header_is_an_object() -> None:
    with pytest.raises(ValueError, match="Payload is not a"):
        validate_header([])
