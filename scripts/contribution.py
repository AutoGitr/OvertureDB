"""Build, validate, and preview catalog contributions from GitHub issues."""

lazy import difflib
lazy import json
lazy import re
lazy from dataclasses import dataclass, field
lazy from pathlib import Path
lazy from typing import Any
lazy from urllib.parse import quote

lazy from schema.contract import (
    COLLECTION_POSTER_FIELDS,
    IDENTITY_FIELDS,
    MAX_EXTERNAL_ID,
    catalog_art_url,
    entry_fields,
    validate_entry,
)

lazy from .catalog import (
    ART_LABELS,
    EntryIndex,
    entry_json,
    entry_path,
    new_entry,
)
lazy from .import_themerrdb import extract_youtube_id

ROOT = Path(__file__).resolve().parents[1]
#: What GitHub writes under a heading whose issue form field was left empty.
NO_RESPONSE = "_No response_"


class NoChangesError(ValueError):
    """The contribution's values are already in the catalog."""


@dataclass
class ParsedContribution:
    """What a contribution issue's form gives."""

    media_type: str
    title: str
    year: int | None
    tmdb_id: int | None
    tvdb_id: int | None
    imdb_id: str | None
    #: Artwork links by entry field.
    art: dict[str, str] = field(default_factory=dict[str, str])
    seasons: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])
    youtube_id: str | None = None
    #: The title has no theme music.
    no_theme: bool = False
    modification_reason: str | None = None
    remove: bool = False


def _first_non_empty_line(val: str | None) -> str | None:
    if not val:
        return None
    return next((line for raw in val.splitlines() if (line := raw.strip())), None)


def clean_art_url(raw_url: str | None) -> str | None:
    """Unwrap a submitted artwork link and return its canonical form.

    Raises:
        ValueError: When the link is not catalog artwork.
    """
    url = unwrap(raw_url)
    return catalog_art_url(url) if url else None


def unwrap(raw: str | None) -> str | None:
    """Return a submitted value without its quotes, angle brackets or Markdown link.

    ``None`` when the field was left empty.
    """
    value = (raw or "").strip()
    if not value or value == NO_RESPONSE:
        return None
    if len(value) > 1 and value[0] == value[-1] and value[0] in "\"'":
        value = value[1:-1].strip()
    if value.startswith("<") and value.endswith(">"):
        value = value[1:-1].strip()
    if markdown := re.fullmatch(r"\[[^\]]*\]\(\s*(https?://[^\s)]+)\s*\)", value):
        value = markdown[1]
    return value or None


def clean_youtube_id(raw_id: str | None) -> str | None:
    """Return the YouTube video ID in a submitted link or ID."""
    val = unwrap(raw_id)
    if val is None:
        return None

    # Full YouTube URLs across domains: youtu.be, watch?v=, embed/, shorts/
    video_id = extract_youtube_id(val)
    if video_id:
        return video_id

    raise ValueError(
        f"Invalid YouTube theme ID or URL: '{val}'. "
        "Expected an 11-character video ID or YouTube URL."
    )


def extract_field(body: str, heading: str) -> str | None:
    """Return the text under the form's *heading*, if it is there."""
    lines = body.splitlines()
    target_heading = f"### {heading}".strip()
    capturing = False
    captured_lines: list[str] = []

    for line in lines:
        stripped = line.strip()
        if stripped == target_heading:
            capturing = True
            continue
        if capturing:
            if stripped.startswith("### "):
                break
            captured_lines.append(line)

    if not captured_lines:
        return None

    text = "\n".join(captured_lines).strip()
    if not text or text == NO_RESPONSE:
        return None
    return text


def _extract_media_type(labels: list[str]) -> str:
    media_labels = set(labels) & {"movie", "show", "collection", "bulk"}
    if len(media_labels) != 1 or "bulk" in media_labels:
        raise ValueError("Issue must have exactly one movie, show or collection label.")
    return media_labels.pop()


def _numeric_id(body: str, provider: str, url_pattern: str) -> int | None:
    raw = _first_non_empty_line(extract_field(body, f"{provider} ID"))
    if raw is None:
        return None
    match = re.fullmatch(r"https?://(?:www\.)?" + url_pattern + r"/?(?:\?[^\s]*)?", raw)
    digits = match[1] if match else raw
    if not re.fullmatch(r"[0-9]+", digits):
        raise ValueError(
            f"{provider} ID must contain digits only or a valid {provider} URL."
        )
    value = int(digits)
    if not 0 < value <= MAX_EXTERNAL_ID:
        raise ValueError(f"{provider} ID must be a positive integer below 2^63.")
    return value


def _parse_external_ids(
    body: str, media_type: str
) -> tuple[int | None, int | None, str | None]:
    tmdb_id = _numeric_id(
        body,
        "TMDB",
        r"themoviedb\.org/(?:movie|tv|collection)/([0-9]+)(?:-[^/?#\s]+)?",
    )
    tvdb_id = _numeric_id(
        body, "TVDB", r"thetvdb\.com/(?:dereferrer/)?(?:series|movies?)/([0-9]+)"
    )
    imdb_raw = _first_non_empty_line(extract_field(body, "IMDb ID"))
    imdb_id = None
    if imdb_raw:
        match = re.fullmatch(
            r"(?:https?://(?:www\.)?imdb\.com/title/)?(tt[0-9]+)(?:/)?(?:\?[^\s]*)?",
            imdb_raw,
            flags=re.IGNORECASE,
        )
        if not match:
            raise ValueError(
                "IMDb ID must use the format tt followed by digits "
                "or an IMDb title URL."
            )
        imdb_id = match[1].lower()

    if media_type == "collection":
        if tmdb_id is None or tvdb_id is not None or imdb_id is not None:
            raise ValueError("Collection contributions need a TMDB collection ID only.")
    elif tmdb_id is None and tvdb_id is None and imdb_id is None:
        raise ValueError(
            f"{media_type.capitalize()} contributions need a TMDB, TVDB, or IMDb ID."
        )

    return tmdb_id, tvdb_id, imdb_id


def _parse_seasons(body: str, media_type: str) -> list[dict[str, Any]]:
    seasons_raw = extract_field(body, "Season posters")
    if seasons_raw and media_type != "show":
        raise ValueError(f"Season posters cannot be added to a {media_type}.")

    seasons: list[dict[str, Any]] = []
    if seasons_raw and media_type == "show":
        seen_seasons: set[int] = set()
        for raw in seasons_raw.splitlines():
            line = re.sub(r"^(?:[-*•]|\d+\.)\s*", "", raw.strip()).strip()
            if not line:
                continue
            if "=" not in line:
                raise ValueError(
                    f"Season poster line must use format season_num=url: '{line}'"
                )
            s_num_str, _, s_url = line.partition("=")
            s_num_str = s_num_str.strip()
            s_num_clean = re.sub(
                r"^(?:season|s)\s*", "", s_num_str, flags=re.IGNORECASE
            ).strip()
            if s_num_clean.lower() in {"specials", "special"}:
                s_num = 0
            elif re.fullmatch(r"\d+", s_num_clean):
                s_num = int(s_num_clean)
            else:
                raise ValueError(
                    f"Invalid season number '{s_num_str}' in line: '{line}'"
                )

            s_url = clean_art_url(s_url.strip())
            if not s_url:
                raise ValueError(
                    f"Missing or invalid artwork URL in season poster line: '{line}'"
                )

            if s_num in seen_seasons:
                raise ValueError(f"Duplicate season number in submission: {s_num}")
            seen_seasons.add(s_num)

            seasons.append({"season_num": s_num, "poster_url": s_url})
    return seasons


def _parse_year(body: str, media_type: str) -> int | None:
    """The form's release year, which a collection never has."""
    year_line = _first_non_empty_line(extract_field(body, "Year"))
    if not year_line:
        return None
    if not re.fullmatch(r"\d{4}", year_line) or int(year_line) < 1000:
        raise ValueError("Year must be a four-digit release year.")
    if media_type == "collection":
        raise ValueError("Collections have no release year.")
    return int(year_line)


def _parse_theme(body: str) -> tuple[str | None, bool]:
    """The form's YouTube theme, and whether it says the title has none."""
    youtube_id = clean_youtube_id(
        _first_non_empty_line(extract_field(body, "YouTube theme video ID"))
    )
    no_theme = bool(
        re.search(r"- \[x\]", extract_field(body, "No theme") or "", re.IGNORECASE)
    )
    if no_theme and youtube_id:
        raise ValueError("Give a theme or check No theme, not both.")
    return youtube_id, no_theme


def parse_issue_form(body: str, labels: list[str]) -> ParsedContribution:
    """Return what a contribution issue's form gives."""
    media_type = _extract_media_type(labels)

    title_raw = extract_field(body, "Title")
    title = _first_non_empty_line(title_raw)
    if not title:
        raise ValueError("Missing Title field.")

    year = _parse_year(body, media_type)

    tmdb_id, tvdb_id, imdb_id = _parse_external_ids(body, media_type)

    art = {
        name: url
        for name, label in ART_LABELS.items()
        if (
            url := clean_art_url(
                _first_non_empty_line(extract_field(body, f"{label} URL"))
            )
        )
    }
    collection_posters = art.keys() & set(COLLECTION_POSTER_FIELDS)
    if media_type == "collection" and "poster_url" in art:
        raise ValueError("Collections use Individual, Matte or Overlay poster URL.")
    if media_type != "collection" and collection_posters:
        raise ValueError(
            "Only collections have Individual, Matte or Overlay poster URLs."
        )

    seasons = _parse_seasons(body, media_type)

    youtube_id, no_theme = _parse_theme(body)

    reason_raw = extract_field(body, "Reason for modification")
    modification_reason = reason_raw.strip() if reason_raw else None
    remove = bool(
        re.search(r"- \[x\]", extract_field(body, "Removal") or "", re.IGNORECASE)
    )

    return ParsedContribution(
        media_type=media_type,
        title=title,
        year=year,
        tmdb_id=tmdb_id,
        tvdb_id=tvdb_id,
        imdb_id=imdb_id,
        art=art,
        seasons=seasons,
        youtube_id=youtube_id,
        no_theme=no_theme,
        modification_reason=modification_reason,
        remove=remove,
    )


def reason_text(reason: str | None) -> str:
    """Return the explanation, treating empty form responses as absent."""
    text = (reason or "").strip().strip("\"'").strip()
    return "" if text.lower() in {NO_RESPONSE.lower(), "none", "n/a"} else text


def build_candidate_entry(parsed: ParsedContribution) -> dict[str, Any]:
    """Return the catalog entry a contribution would make."""
    values: dict[str, Any] = {
        "year": parsed.year,
        "tmdb_id": parsed.tmdb_id,
        "tvdb_id": parsed.tvdb_id,
        "imdb_id": parsed.imdb_id,
        **parsed.art,
        "seasons": parsed.seasons,
        "youtube_id_overturedb": parsed.youtube_id,
    }
    fields = entry_fields(parsed.media_type)
    entry = new_entry(
        parsed.media_type,
        parsed.title,
        **{name: value for name, value in values.items() if name in fields},
    )
    if parsed.no_theme:
        entry["no_theme"] = True
    return entry


def _update_seasons(updated: dict[str, Any], seasons: list[dict[str, Any]]) -> None:
    if not seasons:
        return
    seasons_before: list[dict[str, Any]] = updated.get("seasons", [])
    exist_seasons = {s["season_num"]: dict(s) for s in seasons_before}
    for s in seasons:
        exist_seasons[s["season_num"]] = {
            "season_num": s["season_num"],
            "poster_url": s["poster_url"],
        }
    updated["seasons"] = [exist_seasons[num] for num in sorted(exist_seasons.keys())]


def is_replacement(
    existing: dict[str, Any],
    parsed: ParsedContribution,
) -> bool:
    """Check if the contribution replaces metadata, an identifier, artwork or theme."""
    if parsed.title != existing["title"]:
        return True
    if (
        existing.get("year") is not None
        and parsed.year is not None
        and parsed.year != existing["year"]
    ):
        return True
    for id_field in IDENTITY_FIELDS:
        new = getattr(parsed, id_field)
        current = existing.get(id_field)
        if current is not None and new is not None and new != current:
            return True
    for art_field, new in parsed.art.items():
        old = existing.get(art_field)
        if old and new.strip() != old.strip():
            return True

    old_yt = existing.get("youtube_id_overturedb")
    themerr_yt = (existing.get("youtube_id_themerrdb") or "").strip()
    if (
        old_yt
        and parsed.youtube_id
        and parsed.youtube_id.strip() != old_yt.strip()
        and parsed.youtube_id.strip() != themerr_yt
    ):
        return True

    if old_yt and parsed.no_theme:
        return True

    if parsed.media_type == "show" and parsed.seasons:
        seasons_before: list[dict[str, Any]] = existing.get("seasons", [])
        exist_seasons = {
            s["season_num"]: s.get("poster_url")
            for s in seasons_before
            if s.get("poster_url")
        }
        for s in parsed.seasons:
            s_num = s.get("season_num")
            s_poster = s.get("poster_url")
            old_s_poster = exist_seasons.get(s_num)
            if old_s_poster and s_poster and s_poster.strip() != old_s_poster.strip():
                return True

    return False


def _update_entry(
    existing_entry: dict[str, Any],
    parsed: ParsedContribution,
    rel_path: str,
) -> tuple[dict[str, Any], str]:
    orig_content = json.dumps(existing_entry, indent=2, ensure_ascii=False) + "\n"
    updated = dict(existing_entry)
    updated["title"] = parsed.title
    if parsed.year is not None:
        updated["year"] = parsed.year

    for id_field in IDENTITY_FIELDS:
        if (value := getattr(parsed, id_field)) is not None:
            updated[id_field] = value

    updated.update(parsed.art)
    if parsed.media_type == "show":
        _update_seasons(updated, parsed.seasons)
    if parsed.youtube_id and parsed.youtube_id != updated.get("youtube_id_themerrdb"):
        updated["youtube_id_overturedb"] = parsed.youtube_id
    # A contributed theme means the title has one after all.
    if parsed.youtube_id:
        updated.pop("no_theme", None)
    elif parsed.no_theme:
        updated["youtube_id_overturedb"] = None
        updated["no_theme"] = True

    validated = validate_entry(updated)
    new_content = json.dumps(validated, indent=2, ensure_ascii=False) + "\n"
    diff_lines = difflib.unified_diff(
        orig_content.splitlines(keepends=True),
        new_content.splitlines(keepends=True),
        fromfile=f"a/{rel_path}",
        tofile=f"b/{rel_path}",
    )
    return validated, "".join(diff_lines)


def _remove_entry(
    parsed: ParsedContribution,
    index: EntryIndex,
    existing_path: Path | None,
    repo_root: Path,
) -> dict[str, Any]:
    if existing_path is None:
        raise ValueError("Removal needs the identifiers of an existing entry.")
    target_rel = existing_path.relative_to(repo_root).as_posix()
    if not reason_text(parsed.modification_reason):
        raise ValueError(
            f"Removing `{target_rel}` needs a reason: edit the issue and explain "
            "why in 'Reason for modification'."
        )
    existing_entry = index.entries[existing_path]
    diff = "".join(
        difflib.unified_diff(
            entry_json(existing_entry).splitlines(keepends=True),
            [],
            fromfile=f"a/{target_rel}",
            tofile="/dev/null",
        )
    )
    return {
        "status": "ok",
        "additions": {},
        "deletions": [target_rel],
        "entry": None,
        "previous": existing_entry,
        "removed": True,
        "target": target_rel,
        "previous_target": target_rel,
        "is_modification": True,
        "is_addition": False,
        "modification_reason": parsed.modification_reason,
        "diff": diff,
        "media_comparison": format_media_comparison(existing_entry, {}),
    }


def format_media_comparison(
    existing: dict[str, Any],
    updated: dict[str, Any],
) -> str:
    """Format markdown comparing changed artwork and theme fields inline."""
    season_nums = sorted(
        {
            season["season_num"]
            for entry in (existing, updated)
            for season in entry.get("seasons", [])
        }
    )

    # Both sides list every field in entry order, so the lines follow it.
    def selections(entry: dict[str, Any]) -> dict[str, str | None]:
        theme = entry.get("youtube_id_overturedb")
        posters = {s["season_num"]: s["poster_url"] for s in entry.get("seasons", [])}
        return {
            **{label: entry.get(name) for name, label in ART_LABELS.items()},
            **{f"Season {num} Poster": posters.get(num) for num in season_nums},
            "YouTube Theme": f"https://www.youtube.com/watch?v={theme}"
            if theme
            else None,
        }

    old, new = selections(existing), selections(updated)
    lines: list[str] = []
    for label in old:
        before, after = old[label], new[label]
        if before == after:
            continue
        links = [
            f"[{name}]({quote(url, safe='/:?=&%#+,.-_~')})" if url else "_None_"
            for name, url in (("Old", before), ("New", after))
        ]
        lines.append(f"- **{label}:** {' | '.join(links)}")
    return "\n".join(lines)


def process_contribution(parsed: ParsedContribution, repo_root: Path) -> dict[str, Any]:
    """Plan one contribution against the catalog at *repo_root*, writing nothing.

    Returns:
        The file changes (``additions`` by path, ``deletions``), the entry
        before and after, and what the review shows.
    """
    index = EntryIndex.load(repo_root)
    candidate = build_candidate_entry(parsed)
    existing_path = index.find(candidate)
    if parsed.remove:
        return _remove_entry(parsed, index, existing_path, repo_root)

    has_media = bool(
        parsed.art or parsed.seasons or parsed.youtube_id or parsed.no_theme
    )
    if existing_path is None and not has_media:
        raise ValueError(
            "New entry contributions must include at least one artwork URL "
            "(poster, background or season poster) "
            "or YouTube theme ID."
        )

    media_comparison = ""
    existing_entry: dict[str, Any] | None = None
    previous_target: str | None = None
    if existing_path is not None:
        target_rel = existing_path.relative_to(repo_root).as_posix()
        previous_target = target_rel
        existing_entry = dict(index.entries[existing_path])
        is_modification = is_replacement(existing_entry, parsed)
        if is_modification and not reason_text(parsed.modification_reason):
            raise ValueError(
                f"Replacing a value in `{target_rel}` needs a reason: edit the "
                "issue and explain why in 'Reason for modification'."
            )
        validated, diff = _update_entry(existing_entry, parsed, target_rel)
        if not diff.strip():
            themerr_id = existing_entry.get("youtube_id_themerrdb")
            if parsed.youtube_id and parsed.youtube_id == themerr_id:
                raise NoChangesError(
                    f"No changes or additions detected for `{target_rel}`. "
                    "The submitted YouTube theme is already active via ThemerrDB, "
                    "and no other fields were modified."
                )
            raise NoChangesError(
                f"No changes or additions detected for `{target_rel}`. "
                "All submitted values match the existing entry."
            )
        media_comparison = format_media_comparison(existing_entry, validated)
        target_path = index.update(existing_path, validated)
        if target_path != existing_path:
            moved = target_path.relative_to(repo_root).as_posix()
            diff = diff.replace(f"+++ b/{target_rel}", f"+++ b/{moved}", 1)
            target_rel = moved
    else:
        target_path = entry_path(candidate, repo_root / "data")
        target_rel = target_path.relative_to(repo_root).as_posix()
        validated = validate_entry(candidate)
        is_modification = False
        media_comparison = format_media_comparison({}, validated)
        diff_lines = difflib.unified_diff(
            [],
            entry_json(validated).splitlines(keepends=True),
            fromfile="/dev/null",
            tofile=f"b/{target_rel}",
        )
        diff = "".join(diff_lines)

    return {
        "status": "ok",
        "additions": {target_rel: entry_json(validated)},
        "deletions": [previous_target]
        if previous_target and previous_target != target_rel
        else [],
        "entry": validated,
        "previous": existing_entry,
        "removed": False,
        "target": target_rel,
        "previous_target": previous_target,
        "is_modification": is_modification,
        "is_addition": existing_path is not None and not is_modification,
        "modification_reason": parsed.modification_reason if is_modification else None,
        "diff": diff,
        "media_comparison": media_comparison,
        "media_type": validated["media_type"],
        "title": validated["title"],
        "year": validated.get("year"),
        "tmdb_id": validated.get("tmdb_id"),
        "tvdb_id": validated.get("tvdb_id"),
        "imdb_id": validated.get("imdb_id"),
        "youtube_id": validated.get("youtube_id_overturedb"),
    }
