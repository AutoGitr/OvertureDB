"""Import a bulk export: fill what entries lack, or for an admin, replace it.

Every contribution adds new entries and fills empty identifiers, years, art,
season posters and OvertureDB themes. An admin's contribution also replaces
the art, season posters and OvertureDB themes entries hold. Imported ThemerrDB
themes are never set or replaced.
"""

lazy import json
lazy from collections import Counter
lazy from dataclasses import dataclass, field
lazy from html import escape
lazy from pathlib import Path
lazy from typing import Any, Literal
lazy from zipfile import ZipFile

lazy from schema.contract import (
    ART_FIELDS,
    ENTRY_FOLDERS,
    IDENTITY_FIELDS,
    Entry,
    is_object,
    season_posters,
    validate_entry,
)
lazy from scripts.catalog import (
    ART_LABELS,
    EntryIndex,
    entry_path,
    has_media,
    merge_entry,
    new_entry,
    planned_file_changes,
)

MAX_ARCHIVE_ENTRIES = 100_000
MAX_SINGLE_ENTRY_BYTES = 1 * 1024 * 1024  # 1 MB
MAX_TOTAL_UNCOMPRESSED_BYTES = 50 * 1024 * 1024  # 50 MB

type Outcome = Literal["new", "updated", "overwritten", "unchanged"]
#: What a contribution did to each entry it names, in the order tables list them.
OUTCOMES: tuple[Outcome, ...] = ("new", "updated", "overwritten", "unchanged")
#: The outcomes reviewers check, those replacing approved values first.
REVIEWED: tuple[Outcome, ...] = ("overwritten", "updated", "new")
OUTCOME_LABELS: dict[Outcome, str] = {
    "new": "New entries",
    "updated": "Filled gaps",
    "overwritten": "Overwritten",
    "unchanged": "Unchanged",
}
#: What a change sets, in the order previews list them.
CHANGE_KINDS = (
    "identifiers",
    "release years",
    "posters",
    "backgrounds",
    "season posters",
    "themes",
)
#: Changes reviewers open links for; identifiers and years are listed as text.
MEDIA_KINDS = frozenset({"posters", "backgrounds", "season posters", "themes"})
type Effect = Literal["added", "filled", "replaced"]
#: How a change lands: in a new entry, in an empty field, or over a held value.
EFFECTS: tuple[Effect, ...] = ("added", "filled", "replaced")
#: What a change shows in place of a theme for a title that has none.
NO_THEME = "No theme"


@dataclass(frozen=True, slots=True)
class Change:
    """One value a contribution changes on an entry."""

    kind: str
    label: str
    #: The value it sets, ``None`` when it removes one.
    new: object
    #: The value it replaces, ``None`` when the field was empty.
    old: object = None


def entry_changes(existing: Entry | None, updated: Entry | None) -> list[Change]:
    """What changes from *existing* to *updated*, where ``None`` is no entry.

    Artwork, season posters and the OvertureDB theme, and the identifiers and
    year an entry lacked. A new entry's name it, so they are not changes.
    """
    old: dict[str, object] = {**existing} if existing else {}
    new: dict[str, object] = {**updated} if updated else {}
    held = season_posters(existing) if existing else {}
    given = season_posters(updated) if updated else {}
    now_none = new.get("no_theme") and not old.get("no_theme")
    values = [
        *(
            (
                "backgrounds" if name == "background_url" else "posters",
                ART_LABELS[name],
                old.get(name),
                new.get(name),
            )
            for name in ART_FIELDS
        ),
        *(
            (
                "season posters",
                f"Season {number} poster",
                held.get(number),
                given.get(number),
            )
            for number in sorted(held | given)
        ),
        (
            "themes",
            "Theme",
            old.get("youtube_id_overturedb"),
            new.get("youtube_id_overturedb") or (NO_THEME if now_none else None),
        ),
    ]
    filled = [
        Change("release years" if name == "year" else "identifiers", name, new[name])
        for name in (*IDENTITY_FIELDS, "year")
        if old and new.get(name) is not None and old.get(name) is None
    ]
    return filled + [
        Change(kind, label, after, before)
        for kind, label, before, after in values
        if before != after
    ]


def entry_outcome(existing: Entry | None, changes: list[Change]) -> Outcome:
    """What the contribution did to one entry."""
    if existing is None:
        return "new"
    if not changes:
        return "unchanged"
    return "overwritten" if any(c.old is not None for c in changes) else "updated"


def change_effect(outcome: Outcome, change: Change) -> Effect:
    """How one change lands in an entry with *outcome*."""
    if outcome == "new":
        return "added"
    return "filled" if change.old is None else "replaced"


@dataclass
class ReviewItem:
    """One entry's changes, as reviewers check them."""

    title: str
    year: int | None
    media_type: str
    outcome: Outcome
    changes: list[Change] = field(default_factory=list[Change])


def _link(kind: str, value: object, text: str | None = None) -> str:
    if value is None:
        return "_None_"
    if kind != "themes":
        return f"[{text or 'View image'}](<{escape(str(value))}>)"
    if value == NO_THEME:
        return NO_THEME
    video = f"https://www.youtube.com/watch?v={value}"
    return f"[{text}]({video})" if text else f"[Watch video]({video}) (`{value}`)"


def change_lines(changes: list[Change]) -> list[str]:
    """Render *changes* as a list: what was filled in, then each link."""
    lines: list[str] = []
    if filled := [f"{c.label}={c.new}" for c in changes if c.kind not in MEDIA_KINDS]:
        lines.append(f"- **Added:** `{', '.join(filled)}`")
    for change in changes:
        if change.kind not in MEDIA_KINDS:
            continue
        shown = (
            _link(change.kind, change.new)
            if change.old is None
            else f"{_link(change.kind, change.old, 'Current')} → "
            f"{_link(change.kind, change.new, 'New')}"
        )
        lines.append(f"- **{change.label}:** {shown}")
    return lines


def _item_lines(item: ReviewItem) -> list[str]:
    year = f" ({item.year})" if item.year else ""
    title = escape(item.title).replace("\n", " ").replace("\r", " ")
    title = title.replace("@", "&#64;").replace("[", "&#91;")
    return [f"#### {title}{year}", *change_lines(item.changes), ""]


def format_review_markdown(
    review_items: list[ReviewItem], *, max_chars: int = 45_000
) -> str:
    """Render every reviewed change, grouped by outcome, then by media type.

    Overwritten entries come first and open, since they replace what
    reviewers approved before. Entries are alphabetical within each group.

    Raises:
        ValueError: When the list does not fit, since approval applies only
            what the preview shows.
    """
    lines: list[str] = []
    for outcome in REVIEWED:
        group = [item for item in review_items if item.outcome == outcome]
        if not group:
            continue
        opened = " open" if outcome == "overwritten" else ""
        lines.extend(
            [
                f"<details{opened}>",
                f"<summary><b>{OUTCOME_LABELS[outcome]} ({len(group)})</b></summary>",
                "<br />",
                "",
            ]
        )
        for media_type, folder in ENTRY_FOLDERS.items():
            typed = sorted(
                (item for item in group if item.media_type == media_type),
                key=lambda item: (item.title.lower(), item.year or 0),
            )
            if typed:
                lines.extend([f"### {folder.capitalize()}", ""])
            for item in typed:
                lines.extend(_item_lines(item))
        lines.extend(["</details>", ""])
    markdown = "\n".join(lines).strip()
    if len(markdown) + 150 > max_chars:
        raise ValueError(
            f"{len(review_items):,} changed entries exceed the GitHub comment limit. "
            "Split the export into smaller archives (e.g. up to 500 items) "
            "so every change can be verified in the preview."
        )
    return markdown


def load_incoming_entries(archive_path: Path) -> list[tuple[str, bytes]]:
    """Read bounded candidate records; parse each within its validation boundary."""
    with ZipFile(archive_path) as archive:
        json_infos = [
            info
            for info in archive.infolist()
            if info.filename.endswith(".json") and not info.is_dir()
        ]
        _check_sizes([(info.filename, info.file_size) for info in json_infos])
        try:
            return [(info.filename, archive.read(info)) for info in json_infos]
        except (RuntimeError, NotImplementedError) as exc:
            raise ValueError(
                "Use an unencrypted ZIP with supported compression (ZIP_DEFLATED)."
            ) from exc


def _check_sizes(sizes: list[tuple[str, int]]) -> None:
    if not sizes:
        raise ValueError("No JSON entries found")
    if len(sizes) > MAX_ARCHIVE_ENTRIES:
        raise ValueError(
            f"Input exceeds maximum allowed entries ({MAX_ARCHIVE_ENTRIES})"
        )
    if sum(size for _, size in sizes) > MAX_TOTAL_UNCOMPRESSED_BYTES:
        raise ValueError("Input exceeds maximum allowed uncompressed size (50 MB)")
    for name, size in sizes:
        if size > MAX_SINGLE_ENTRY_BYTES:
            raise ValueError(f"{name} exceeds maximum size (1 MB)")


@dataclass(slots=True)
class _Tally:
    """What a planned import does: each entry's outcome and each change."""

    entries: dict[Outcome, Counter[str]] = field(
        default_factory=lambda: {outcome: Counter[str]() for outcome in OUTCOMES}
    )
    changes: dict[str, Counter[Effect]] = field(
        default_factory=lambda: {kind: Counter[Effect]() for kind in CHANGE_KINDS}
    )
    #: The entries whose artwork or themes change, for review.
    review: list[ReviewItem] = field(default_factory=list[ReviewItem])

    def record(self, existing: Entry | None, entry: Entry) -> None:
        """Count one entry's final outcome and changes, as *existing* becomes it."""
        made = entry_changes(existing, entry)
        outcome = entry_outcome(existing, made)
        self.entries[outcome][entry["media_type"]] += 1
        for change in made:
            self.changes[change.kind][change_effect(outcome, change)] += 1
        if any(c.kind in MEDIA_KINDS for c in made):
            self.review.append(
                ReviewItem(
                    title=entry["title"],
                    year=entry.get("year"),
                    media_type=entry["media_type"],
                    outcome=outcome,
                    changes=made,
                )
            )


def _new_entry(incoming: Entry) -> Entry:
    """Return the entry *incoming* adds, with each field it leaves out empty."""
    if not has_media(incoming):
        raise ValueError("New bulk entries must include artwork or an OvertureDB theme")
    return new_entry(**incoming)


def _merge(
    incoming_entries: list[tuple[str, bytes]],
    index: EntryIndex,
    data_dir: Path,
    tally: _Tally,
    *,
    overwrite: bool,
) -> list[str]:
    """Plan each incoming entry into *index*; return the ones that failed, why."""
    errors: list[str] = []
    for name, raw_entry in incoming_entries:
        try:
            incoming: object = json.loads(raw_entry)
            if is_object(incoming):
                # Only the importer supplies authoritative imported themes.
                incoming["youtube_id_themerrdb"] = None
            entry = validate_entry(incoming)
            existing_path = index.find(entry)
            if existing_path is None:
                created = _new_entry(entry)
                index.put(entry_path(created, data_dir), created)
                continue
            existing = index.entries[existing_path]
            updated = merge_entry(existing, entry, overwrite=overwrite)
            if updated == existing:
                tally.entries["unchanged"][entry["media_type"]] += 1
            else:
                index.update(existing_path, updated)
        except ValueError as exc:
            errors.append(f"{name}: {exc}")
    return errors


def import_bulk_export(
    *,
    overture_dir: Path,
    archive_path: Path,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Plan merging bulk export items into the catalog, writing nothing.

    *overwrite* replaces the values entries hold.

    Returns:
        The planned file changes, every entry's outcome by media type, every
        change by kind and effect, the errors and the review.
    """
    original = EntryIndex.load(overture_dir)
    index = EntryIndex()
    for path, entry in original.entries.items():
        index.put(path, entry)
    incoming_entries = load_incoming_entries(archive_path)
    tally = _Tally()
    errors = _merge(
        incoming_entries, index, overture_dir / "data", tally, overwrite=overwrite
    )
    additions, deletions = planned_file_changes(
        original.entries, index.entries, overture_dir
    )
    # Count and review final changed entries, not intermediate input records.
    for name in additions:
        entry = index.entries[overture_dir / name]
        previous_path = original.find(entry)
        tally.record(
            None if previous_path is None else original.entries[previous_path], entry
        )
    # Validation errors take priority over review size; an invalid archive cannot
    # be approved, and contributors need the conflicts to repair it first.
    review_markdown = "" if errors else format_review_markdown(tally.review)

    return {
        "additions": additions,
        "deletions": deletions,
        "total_incoming": len(incoming_entries),
        "overwrite": overwrite,
        "entries": {
            outcome: {
                media_type: counts[media_type]
                for media_type in ENTRY_FOLDERS
                if counts[media_type]
            }
            for outcome, counts in tally.entries.items()
        },
        "changes": {
            kind: {effect: counts[effect] for effect in EFFECTS if counts[effect]}
            for kind, counts in tally.changes.items()
            if counts
        },
        "errors": errors,
        "review_markdown": review_markdown,
    }
