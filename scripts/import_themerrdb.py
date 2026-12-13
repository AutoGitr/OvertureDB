"""Import theme metadata from LizardByte/ThemerrDB into OvertureDB.

Ingests movies, tv shows and movie collections from ThemerrDB's database
branch, updating
existing entries' `youtube_id_themerrdb` or creating new entries when items
do not yet exist in OvertureDB.
"""

lazy import argparse
lazy import json
lazy import os
lazy import re
lazy import sys
lazy from pathlib import Path
lazy from typing import Any, cast
lazy from urllib.parse import parse_qs, urlparse

lazy from schema.contract import (
    IMDB_ID_PATTERN,
    MAX_EXTERNAL_ID,
    POSTER_FIELDS,
    TITLE_MAX_LENGTH,
    YEAR_RANGE,
    YOUTUBE_ID_PATTERN,
    validate_entry,
)
lazy from scripts import publication
lazy from scripts.catalog import EntryIndex, entry_path, new_entry, planned_file_changes

ROOT = Path(__file__).resolve().parents[1]


def extract_youtube_id(value: object) -> str | None:
    """Extract an 11-character YouTube video ID from a URL or raw ID string."""
    if not value or not isinstance(value, str):
        return None

    cleaned = value.strip()
    if YOUTUBE_ID_PATTERN.fullmatch(cleaned):
        return cleaned

    try:
        parsed = urlparse(cleaned)
    except ValueError:
        return None

    host = parsed.hostname or ""
    path = parsed.path
    if parsed.scheme not in {"https", "http"} or parsed.username or parsed.password:
        return None

    if host in {"www.youtube.com", "youtube.com", "m.youtube.com", "music.youtube.com"}:
        if path == "/watch":
            params = parse_qs(parsed.query)
            video_ids = params.get("v")
            if video_ids and YOUTUBE_ID_PATTERN.fullmatch(video_ids[0]):
                return video_ids[0]
        elif path.startswith(("/embed/", "/v/", "/shorts/")):
            video_id = path.split("/")[2]
            if YOUTUBE_ID_PATTERN.fullmatch(video_id):
                return video_id
    elif host in {"youtu.be", "www.youtu.be"}:
        candidate = path.strip("/")
        if YOUTUBE_ID_PATTERN.fullmatch(candidate):
            return candidate

    return None


def parse_year(date_str: object) -> int | None:
    """Extract a 4-digit integer year from an ISO-8601 date string."""
    if not date_str or not isinstance(date_str, str):
        return None
    match = re.prefixmatch(r"(\d{4})", date_str.strip())
    if match:
        year = int(match.group(1))
        first, last = YEAR_RANGE
        if first <= year <= last:
            return year
    return None


def _has_curated_fields(entry: dict[str, Any]) -> bool:
    """Return whether *entry* holds any OvertureDB-curated selection."""
    return bool(
        any(entry.get(field) for field in POSTER_FIELDS)
        or entry.get("background_url")
        or entry.get("seasons")
        or entry.get("youtube_id_overturedb")
        or entry.get("no_theme")
    )


def _clear_removed_theme(
    existing_path: Path, index: EntryIndex, imdb_id: str | None
) -> str:
    """Clear an upstream theme ThemerrDB removed, dropping empty stubs."""
    existing = index.entries[existing_path]
    if existing["youtube_id_themerrdb"] is None:
        return "skipped_no_theme"
    updated = {**existing, "youtube_id_themerrdb": None}
    if not _has_curated_fields(updated):
        index.remove(existing_path)
        return "removed"
    if imdb_id and updated.get("imdb_id") is None and "imdb_id" in updated:
        updated["imdb_id"] = imdb_id
    validate_entry(updated)
    index.update(existing_path, updated)
    return "updated"


def _update_existing(
    existing_path: Path,
    index: EntryIndex,
    youtube_id: str,
    *,
    imdb_id: str | None = None,
) -> str:
    """Update the imported theme and fill a missing IMDb ID, keeping curated fields."""
    existing = index.entries[existing_path]
    updated = {**existing, "youtube_id_themerrdb": youtube_id}
    if imdb_id and updated.get("imdb_id") is None and "imdb_id" in updated:
        updated["imdb_id"] = imdb_id
    if updated["youtube_id_overturedb"] == youtube_id:
        updated["youtube_id_overturedb"] = None
    if updated == existing:
        return "skipped_unchanged"
    validate_entry(updated)

    index.update(existing_path, updated)
    return "updated"


def _create_new_entry(
    item_data: dict[str, Any],
    media_type: str,
    tmdb_id: int,
    *,
    youtube_id: str,
    index: EntryIndex,
    data_dir: Path,
    imdb_id: str | None = None,
) -> str:
    """Plan a new entry with the imported theme and identifiers populated."""
    fields: dict[str, Any] = {}
    if media_type == "movie":
        raw_title = item_data.get("title") or item_data.get("original_title") or ""
        fields["year"] = parse_year(item_data.get("release_date"))
        fields["imdb_id"] = imdb_id
    else:
        raw_title = item_data.get("name") or item_data.get("original_name") or ""
        if media_type == "show":
            fields["year"] = parse_year(item_data.get("first_air_date"))
            fields["imdb_id"] = imdb_id

    if not isinstance(raw_title, str):
        return "skipped_invalid"
    title = raw_title.strip()
    if not title:
        return "skipped_invalid"
    if len(title) > TITLE_MAX_LENGTH:
        title = title[:TITLE_MAX_LENGTH].strip()

    entry = new_entry(
        media_type, title, tmdb_id=tmdb_id, youtube_id_themerrdb=youtube_id, **fields
    )
    validate_entry(entry)

    target_path = entry_path(entry, data_dir)
    if target_path.exists():
        raise ValueError(f"Refusing to overwrite unmatched entry: {target_path}")

    index.put(target_path, entry)

    return "added"


def process_themerr_item(
    record: object,
    media_type: str,
    index: EntryIndex,
    data_dir: Path,
) -> str:
    """Process a single ThemerrDB JSON record.

    Raises:
        ValueError: The record is not a JSON object.
    """
    if not isinstance(record, dict):
        raise ValueError("ThemerrDB record must be an object")
    item_data = cast("dict[str, Any]", record)
    tmdb_id = item_data.get("id")
    if type(tmdb_id) is not int or not 0 < tmdb_id <= MAX_EXTERNAL_ID:
        return "skipped_invalid"

    imdb_id = item_data.get("imdb_id")
    clean_imdb_id = (
        imdb_id
        if media_type != "collection"
        and isinstance(imdb_id, str)
        and IMDB_ID_PATTERN.fullmatch(imdb_id)
        else None
    )
    youtube_id = extract_youtube_id(item_data.get("youtube_theme_url"))

    existing_path = index.find(
        {"media_type": media_type, "tmdb_id": tmdb_id, "imdb_id": clean_imdb_id}
    )
    if existing_path:
        existing = index.entries[existing_path]
        if existing["tmdb_id"] not in {None, tmdb_id} or (
            clean_imdb_id and existing.get("imdb_id") not in {None, clean_imdb_id}
        ):
            raise ValueError(f"Conflicting identifiers for {existing_path}")
        if not youtube_id:
            return _clear_removed_theme(existing_path, index, clean_imdb_id)
        return _update_existing(existing_path, index, youtube_id, imdb_id=clean_imdb_id)

    if not youtube_id:
        return "skipped_no_theme"

    return _create_new_entry(
        item_data,
        media_type,
        tmdb_id,
        youtube_id=youtube_id,
        index=index,
        data_dir=data_dir,
        imdb_id=clean_imdb_id,
    )


def plan_import(
    themerr_dir: Path, overture_dir: Path, *, limit: int | None = None
) -> tuple[
    dict[str, int], list[str], dict[Path, dict[str, Any]], dict[Path, dict[str, Any]]
]:
    """Plan applying ThemerrDB to the catalog, writing nothing.

    Returns:
        The counts, the titles that lose their OvertureDB theme because
        ThemerrDB now uses the same video, and the entries before and after.

    Raises:
        ValueError: When *limit* is not positive or a ThemerrDB folder is missing.
    """
    if limit is not None and limit <= 0:
        raise ValueError("Limit must be a positive integer")
    targets = [
        ("movie", themerr_dir / "movies" / "themoviedb"),
        ("show", themerr_dir / "tv_shows" / "themoviedb"),
        ("collection", themerr_dir / "movie_collections" / "themoviedb"),
    ]
    for _, folder in targets:
        if not folder.is_dir():
            raise ValueError(f"ThemerrDB directory does not exist: {folder}")
    data_dir = overture_dir / "data"
    index = EntryIndex.load(overture_dir)
    original_entries = dict(index.entries)

    stats: dict[str, int] = {
        "scanned": 0,
        "updated": 0,
        "added": 0,
        "removed": 0,
        "skipped_no_theme": 0,
        "skipped_unchanged": 0,
        "skipped_invalid": 0,
        "skipped_error": 0,
    }

    for media_type, folder in targets:
        for path in sorted(folder.glob("*.json")):
            if limit and stats["scanned"] >= limit:
                break
            stats["scanned"] += 1

            try:
                outcome = process_themerr_item(
                    json.loads(path.read_text()),
                    media_type,
                    index,
                    data_dir,
                )
            except (OSError, ValueError) as exc:
                print(
                    f"Error importing ThemerrDB file {path}: {exc}",
                    file=sys.stderr,
                )
                stats["skipped_error"] += 1
                continue

            stats[outcome] += 1

    lost = sorted(
        entry["title"]
        for path, entry in index.entries.items()
        if path in original_entries
        and original_entries[path]["youtube_id_overturedb"]
        and not entry["youtube_id_overturedb"]
    )
    return stats, lost, original_entries, index.entries


def import_themerrdb(
    themerr_dir: Path, root: Path, *, limit: int | None = None
) -> tuple[dict[str, int], list[str]]:
    """Publish ThemerrDB's changes to the catalog as one signed commit on ``main``.

    Returns:
        The counts and the titles that lost their OvertureDB theme.
    """
    result: tuple[dict[str, int], list[str]] = ({}, [])

    def prepare(candidate: Path) -> publication.Commit | None:
        nonlocal result
        stats, lost, original, planned = plan_import(
            themerr_dir, candidate, limit=limit
        )
        result = stats, lost
        if stats["skipped_error"]:
            raise ValueError("ThemerrDB import contains errors; nothing was published")
        additions, deletions = planned_file_changes(original, planned, candidate)
        if not additions and not deletions:
            return None
        removed = f", {stats['removed']} removed" if stats["removed"] else ""
        headline = (
            f"Import ThemerrDB themes "
            f"({stats['added']} added, {stats['updated']} updated{removed})"
        )
        return headline, "", additions, deletions

    publication.publish(os.environ["GITHUB_REPOSITORY"], root, prepare, lambda: True)
    return result


def main() -> int:
    """Import ThemerrDB's themes, returning the exit status."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--themerr-dir",
        type=Path,
        required=True,
        help="Path to a checkout of ThemerrDB's database branch",
    )
    parser.add_argument(
        "--overture-dir",
        type=Path,
        default=ROOT,
        help="Path to OvertureDB root directory",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Limit number of items processed (for debugging)",
    )
    parser.add_argument("--output", type=Path, help="Write import counts as JSON")
    args = parser.parse_args()

    print("Starting ThemerrDB import...")
    try:
        stats, lost_themes = import_themerrdb(
            themerr_dir=args.themerr_dir.resolve(),
            root=args.overture_dir.resolve(),
            limit=args.limit,
        )
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"Import failed: {exc}", file=sys.stderr)
        return 1

    if args.output:
        args.output.write_text(json.dumps({**stats, "lost_themes": lost_themes}))

    print("\n--- ThemerrDB Import Summary ---")
    for key, count in stats.items():
        print(f"{key:>20}: {count}")

    if stats["skipped_error"] > 0:
        print(
            f"\nWarning: Encountered {stats['skipped_error']} errors during import.",
            file=sys.stderr,
        )
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
