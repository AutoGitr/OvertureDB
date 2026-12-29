"""Catalog entries, presets and exports built for a test."""

lazy import io
lazy import json
lazy from http.client import HTTPMessage
lazy from pathlib import Path
lazy from typing import Any
lazy from urllib.request import HTTPRedirectHandler, Request
lazy from zipfile import ZipFile

lazy from PIL import Image

lazy from schema.contract import (
    PRESET_VERSION,
    Entry,
    entry_repo_path,
    validate_entry,
)
lazy from scripts.catalog import ART_LABELS
lazy from scripts.import_bulk_export import Outcome


def tmdb(name: str) -> str:
    """The link of a TMDB image called *name*."""
    return f"https://image.tmdb.org/t/p/original/{name}.jpg"


def image(width: int, height: int, kind: str = "JPEG") -> bytes:
    """The bytes of an image of one colour."""
    output = io.BytesIO()
    Image.new("RGB", (width, height), "red").save(output, kind)
    return output.getvalue()


def redirected(handler: HTTPRedirectHandler, target: str) -> str:
    """Where *handler* sends a request that is redirected to *target*."""
    request = Request("https://example.com/")
    followed = handler.redirect_request(
        request, io.BytesIO(), 302, "Found", HTTPMessage(), target
    )
    assert followed
    return followed.full_url


def movie(**changes: object) -> dict[str, Any]:
    return {
        "media_type": "movie",
        "title": "A Movie",
        "year": 2026,
        "tmdb_id": 1,
        "tvdb_id": None,
        "imdb_id": None,
        "poster_url": tmdb("movie"),
        "background_url": None,
        "youtube_id_overturedb": None,
        "youtube_id_themerrdb": None,
        **changes,
    }


def movie_entry(**changes: object) -> Entry:
    """A movie as the catalog reads one."""
    return validate_entry(movie(**changes))


def show(*seasons: str, **changes: object) -> dict[str, Any]:
    """A show whose seasons, from the first, have the TMDB images named."""
    posters = [
        {"season_num": number, "poster_url": tmdb(name)}
        for number, name in enumerate(seasons, 1)
    ]
    return movie(
        **{"media_type": "show", "title": "A Show", "seasons": posters, **changes}
    )


def collection(**changes: object) -> dict[str, Any]:
    return {
        "media_type": "collection",
        "title": "A Collection",
        "tmdb_id": 10,
        "poster_url_individual": None,
        "poster_url_matte": None,
        "poster_url_overlay": None,
        "background_url": None,
        "youtube_id_overturedb": None,
        "youtube_id_themerrdb": "4xdyx5NVUhI",
        **changes,
    }


POSTER = "https://autogitr.github.io/OvertureDB/presets/holidays/christmas-poster.jpg"


TMDB = "https://image.tmdb.org/t/p/original/zgZRJZvZn5cpsWAB0zMUdad3iZd.jpg"


def preset(**changes: object) -> dict[str, Any]:
    value: dict[str, Any] = {
        "preset_version": PRESET_VERSION,
        "preset": {
            "id": "holidays",
            "title": "Holidays",
            "description": "Holiday titles.",
            "category": "seasonal",
            "tags": [],
            "media_types": ["movie", "show"],
        },
        "groups": [
            {
                "name": "Decades",
                "generator": {
                    "dimension": "decade",
                    "media_types": ["movie"],
                    "smart": True,
                },
            }
        ],
        "collections": [
            {
                "title": "Christmas",
                "collection_group": "Holidays",
                "active_start_mmdd": "12-01",
                "active_end_mmdd": "12-26",
                "criteria": {
                    "movie": {
                        "conditions": [
                            {
                                "kind": "field",
                                "field": "tmdb_keyword",
                                "operator": "is",
                                "value": "christmas",
                            }
                        ]
                    },
                    "show": {
                        "conditions": [
                            {
                                "kind": "source",
                                "source": {"type": "mdblist", "identifiers": ["a/b"]},
                            }
                        ]
                    },
                },
            }
        ],
    }
    value.update(changes)
    return value


#: The heading each field of an entry's issue form has.
FORM_HEADINGS = {
    "title": "Title",
    "year": "Year",
    "tmdb_id": "TMDB ID",
    "tvdb_id": "TVDB ID",
    "imdb_id": "IMDb ID",
    **{name: f"{label} URL" for name, label in ART_LABELS.items()},
    "seasons": "Season posters",
    "theme": "YouTube theme video ID",
    "no_theme": "No theme",
    "reason": "Reason for modification",
    "remove": "Removal",
}


def form(**fields: object) -> str:
    """An entry's issue body as GitHub writes it, with a title and TMDB ID.

    A checkbox is given as whether it is ticked, and a field as None is empty.
    """
    values: dict[str, object] = {"title": "A Movie", "tmdb_id": 1, "reason": None}
    return "\n\n".join(
        f"### {FORM_HEADINGS[name]}\n\n{_answer(value)}"
        for name, value in (values | fields).items()
    )


def _answer(value: object) -> object:
    if value is None:
        return "_No response_"
    if isinstance(value, bool):
        return f"- [{'X' if value else ' '}] The checkbox's text"
    return value


def write_entry(root: Path, entry: dict[str, Any]) -> Path:
    """Add *entry* to the catalog under *root*, in the file it belongs in."""
    path = root / entry_repo_path(validate_entry(entry))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(entry))
    return path


def entry_count(result: dict[str, Any], outcome: Outcome) -> int:
    """How many entries a bulk import gave *outcome*."""
    return sum(result["entries"][outcome].values())


def write_archive(path: Path, *entries: dict[str, Any]) -> Path:
    """Write a bulk export of *entries*, each in a file named by its place."""
    with ZipFile(path, "w") as archive:
        for index, entry in enumerate(entries):
            archive.writestr(f"{index}.json", json.dumps(entry))
    return path
