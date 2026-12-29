"""Build, validate, and preview catalog contributions from GitHub issues."""

lazy import difflib
lazy import re
lazy from dataclasses import dataclass
lazy from pathlib import Path

lazy from schema.contract import (
    COLLECTION_POSTER_FIELDS,
    IDENTITY_FIELDS,
    MAX_EXTERNAL_ID,
    Entry,
    SeasonEntry,
    catalog_art_url,
    entry_fields,
    replaced_fields,
    validate_entry,
)
lazy from scripts.catalog import (
    ART_LABELS,
    EntryIndex,
    entry_json,
    entry_path,
    extract_youtube_id,
    has_media,
    merge_entry,
    new_entry,
)

#: What GitHub writes under a heading whose issue form field was left empty.
NO_RESPONSE = "_No response_"


class NoChangesError(ValueError):
    """The contribution's values are already in the catalog."""


@dataclass(frozen=True, slots=True)
class IssueForm:
    """What a contribution issue's form gives."""

    #: What the form gives for the title; the fields it leaves empty are too.
    entry: Entry
    #: Why it replaces or removes what the catalog holds.
    reason: str | None = None
    remove: bool = False


@dataclass(frozen=True, slots=True)
class Contribution:
    """What one contribution does to the catalog."""

    #: The entry before, ``None`` for a title the catalog lacks.
    previous: Entry | None
    #: The entry after, ``None`` when it is removed.
    entry: Entry | None
    additions: dict[str, str | bytes]
    deletions: list[str]
    diff: str
    #: Why it replaces or removes what the catalog holds; ``None`` when it only adds.
    reason: str | None = None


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
        link: str = markdown[1]
        return link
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


def _ticked(body: str, heading: str) -> bool:
    """Whether the checkbox under *heading* is ticked."""
    return "- [x]" in (extract_field(body, heading) or "").casefold()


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
        title_id: str = match[1]
        imdb_id = title_id.lower()

    if media_type == "collection":
        if tmdb_id is None or tvdb_id is not None or imdb_id is not None:
            raise ValueError("Collection contributions need a TMDB collection ID only.")
    elif tmdb_id is None and tvdb_id is None and imdb_id is None:
        raise ValueError(
            f"{media_type.capitalize()} contributions need a TMDB, TVDB, or IMDb ID."
        )

    return tmdb_id, tvdb_id, imdb_id


def _parse_seasons(body: str, media_type: str) -> list[SeasonEntry]:
    seasons_raw = extract_field(body, "Season posters")
    if seasons_raw and media_type != "show":
        raise ValueError(f"Season posters cannot be added to a {media_type}.")

    seasons: list[SeasonEntry] = []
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
    if not re.fullmatch(r"[1-9]\d{3}", year_line):
        raise ValueError("Year must be a four-digit release year.")
    if media_type == "collection":
        raise ValueError("Collections have no release year.")
    return int(year_line)


def _parse_theme(body: str) -> tuple[str | None, bool]:
    """The form's YouTube theme, and whether it says the title has none."""
    youtube_id = clean_youtube_id(
        _first_non_empty_line(extract_field(body, "YouTube theme video ID"))
    )
    no_theme = _ticked(body, "No theme")
    if no_theme and youtube_id:
        raise ValueError("Give a theme or check No theme, not both.")
    return youtube_id, no_theme


def parse_issue_form(body: str, labels: list[str]) -> IssueForm:
    """Return what a contribution issue's form gives."""
    media_type = _extract_media_type(labels)

    title_raw = extract_field(body, "Title")
    title = _first_non_empty_line(title_raw)
    if not title:
        raise ValueError("Missing Title field.")

    year = _parse_year(body, media_type)

    tmdb_id, tvdb_id, imdb_id = _parse_external_ids(body, media_type)

    art: dict[str, str] = {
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

    youtube_id, no_theme = _parse_theme(body)
    values: dict[str, object] = {
        "year": year,
        "tmdb_id": tmdb_id,
        "tvdb_id": tvdb_id,
        "imdb_id": imdb_id,
        **art,
        "seasons": _parse_seasons(body, media_type),
        "youtube_id_overturedb": youtube_id,
    }
    fields = entry_fields(media_type)
    return IssueForm(
        entry=new_entry(
            media_type,
            title,
            **{name: value for name, value in values.items() if name in fields},
            **({"no_theme": True} if no_theme else {}),
        ),
        reason=reason_text(extract_field(body, "Reason for modification")),
        remove=_ticked(body, "Removal"),
    )


def reason_text(reason: str | None) -> str | None:
    """Return the explanation, or None for an answer that gives none."""
    text = (reason or "").strip().strip("\"'").strip()
    return None if text.lower() in {"", "none", "n/a"} else text


def _diff(before: tuple[str, Entry] | None, after: tuple[str, Entry] | None) -> str:
    """The change from one entry file, by name and content, to another."""

    def side(prefix: str, file: tuple[str, Entry] | None) -> tuple[str, list[str]]:
        if file is None:
            return "/dev/null", []
        name, entry = file
        return f"{prefix}/{name}", entry_json(entry).splitlines(keepends=True)

    old_name, old = side("a", before)
    new_name, new = side("b", after)
    return "".join(difflib.unified_diff(old, new, old_name, new_name))


def _updated(held: Entry, form: IssueForm) -> Entry:
    """The entry *held* with everything the form gives in place of its own."""
    given = form.entry
    names = {
        name: value
        for name in ("title", "year", *IDENTITY_FIELDS)
        if (value := given.get(name)) is not None
    }
    return merge_entry(validate_entry({**held, **names}), given, overwrite=True)


def _no_changes(name: str, held: Entry, form: IssueForm) -> NoChangesError:
    theme = form.entry["youtube_id_overturedb"]
    return NoChangesError(
        f"No changes or additions detected for `{name}`. "
        + (
            "The submitted YouTube theme is already active via ThemerrDB, "
            "and no other fields were modified."
            if theme and theme == held["youtube_id_themerrdb"]
            else "All submitted values match the existing entry."
        )
    )


def process_contribution(form: IssueForm, repo_root: Path) -> Contribution:
    """Plan one contribution against the catalog at *repo_root*, writing nothing.

    Raises:
        NoChangesError: When the catalog already holds what the form gives.
        ValueError: Naming what the issue needs to change.
    """
    index = EntryIndex.load(repo_root)

    def repo_path(path: Path) -> str:
        return path.relative_to(repo_root).as_posix()

    path = index.find(form.entry)
    if path is None:
        if form.remove:
            raise ValueError("Removal needs the identifiers of an existing entry.")
        if not has_media(form.entry):
            raise ValueError(
                "New entry contributions must include at least one artwork URL "
                "(poster, background or season poster) "
                "or YouTube theme ID."
            )
        name = repo_path(entry_path(form.entry, repo_root / "data"))
        return Contribution(
            previous=None,
            entry=form.entry,
            additions={name: entry_json(form.entry)},
            deletions=[],
            diff=_diff(None, (name, form.entry)),
        )

    held, held_name = index.entries[path], repo_path(path)
    replaces = form.remove or bool(replaced_fields(held, form.entry))
    if replaces and form.reason is None:
        action = "Removing" if form.remove else "Replacing a value in"
        raise ValueError(
            f"{action} `{held_name}` needs a reason: edit the issue and explain "
            "why in 'Reason for modification'."
        )
    if form.remove:
        return Contribution(
            previous=held,
            entry=None,
            additions={},
            deletions=[held_name],
            diff=_diff((held_name, held), None),
            reason=form.reason,
        )
    updated = _updated(held, form)
    if updated == held:
        raise _no_changes(held_name, held, form)
    name = repo_path(index.update(path, updated))
    return Contribution(
        previous=held,
        entry=updated,
        additions={name: entry_json(updated)},
        deletions=[held_name] if name != held_name else [],
        diff=_diff((held_name, held), (name, updated)),
        reason=form.reason if replaces else None,
    )
