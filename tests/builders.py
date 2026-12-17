"""Catalog entries, presets and exports built for a test."""

lazy from typing import Any

lazy from schema.contract import PRESET_VERSION, Entry, validate_entry
lazy from scripts.import_bulk_export import Outcome


def movie(**changes: object) -> dict[str, Any]:
    return {
        "media_type": "movie",
        "title": "A Movie",
        "year": 2026,
        "tmdb_id": 1,
        "tvdb_id": None,
        "imdb_id": None,
        "poster_url": "https://image.tmdb.org/t/p/original/movie.jpg",
        "background_url": None,
        "youtube_id_overturedb": None,
        "youtube_id_themerrdb": None,
        **changes,
    }


def movie_entry(**changes: object) -> Entry:
    """A movie as the catalog reads one."""
    return validate_entry(movie(**changes))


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


def entry_count(result: dict[str, Any], outcome: Outcome) -> int:
    """How many entries a bulk import gave *outcome*."""
    return sum(result["entries"][outcome].values())
