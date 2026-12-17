"""Issue contribution automation. Untrusted input is data, never shell code."""

lazy import hashlib
lazy import json
lazy import os
lazy import re
lazy import tempfile
lazy import time
lazy from dataclasses import dataclass
lazy from http.client import HTTPMessage
lazy from pathlib import Path
lazy from typing import IO, Any, override
lazy from urllib.request import HTTPRedirectHandler, Request, build_opener
lazy from zipfile import BadZipFile

lazy from schema.contract import (
    ENTRY_FOLDERS,
    IDENTITY_FIELDS,
    Entry,
    art_source,
    preset_art_urls,
    preset_requires,
    theme_length_problem,
)
lazy from scripts import github, publication
lazy from scripts.catalog import (
    ROOT,
    TransientError,
    art_fields,
    art_urls,
    aspect_problem,
    check_art_url,
    public_https_destination,
    resolution_warning,
    theme_problem,
    theme_seconds,
)
lazy from scripts.contribution import (
    NoChangesError,
    parse_issue_form,
    process_contribution,
)
lazy from scripts.import_bulk_export import (
    CHANGE_KINDS,
    EFFECTS,
    OUTCOME_LABELS,
    OUTCOMES,
    import_bulk_export,
)
lazy from scripts.preset_contribution import process_preset

KINDS = frozenset({"movie", "show", "collection", "bulk", "preset"})
#: The kind label each contribution form's title starts with. GitHub leaves a
#: form's label off the issue when the repository lacks it.
TITLE_KINDS = {
    "[Movie]:": "movie",
    "[Show]:": "show",
    "[Collection]:": "collection",
    "[Bulk]:": "bulk",
    "[Preset]:": "preset",
}
MARKER = "<!-- overturedb-preview -->"
FINGERPRINT_RE = re.compile(r"<!-- fingerprint: ([0-9a-f]{64}) -->")
ATTACHMENT = re.compile(
    r"https://github\.com/(?:user-attachments/(?:assets/[\w-]+|files/\d+/[\w.~%-]+)"
    r"|[\w.-]+/[\w.-]+/files/\d+/[\w.~%-]+)(?=$|[\s)<>])"
)
ATTACHMENT_HOSTS = {
    "github.com",
    "objects.githubusercontent.com",
    "user-images.githubusercontent.com",
    "github-production-user-asset-6210df.s3.amazonaws.com",
}
#: The most errors a comment lists one by one.
_MAX_LISTED_ERRORS = 50
#: The largest preview, which leaves room in a comment for what surrounds it.
_MAX_PREVIEW_BYTES = 55_000
MAX_ARCHIVE_BYTES = 10 * 1024 * 1024


@dataclass(slots=True, frozen=True)
class Plan:
    """What approving a contribution issue would commit, and its preview."""

    kind: str
    headline: str
    commit_body: str
    preview_body: str
    fingerprint: str
    additions: dict[str, str | bytes]
    deletions: list[str]
    is_modification: bool = False


def issue_labels(issue: dict[str, Any]) -> set[str]:
    """Return the names of the issue's labels."""
    return {label["name"] for label in issue["labels"]}


def contribution_kind(issue: dict[str, Any]) -> str:
    """Return the kind of contribution the issue is, from its labels.

    Raises:
        ValueError: The issue is not one open issue of a single kind.
    """
    labels = issue_labels(issue)
    kinds = labels & KINDS
    if issue["state"] != "open" or "pull_request" in issue or len(kinds) != 1:
        raise ValueError(
            "Use one open movie, show, collection, bulk or preset contribution issue."
        )
    return next(iter(kinds))


def with_kind_label(repo: str, issue: dict[str, Any]) -> dict[str, Any]:
    """Return *issue* carrying the kind label its form's title names."""
    if issue_labels(issue) & KINDS:
        return issue
    title = issue.get("title") or ""
    kind = next((k for p, k in TITLE_KINDS.items() if title.startswith(p)), None)
    if kind is None:
        return issue
    labels = github.api(
        f"repos/{repo}/issues/{issue['number']}/labels", {"labels": [kind]}
    )
    return {**issue, "labels": labels}


def parse_command(body: str) -> tuple[str, str] | None:
    """Return the bot command a comment gives and its reason, if it gives one."""
    match = re.fullmatch(
        r"@OvertureDB-bot (approve|reject)(?:[ \t]+([^\r\n]+))?", body.strip()
    )
    if not match or (match[1] == "approve" and match[2]):
        return None
    command: str = match[1]
    reason: str | None = match[2]
    return command, (reason or "").strip()


def _permission(repo: str, actor: str) -> str:
    answer = github.api(f"repos/{repo}/collaborators/{actor}/permission")
    permission: str = answer["permission"]
    return permission


def can_write(repo: str, actor: str) -> bool:
    """Return whether *actor* may write to *repo*."""
    return _permission(repo, actor) in {"admin", "maintain", "write"}


def is_admin(repo: str, actor: str) -> bool:
    """Return whether *actor* administers *repo*."""
    return _permission(repo, actor) == "admin"


class AttachmentRedirectHandler(HTTPRedirectHandler):
    """Follow an attachment's redirects only to GitHub's attachment hosts."""

    max_redirections = 3

    @override
    def redirect_request(
        self,
        req: Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: HTTPMessage,
        newurl: str,
    ) -> Request | None:
        public_https_destination(newurl, allowed_hosts=ATTACHMENT_HOSTS)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def download_attachment(url: str, limit: int) -> bytes:
    """Read a GitHub-hosted issue attachment of at most *limit* bytes."""
    if not ATTACHMENT.fullmatch(url):
        raise ValueError("Attach the file to the issue so GitHub hosts it.")
    public_https_destination(url, allowed_hosts={"github.com"})
    # HTTPS and host validated above; redirects undergo the same validation.
    request = Request(url, headers={"User-Agent": "OvertureDB"})  # ruff: ignore[suspicious-url-open-usage]
    opener = build_opener(AttachmentRedirectHandler())
    deadline = time.monotonic() + 60
    data = bytearray()
    with opener.open(request, timeout=20) as response:
        while chunk := response.read(65536):
            data += chunk
            if len(data) > limit or time.monotonic() > deadline:
                raise ValueError(
                    f"Attachment exceeds the {limit // (1024 * 1024) or 1} MB "
                    "or 60 second download limit."
                )
    return bytes(data)


def download_archive(body: str, target: Path) -> None:
    """Download the one selections ZIP attached to *body* to *target*.

    Raises:
        ValueError: *body* does not attach exactly one.
    """
    urls = set(ATTACHMENT.findall(body))
    if len(urls) != 1:
        raise ValueError("Attach exactly one GitHub-hosted selections ZIP.")
    target.write_bytes(download_attachment(urls.pop(), MAX_ARCHIVE_BYTES))


def fenced(value: str, language: str = "text") -> str:
    """Return *value* in a Markdown code fence longer than any backtick run in it."""
    fence = "`" * max(
        3, max((len(m[0]) + 1 for m in re.finditer(r"`+", value)), default=3)
    )
    return f"{fence}{language}\n{value}\n{fence}"


def check_submission(entry: Entry, previous: Entry | None) -> list[str]:
    """Reject what Catalog Health would report, and return its warnings.

    All artwork must be reachable. New artwork must follow the 1% rule and is
    warned about below the recommended resolution, and a new theme must play
    and last 20 seconds to 10 minutes.
    """
    warnings: list[str] = []
    existing: set[str] = art_urls([previous]) if previous else set()
    for art_kind, url in sorted(set(art_fields(entry))):
        size = check_art_url(url)
        if url in existing or size is None:
            continue
        if problem := aspect_problem(art_kind, *size):
            raise ValueError(
                f"The {art_kind} {url} is {problem}. "
                "See the 1% rule in the selection guidelines: https://autogitr.github.io/Overture/overturedb/contributing/selection-guidelines"
            )
        if warning := resolution_warning(art_kind, *size):
            warnings.append(f"The {art_kind} {url} is {warning}.")
    theme = entry["youtube_id_overturedb"]
    if theme and theme != (previous and previous["youtube_id_overturedb"]):
        try:
            if problem := theme_problem(theme):
                raise ValueError(f"The theme {theme} is {problem} on YouTube.")
            if problem := theme_length_problem(theme_seconds(theme)):
                raise ValueError(f"The theme {theme} is {problem}.")
        except TransientError as exc:
            raise ValueError(
                f"YouTube could not confirm the theme {theme} ({exc}). "
                "Edit the issue to check again."
            ) from exc
    return warnings


def _digest(value: object) -> str:
    return hashlib.sha256(
        json.dumps(
            value, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode("utf-8")
    ).hexdigest()


def _flat_fields(entry: Entry) -> dict[str, object]:
    flat: dict[str, object] = {
        key: value for key, value in entry.items() if key != "seasons"
    }
    for season in entry.get("seasons", []):
        flat[f"seasons/{season['season_num']}"] = season
    return flat


def _entry_changes(before: Entry | None, after: Entry | None) -> dict[str, Any]:
    if before is None:
        return {"created": after}
    if after is None:
        return {"removed": before}
    old, new = _flat_fields(before), _flat_fields(after)
    return {
        "identities": {field: before.get(field) for field in IDENTITY_FIELDS},
        "fields": {
            key: [old.get(key), new.get(key)]
            for key in sorted(old.keys() | new.keys())
            if old.get(key) != new.get(key)
        },
    }


def _evaluate_single(issue: dict[str, Any], root: Path) -> Plan:
    parsed = parse_issue_form(issue["body"] or "", sorted(issue_labels(issue)))
    result = process_contribution(parsed, root)
    warnings = (
        check_submission(result["entry"], result["previous"]) if result["entry"] else []
    )
    if result["removed"]:
        action = "Remove"
        subject = result["previous"]
    else:
        action = "Update" if result["previous"] is not None else "Add"
        subject = result["entry"]
    year = f" ({subject['year']})" if subject.get("year") else ""
    headline = (
        f"{action} {parsed.media_type}: {subject['title']}{year} (#{issue['number']})"
    )
    sections: list[str] = []
    if warnings:
        sections.append(
            "\n".join(
                [
                    "> [!WARNING]",
                    (
                        "> Below the recommended resolution. Approve only if "
                        "nothing better exists; see the selection guidelines: "
                        "https://autogitr.github.io/Overture/overturedb/contributing/selection-guidelines"
                    ),
                    *(f"> - {warning}" for warning in warnings),
                ]
            )
        )
    if reason := result.get("modification_reason"):
        sections.append(f"**Reason:** {reason}")
    if comparison := result.get("media_comparison"):
        sections.append(comparison)
    sections.append(fenced(result["diff"].rstrip("\n"), "diff"))
    fingerprint = _digest(
        {
            "kind": parsed.media_type,
            "title": issue["title"],
            "body": issue["body"] or "",
            "changes": _entry_changes(result["previous"], result["entry"]),
        }
    )
    return Plan(
        kind=parsed.media_type,
        headline=headline,
        commit_body=f"Closes #{issue['number']}",
        preview_body="\n\n".join(sections),
        fingerprint=fingerprint,
        additions=result["additions"],
        deletions=result["deletions"],
        is_modification=bool(result.get("is_modification")),
    )


def _format_conflict_message(message: str) -> str:
    match = re.match(r"^Conflicting (\w+): existing=([^,]+), incoming=(.+)$", message)
    if match:
        field, existing, incoming = match.groups()
        return f"Conflicting `{field}`: existing=`{existing}`, incoming=`{incoming}`"
    return message


def format_bulk_errors(errors: list[str]) -> str:
    """Return a bulk contribution's validation errors as a comment."""
    count = len(errors)
    s = "s" if count != 1 else ""
    lines = [
        f"Bulk validation failed with {count} error{s}:",
        "",
    ]
    for err in errors[:_MAX_LISTED_ERRORS]:
        if ": " in err:
            name, _, message = err.partition(": ")
            lines.append(f"- `{name}`: {_format_conflict_message(message)}")
        else:
            lines.append(f"- {err}")
    if count > _MAX_LISTED_ERRORS:
        lines.append(f"\n- ... and {count - _MAX_LISTED_ERRORS} more errors")
    lines.append(
        "\nPlease fix or remove these entries from your export archive "
        "and update the issue attachment."
    )
    return "\n".join(lines)


def _format_error(message: str, *, max_chars: int = 5000) -> str:
    text = message.strip()
    if len(text) <= max_chars:
        return text
    truncated = text[:max_chars]
    last_nl = truncated.rfind("\n")
    if last_nl > max_chars // 2:
        truncated = truncated[:last_nl]
    return f"{truncated}\n\n... (error message truncated)"


def _table(header: list[str], rows: list[list[str]]) -> list[str]:
    return [
        f"| {' | '.join(header)} |",
        f"| {' | '.join(':---' if i == 0 else '---:' for i in range(len(header)))} |",
        *(f"| {' | '.join(row)} |" for row in rows),
    ]


def format_bulk_summary(result: dict[str, Any]) -> str:
    """The bulk preview's summary: what it may replace, then two tables.

    Entries are counted by outcome and media type, and changes by kind and how
    they land, each with totals.
    """
    entries: dict[str, dict[str, int]] = result["entries"]
    changes: dict[str, dict[str, int]] = result["changes"]
    types = tuple(ENTRY_FOLDERS)
    notice = (
        "> [!IMPORTANT]\n"
        "> Opened by an admin: this contribution replaces the art, season posters "
        "and OvertureDB themes entries hold. Check **Overwritten** below."
        if result["overwrite"]
        else "This contribution adds new entries and fills only what existing "
        "entries lack."
    )
    outcome_rows = [
        [
            f"**{OUTCOME_LABELS[outcome]}**",
            *(f"{entries[outcome].get(t, 0):,}" for t in types),
            f"{sum(entries[outcome].values()):,}",
        ]
        for outcome in OUTCOMES
    ]
    outcome_rows.append(
        [
            "**Total in export**",
            *(f"{sum(c.get(t, 0) for c in entries.values()):,}" for t in types),
            f"{result['total_incoming']:,}",
        ]
    )
    effect_labels = {
        "added": "In new entries",
        "filled": "Filled",
        "replaced": "Replaced",
    }
    change_rows = [
        [
            kind.capitalize(),
            *(f"{changes[kind].get(e, 0):,}" for e in EFFECTS),
            f"{sum(changes[kind].values()):,}",
        ]
        for kind in CHANGE_KINDS
        if kind in changes
    ]
    change_rows.append(
        [
            "**Total**",
            *(f"{sum(c.get(e, 0) for c in changes.values()):,}" for e in EFFECTS),
            f"{sum(sum(c.values()) for c in changes.values()):,}",
        ]
    )
    folders = [folder.capitalize() for folder in ENTRY_FOLDERS.values()]
    return "\n".join(
        [
            notice,
            "",
            *_table(["Entries", *folders, "Total"], outcome_rows),
            "",
            *_table(
                ["Changes", *(effect_labels[e] for e in EFFECTS), "Total"], change_rows
            ),
        ]
    )


def _evaluate_bulk(issue: dict[str, Any], root: Path, *, overwrite: bool) -> Plan:
    with tempfile.TemporaryDirectory() as directory:
        archive = Path(directory) / "selections.zip"
        download_archive(issue["body"] or "", archive)
        archive_hash = hashlib.sha256(archive.read_bytes()).hexdigest()
        result = import_bulk_export(
            overture_dir=root, archive_path=archive, overwrite=overwrite
        )
    if result["errors"]:
        raise ValueError(format_bulk_errors(result["errors"]))
    if not result["additions"]:
        raise NoChangesError("All submitted values already exist.")
    counts = {
        outcome: sum(by_type.values()) for outcome, by_type in result["entries"].items()
    }
    headline = (
        f"Bulk contribution: {counts['new']} added, {counts['updated']} updated"
        + (f", {counts['overwritten']} overwritten" if counts["overwritten"] else "")
        + f" (#{issue['number']})"
    )
    summary = format_bulk_summary(result)
    preview_body = f"{summary}\n\n{result['review_markdown']}".strip()
    fingerprint = _digest(
        {
            "kind": "bulk",
            "title": issue["title"],
            "body": issue["body"] or "",
            "archive": archive_hash,
            "overwrite": overwrite,
            "additions": result["additions"],
            "deletions": result["deletions"],
        }
    )
    return Plan(
        kind="bulk",
        headline=headline,
        commit_body=f"Closes #{issue['number']}",
        preview_body=preview_body,
        fingerprint=fingerprint,
        additions=result["additions"],
        deletions=result["deletions"],
        is_modification=counts["overwritten"] > 0,
    )


def _preset_summary(preset: dict[str, Any], attached: dict[str, str]) -> str:
    """The preset preview: what it adds, what it needs, and its images."""
    metadata = preset["preset"]
    title, category = metadata["title"], metadata["category"]
    rows = [
        *(
            [
                f"**{group['name']}**",
                f"Set by {group['generator']['dimension'].replace('_', ' ')}"
                if group.get("generator")
                else "Group",
                ", ".join(group["generator"]["media_types"])
                if group.get("generator")
                else "",
            ]
            for group in preset.get("groups", [])
        ),
        *(
            [
                collection["title"],
                f"Collection in {collection['collection_group']}"
                if collection.get("collection_group")
                else "Collection",
                ", ".join(collection["criteria"]),
            ]
            for collection in preset.get("collections", [])
        ),
    ]
    requires = ", ".join(preset_requires(preset)) or "nothing beyond a library"
    images = [
        f"![{path}]({attached.get(url, url)})" for path, url in preset_art_urls(preset)
    ]
    return "\n".join(
        [
            f"**{title}** ({category}): {metadata['description']}",
            "",
            *_table(["Adds", "Kind", "Media types"], rows),
            "",
            f"**Needs:** {requires}",
            *(["", *images] if images else []),
        ]
    )


def _evaluate_preset(issue: dict[str, Any], root: Path) -> Plan:
    result = process_preset(issue["body"] or "", root, download_attachment)
    preset = result.preset
    for path, url in [] if result.removed else preset_art_urls(preset):
        if art_source(url) == "overturedb":
            continue
        kind = "poster" if ".poster." in path else "background"
        if (size := check_art_url(url)) and (problem := aspect_problem(kind, *size)):
            raise ValueError(f"The {kind} {url} is {problem}.")
    if result.removed:
        action = "Remove"
    else:
        action = "Update" if result.is_modification else "Add"
    sections = [
        *([f"**Reason:** {result.reason}"] if result.reason else []),
        *(
            ["**Removes:** " + ", ".join(f"`{name}`" for name in result.deletions)]
            if result.removed
            else []
        ),
        _preset_summary(preset, result.attached),
        *(
            []
            if result.removed
            else [fenced(json.dumps(preset, indent=2, ensure_ascii=False), "json")]
        ),
    ]
    fingerprint = _digest(
        {
            "kind": "preset",
            "title": issue["title"],
            "body": issue["body"] or "",
            "additions": {
                name: hashlib.sha256(
                    data if isinstance(data, bytes) else data.encode()
                ).hexdigest()
                for name, data in result.additions.items()
            },
            "deletions": result.deletions,
        }
    )
    return Plan(
        kind="preset",
        headline=f"{action} preset: {preset['preset']['title']} (#{issue['number']})",
        commit_body=f"Closes #{issue['number']}",
        preview_body="\n\n".join(sections),
        fingerprint=fingerprint,
        additions=result.additions,
        deletions=result.deletions,
        is_modification=result.is_modification,
    )


def evaluate_issue(repo: str, issue: dict[str, Any], root: Path) -> Plan:
    """Plan an issue's contribution; an admin's bulk contribution may overwrite."""
    kind = contribution_kind(issue)
    if kind == "bulk":
        plan = _evaluate_bulk(
            issue, root, overwrite=is_admin(repo, issue["user"]["login"])
        )
    elif kind == "preset":
        plan = _evaluate_preset(issue, root)
    else:
        plan = _evaluate_single(issue, root)
    if len(plan.preview_body.encode("utf-8")) > _MAX_PREVIEW_BYTES:
        raise ValueError(
            "The complete preview is too large for one comment. "
            "Split the contribution into smaller issues or archives."
        )
    return plan


def find_preview_comment(repo: str, number: int) -> dict[str, Any] | None:
    """Return the bot's preview comment on the issue, if any."""
    comments = github.pages(f"repos/{repo}/issues/{number}/comments?per_page=100")
    return next(
        (
            c
            for c in comments
            if c.get("user", {}).get("login") == github.BOT_LOGIN
            and (c.get("body") or "").startswith(MARKER)
        ),
        None,
    )


def upsert_comment(repo: str, number: int, body: str) -> dict[str, Any]:
    """Write the bot's comment on the issue, editing its preview if there is one."""
    existing = find_preview_comment(repo, number)
    if existing and existing["body"] == body:
        return existing
    return github.api(
        f"repos/{repo}/issues/comments/{existing['id']}"
        if existing
        else f"repos/{repo}/issues/{number}/comments",
        {"body": body},
        method="PATCH" if existing else "POST",
    )


def sync_edit_label(repo: str, issue: dict[str, Any], *, is_modification: bool) -> None:
    """Label the issue an edit exactly when it modifies an existing entry."""
    labels = issue_labels(issue)
    number = issue["number"]
    if is_modification and "edit" not in labels:
        github.api(f"repos/{repo}/issues/{number}/labels", {"labels": ["edit"]})
    elif not is_modification and "edit" in labels:
        github.api(f"repos/{repo}/issues/{number}/labels/edit", method="DELETE")


def _commands_footer() -> str:
    return (ROOT / ".github" / "bot_commands.md").read_text(encoding="utf-8").strip()


def preview_issue(
    repo: str, issue: dict[str, Any], root: Path, *, notice: str = ""
) -> None:
    """Comment what approving the issue would commit, or what it needs first."""
    number = issue["number"]
    try:
        plan = evaluate_issue(repo, issue, root)
    except NoChangesError as exc:
        sync_edit_label(repo, issue, is_modification=False)
        upsert_comment(repo, number, f"{MARKER}\n**Already satisfied**\n\n{exc}")
        return
    except (ValueError, OSError, BadZipFile) as exc:
        upsert_comment(
            repo, number, f"{MARKER}\n**Needs attention**\n\n{_format_error(str(exc))}"
        )
        return

    post_preview(repo, issue, plan, notice=notice)


def post_preview(
    repo: str, issue: dict[str, Any], plan: Plan, *, notice: str = ""
) -> None:
    """Comment *plan* as the issue's preview, with *notice* above it."""
    sync_edit_label(repo, issue, is_modification=plan.is_modification)
    parts = [f"{MARKER}\n<!-- fingerprint: {plan.fingerprint} -->"]
    if notice:
        parts.append(notice)
    parts += [plan.preview_body, _commands_footer()]
    upsert_comment(repo, issue["number"], "\n\n".join(parts))


def approved_plan(
    repo: str, issue: dict[str, Any], comment: dict[str, Any], root: Path
) -> Plan | None:
    """Return the plan an approval commits, once its preview is current.

    An issue its approval leaves unchanged is closed, and one that needs
    attention is commented on; both return None.
    """
    number = issue["number"]
    existing = find_preview_comment(repo, number)
    match = FINGERPRINT_RE.search(existing["body"]) if existing else None
    recorded_fp = match[1] if match else None
    try:
        plan = evaluate_issue(repo, issue, root)
    except NoChangesError as exc:
        if not approval_is_current(repo, issue, comment):
            return None
        upsert_comment(repo, number, f"{MARKER}\n**Already satisfied**\n\n{exc}")
        github.api(
            f"repos/{repo}/issues/{number}",
            {"state": "closed", "state_reason": "completed"},
            method="PATCH",
        )
        return None
    except (ValueError, OSError, BadZipFile) as exc:
        upsert_comment(
            repo, number, f"{MARKER}\n**Needs attention**\n\n{_format_error(str(exc))}"
        )
        return None

    if (
        existing is None
        or existing["updated_at"] >= comment["created_at"]
        or recorded_fp != plan.fingerprint
    ):
        post_preview(
            repo,
            issue,
            plan,
            notice=(
                "> [!NOTE]\n"
                "> The issue or target entry changed since the previous preview. "
                "Review the updated preview below and comment "
                "`@OvertureDB-bot approve` again."
            ),
        )
        return None

    if not approval_is_current(repo, issue, comment):
        return None
    return plan


def approve_issue(
    repo: str, issue: dict[str, Any], comment: dict[str, Any], root: Path
) -> None:
    """Commit the issue's approved plan to ``main`` and close the issue.

    Raises:
        RuntimeError: Validation or publication did not complete.
        OSError: Validation or publication did not complete.
    """
    plan: Plan | None = None

    def prepare(candidate: Path) -> publication.Commit | None:
        nonlocal plan
        plan = approved_plan(repo, issue, comment, candidate)
        if plan is None:
            return None
        return plan.headline, plan.commit_body, plan.additions, plan.deletions

    number = issue["number"]
    try:
        commit_sha = publication.publish(
            repo, root, prepare, lambda: approval_is_current(repo, issue, comment)
        )
    except RuntimeError, OSError:
        upsert_comment(
            repo,
            number,
            f"{MARKER}\n**Checks or commit need attention**\n\n"
            "Validation or publication did not complete. "
            "Check the workflow log and `main` "
            "before retrying. If `main` moved, comment `@OvertureDB-bot approve` "
            "again to refresh the preview against the latest catalog.",
        )
        raise
    if commit_sha is None or plan is None:
        return
    commit_ref = f"[`{commit_sha[:7]}`](https://github.com/{repo}/commit/{commit_sha})"
    upsert_comment(
        repo,
        number,
        f"{MARKER}\n**Merged** in {commit_ref}\n\n{plan.preview_body}",
    )
    github.api(
        f"repos/{repo}/issues/{number}",
        {"state": "closed", "state_reason": "completed"},
        method="PATCH",
    )


def reject_issue(repo: str, issue: dict[str, Any], reason: str) -> None:
    """Close the issue as rejected, giving *reason* when there is one."""
    number = issue["number"]
    body = f"{MARKER}\n**Rejected**" + (f"\n\n**Reason:** {reason}" if reason else "")
    upsert_comment(repo, number, body)
    github.api(
        f"repos/{repo}/issues/{number}",
        {"state": "closed", "state_reason": "not_planned"},
        method="PATCH",
    )


def approval_is_current(
    repo: str, issue: dict[str, Any], comment: dict[str, Any]
) -> bool:
    """Recheck editable approval and issue data after potentially slow validation."""
    live = github.api(f"repos/{repo}/issues/{issue['number']}")
    if (
        live["state"] != "open"
        or any(live.get(key) != issue.get(key) for key in ("title", "body"))
        or issue_labels(live) & KINDS != issue_labels(issue) & KINDS
    ):
        return False
    current = github.api(f"repos/{repo}/issues/comments/{comment['id']}")
    return bool(
        current.get("body") == comment.get("body")
        and current.get("updated_at") == comment.get("updated_at")
        and current["user"]["login"] == comment["user"]["login"]
        and can_write(repo, current["user"]["login"])
    )


def main() -> None:
    """Answer the GitHub event the workflow runs for.

    Raises:
        ValueError: The workflow does not run on ``main``.
    """
    if os.environ.get("GITHUB_REF") != "refs/heads/main":
        raise ValueError("Contribution automation must run on main")
    repo = os.environ["GITHUB_REPOSITORY"]
    event_name = os.environ["GITHUB_EVENT_NAME"]
    event: dict[str, Any] = json.loads(
        Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8")
    )
    if event_name == "workflow_dispatch":
        raw_issue = os.environ.get("INPUT_ISSUE", "").strip()
        if not raw_issue:
            return
        issue = github.api(f"repos/{repo}/issues/{int(raw_issue)}")
        if issue["state"] == "open" and "pull_request" not in issue:
            issue = with_kind_label(repo, issue)
            preview_issue(repo, issue, ROOT)
        return

    number = int(event["issue"]["number"])
    issue = github.api(f"repos/{repo}/issues/{number}")
    if issue["state"] != "open" or "pull_request" in issue:
        return
    issue = with_kind_label(repo, issue)
    if not (issue_labels(issue) & KINDS):
        return

    if event_name == "issues":
        preview_issue(repo, issue, ROOT)
    elif event_name == "issue_comment":
        comment = event["comment"]
        command = parse_command(comment.get("body") or "")
        if not command or not can_write(repo, comment["user"]["login"]):
            return
        action, reason = command
        if action == "reject":
            reject_issue(repo, issue, reason)
        else:
            approve_issue(repo, issue, comment, ROOT)


if __name__ == "__main__":
    main()
