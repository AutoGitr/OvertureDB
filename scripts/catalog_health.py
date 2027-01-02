"""Check the least recently checked entries and report problems in one issue.

Checks artwork reachability, the 1% rule and theme availability, and warns about
artwork below the recommended resolution. Results are kept on the
``state/health`` branch.
"""

lazy import argparse
lazy import hashlib
lazy import os
lazy import sys
lazy from datetime import UTC, datetime
lazy from http import HTTPStatus
lazy from pathlib import Path
lazy from typing import Any, NamedTuple, TypedDict
lazy from urllib.error import HTTPError
lazy from urllib.parse import urlencode

lazy from schema.contract import Entry
lazy from scripts.catalog import (
    NOT_EMBEDDABLE,
    ROOT,
    TransientError,
    art_fields,
    aspect_problem,
    check_art_url,
    entry_files,
    preset_files,
    preset_provider_art,
    resolution_warning,
    theme_problem,
)
lazy from scripts.github import BOT_LOGIN, api, load_state, pages, save_state

STATE_BRANCH = "state/health"
#: Bump when health rules change so cached findings are re-evaluated.
HEALTH_RULES_VERSION = 3
HEALTH_LIMIT = 200
HEALTH_LABEL = "health"
HEALTH_TITLE = "Catalog health"
MAX_ISSUE_BODY = 60000
_THEMERRDB_PREFIX = "youtube_id_themerrdb "


class EntryState(TypedDict, closed=True):
    """The last health check of one entry."""

    checked: str
    hash: str
    problems: list[str]
    warnings: list[str]


class State(TypedDict, closed=True):
    """The health checks of every entry, as ``state/health`` keeps them."""

    entries: dict[str, EntryState]


class Findings(NamedTuple):
    """What is broken in an entry, and what is only below the recommendation."""

    problems: list[str]
    warnings: list[str]


def empty_state() -> State:
    """Return a state that holds no checks."""
    return {"entries": {}}


def record_hash(path: Path) -> str:
    """Return the versioned content digest stored in ``state/health``."""
    digest = hashlib.sha1(path.read_bytes(), usedforsecurity=False).hexdigest()
    return f"v{HEALTH_RULES_VERSION}:{digest}"


def select_entries(
    hashes: dict[str, str], known: dict[str, EntryState], limit: int
) -> list[str]:
    """Recheck changed entries with findings, plus *limit* from the rotation."""
    if limit < 0:
        raise ValueError("The health check limit must be zero or greater.")
    fixes = {
        path
        for path, entry in known.items()
        if path in hashes
        and (entry["problems"] or entry["warnings"])
        and entry["hash"] != hashes[path]
    }

    def priority(path: str) -> tuple[int, str, str]:
        entry = known.get(path)
        if entry is None:
            return 0, "", path
        # New rules make every entry changed, so the oldest check goes first.
        return 1 if entry["hash"] != hashes[path] else 2, entry["checked"], path

    return sorted(fixes) + sorted(hashes.keys() - fixes, key=priority)[:limit]


class Checked(NamedTuple):
    """What the health check reads of an entry or preset."""

    #: As the report names it.
    title: str
    #: Each artwork link with its kind: poster or background.
    art: list[tuple[str, str]]
    #: Each YouTube ID with the field holding it.
    themes: list[tuple[str, str]]

    @classmethod
    def of_entry(cls, entry: Entry) -> Checked:
        """What to check of *entry*."""
        year = entry.get("year")
        themes = [
            ("youtube_id_overturedb", entry["youtube_id_overturedb"]),
            ("youtube_id_themerrdb", entry["youtube_id_themerrdb"]),
        ]
        return cls(
            title=f"{entry['title']} ({year})" if year else entry["title"],
            art=art_fields(entry),
            themes=[(name, video) for name, video in themes if video],
        )

    @classmethod
    def of_preset(cls, preset: dict[str, Any]) -> Checked:
        """What to check of *preset*; the catalog serves its own images itself."""
        return cls(
            title=preset["preset"]["title"],
            art=preset_provider_art(preset),
            themes=[],
        )


def artwork_findings(checked: Checked) -> Findings:
    """Return what is broken in an entry's art, and what is below the recommendation."""
    findings = Findings([], [])
    for kind, url in sorted(set(checked.art)):
        try:
            size = check_art_url(url)
        except HTTPError as exc:
            exc.close()
            if (
                exc.code == HTTPStatus.TOO_MANY_REQUESTS
                or exc.code >= HTTPStatus.INTERNAL_SERVER_ERROR
            ):
                raise TransientError(f"{url} answered HTTP {exc.code}") from exc
            findings.problems.append(f"{kind} {url}: HTTP {exc.code}")
            continue
        except OSError as exc:
            raise TransientError(str(exc)) from exc
        except ValueError as exc:
            findings.problems.append(f"{kind} {url}: {exc}")
            continue
        if size is None:
            continue
        if problem := aspect_problem(kind, *size):
            findings.problems.append(f"{kind} {url}: {problem}")
        elif warning := resolution_warning(kind, *size):
            findings.warnings.append(f"{kind} {url}: {warning}")
    return findings


def entry_findings(checked: Checked) -> Findings:
    """Return what *checked* has wrong; TransientError means try again later.

    A ThemerrDB theme that is not embeddable is fine: it still downloads, and
    ThemerrDB accepts it.
    """
    findings = artwork_findings(checked)
    for field, youtube_id in checked.themes:
        problem = theme_problem(youtube_id)
        if problem == NOT_EMBEDDABLE and field == "youtube_id_themerrdb":
            continue
        if problem:
            findings.problems.append(f"{field} {youtube_id}: {problem}")
    return findings


def check_health(
    state: State,
    files: dict[str, tuple[str, Checked]],
    now: datetime,
    *,
    limit: int,
) -> State:
    """Check the selected entries and return the updated state."""
    known = {path: record for path, record in state["entries"].items() if path in files}
    for path in select_entries(
        {path: digest for path, (digest, _) in files.items()}, known, limit
    ):
        digest, entry = files[path]
        try:
            findings = entry_findings(entry)
        except TransientError as exc:
            print(f"Retrying {path} next run: {exc}", file=sys.stderr)
            continue
        known[path] = {
            "checked": now.date().isoformat(),
            "hash": digest,
            "problems": findings.problems,
            "warnings": findings.warnings,
        }
    return {"entries": known}


def render(
    state: State, entries: dict[str, Checked], *, limit: int = HEALTH_LIMIT
) -> str:
    """Return the health report of *state*, listing at most *limit* entries."""
    checked = sum(1 for path in entries if path in state["entries"])
    lines = [
        (
            "Updated by the Catalog Health workflow. This run checks all changed "
            f"entries with reported findings, plus up to {limit} entries from the "
            "rotation (new, then changed, then least recently checked). "
            f"{checked:,} of {len(entries):,} entries have been checked so far."
        ),
    ]
    records = sorted(state["entries"].items())
    curated = [
        (
            path,
            [
                item
                for item in record["problems"]
                if not item.startswith(_THEMERRDB_PREFIX)
            ],
        )
        for path, record in records
    ]
    themerrdb = [
        (
            path,
            [item for item in record["problems"] if item.startswith(_THEMERRDB_PREFIX)],
        )
        for path, record in records
    ]
    sections = (
        ("Problems", curated),
        ("ThemerrDB themes", themerrdb),
        (
            "Below the recommended resolution",
            [(path, record["warnings"]) for path, record in records],
        ),
    )
    for heading, findings in sections:
        found = [(path, items) for path, items in findings if items]
        lines.extend(["", f"### {heading}", ""])
        for index, (path, items) in enumerate(found):
            item = [f"- `{path}` {entries[path].title}", *(f"  - {i}" for i in items)]
            if sum(len(line) + 1 for line in [*lines, *item]) > MAX_ISSUE_BODY - 400:
                lines.append(f"- ... and {len(found) - index:,} more entries")
                break
            lines.extend(item)
        if not found:
            lines.append("None found.")
    return "\n".join(lines) + "\n"


def publish_report(repo: str, body: str) -> None:
    """Write *body* as the open health issue, opening one if there is none."""
    query = urlencode({"labels": HEALTH_LABEL, "state": "open", "per_page": 100})
    existing = next(
        (
            issue
            for issue in pages(f"repos/{repo}/issues?{query}")
            if issue["user"]["login"] == BOT_LOGIN
        ),
        None,
    )
    if existing and (existing["title"], existing["body"]) == (HEALTH_TITLE, body):
        return
    if existing:
        api(
            f"repos/{repo}/issues/{existing['number']}",
            {"title": HEALTH_TITLE, "body": body},
            method="PATCH",
        )
    else:
        api(
            f"repos/{repo}/issues",
            {"title": HEALTH_TITLE, "body": body, "labels": [HEALTH_LABEL]},
        )


def main() -> int:
    """Check the next entries and publish the report, returning the exit status."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--limit",
        type=int,
        default=HEALTH_LIMIT,
        help="Rotating entries to check, in addition to changed problem entries",
    )
    args = parser.parse_args()
    now = datetime.now(UTC)
    try:
        saved, parent = load_state(STATE_BRANCH)
        fields = set(EntryState.__annotations__)
        # A record that lacks a field is checked again instead of being read.
        initial: State = {
            "entries": {
                path: record
                for path, record in saved.get("entries", {}).items()
                if set(record) == fields
            }
        }
        files = {
            path.relative_to(ROOT).as_posix(): (record_hash(path), checked)
            for path, checked in [
                *((path, Checked.of_entry(entry)) for path, entry in entry_files(ROOT)),
                *(
                    (path, Checked.of_preset(preset))
                    for path, preset in preset_files(ROOT)
                ),
            ]
        }
        state = check_health(initial, files, now, limit=args.limit)
        report = render(
            state, {path: entry for path, (_, entry) in files.items()}, limit=args.limit
        )
        publish_report(os.environ["GITHUB_REPOSITORY"], report)
        if state != initial:
            save_state(
                STATE_BRANCH,
                state,
                parent,
                f"Health check {now.date().isoformat()}",
            )
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"Catalog health check failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
