"""Validate catalog contributions and build reproducible publication artifacts."""

lazy import argparse
lazy import gzip
lazy import hashlib
lazy import io
lazy import ipaddress
lazy import json
lazy import re
lazy import socket
lazy import subprocess
lazy import sys
lazy import time
lazy from collections.abc import Callable, Iterable
lazy from dataclasses import dataclass, field
lazy from datetime import UTC, datetime
lazy from email.utils import parsedate_to_datetime
lazy from http import HTTPStatus
lazy from http.client import HTTPMessage
lazy from pathlib import Path
lazy from typing import IO, Any, NamedTuple, override
lazy from urllib.error import HTTPError
lazy from urllib.parse import SplitResult, parse_qs, urlencode, urlsplit
lazy from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen

lazy from PIL import Image

lazy from schema.contract import (
    ART_FIELDS,
    ASPECT_RATIOS,
    ASPECT_TOLERANCE,
    ENTRY_FOLDERS,
    IDENTITY_FIELDS,
    POSTER_FIELDS,
    PRESET_DIR,
    PRESET_ID_PATTERN,
    SCHEMA_VERSION,
    YOUTUBE_ID_PATTERN,
    ArtField,
    Entry,
    Identified,
    Identity,
    art_source,
    canonical_art_url,
    check_catalog_art_url,
    dump_catalog,
    dump_presets,
    entry_fields,
    entry_identities,
    entry_repo_path,
    has_unsafe_url_characters,
    season_posters,
    validate_entries,
    validate_entry,
    validate_header,
)
lazy from scripts.catalog_stats import dashboard, statistics_json, summarize
lazy from scripts.github import git

ROOT = Path(__file__).resolve().parents[1]

MIN_RESOLUTIONS = frozendict({"poster": (1000, 1500), "background": (1280, 720)})
#: How a contribution review names each artwork field.
ART_LABELS: frozendict[ArtField, str] = frozendict(
    {
        "poster_url": "Poster",
        "poster_url_individual": "Individual poster",
        "poster_url_matte": "Matte poster",
        "poster_url_overlay": "Overlay poster",
        "background_url": "Background",
    }
)
MAX_PROBE_BYTES = 256 * 1024
_IMAGE_TYPES = frozenset({"image/jpeg", "image/jpg", "image/png"})
#: The bytes the files of each format artwork may have start with.
_IMAGE_SIGNATURES = frozendict({"JPEG": b"\xff\xd8\xff", "PNG": b"\x89PNG\r\n\x1a\n"})
_NOT_AN_IMAGE = "Artwork response is not a JPEG or PNG image"
#: The largest image a preset keeps in the repository.
MAX_PRESET_IMAGE_BYTES = 5 * 1024 * 1024
#: An image file in a preset's folder, as the ``overturedb`` art source links it.
PRESET_IMAGE_FILE = re.compile(rf"{PRESET_ID_PATTERN.pattern}\.(?:jpg|png)")
#: The art sources a preset may link to; ``overturedb`` serves its own images.
PRESET_ART_SOURCES = {"tmdb", "tpdb", "fanart", "tvdb", "mediux", "overturedb"}
#: Where the images in ``data/presets/`` are published.
_PRESET_IMAGES = "https://autogitr.github.io/OvertureDB/presets/"


def new_entry(media_type: str, title: str, **fields: object) -> Entry:
    """Return a valid entry with every field set; *fields* fills the known ones."""
    values: dict[str, object] = {
        name: list[object]() if name == "seasons" else None
        for name in entry_fields(media_type)
    }
    return validate_entry(
        {**values, "media_type": media_type, "title": title, **fields}
    )


def has_media(entry: Entry) -> bool:
    """Whether *entry* gives artwork, an OvertureDB theme or that there is none."""
    return bool(
        art_urls([entry]) or entry["youtube_id_overturedb"] or entry.get("no_theme")
    )


def merge_entry(existing: Entry, incoming: Entry, *, overwrite: bool = False) -> Entry:
    """Return *existing* with what *incoming* adds, or with *overwrite*, replaces.

    Identifiers and the year are only ever filled. Artwork and the OvertureDB
    theme are filled, or replaced with *overwrite*; a theme and "no theme" take
    each other's place. The imported ThemerrDB theme is kept, and an OvertureDB
    theme equal to it is not taken, so every entry keeps a second theme to fall
    back to.

    Raises:
        ValueError: When an identifier conflicts with the entry's.
    """
    updated: dict[str, object] = {**existing}
    for name in IDENTITY_FIELDS:
        if (value := incoming.get(name)) is None:
            continue
        if (current := existing.get(name)) not in {None, value}:
            raise ValueError(
                f"Conflicting `{name}`: existing=`{current}`, incoming=`{value}`"
            )
        updated[name] = value
    if updated.get("year") is None and (year := incoming.get("year")) is not None:
        updated["year"] = year
    for name in ART_FIELDS:
        if (url := incoming.get(name)) and (overwrite or not existing.get(name)):
            updated[name] = url
    if existing["media_type"] == "show":
        held, given = season_posters(existing), season_posters(incoming)
        posters = held | given if overwrite else given | held
        updated["seasons"] = [
            {"season_num": number, "poster_url": posters[number]}
            for number in sorted(posters)
        ]
    if overwrite or not existing["youtube_id_overturedb"]:
        if theme := incoming["youtube_id_overturedb"]:
            updated.pop("no_theme", None)
            if theme != existing["youtube_id_themerrdb"]:
                updated["youtube_id_overturedb"] = theme
        elif incoming.get("no_theme"):
            updated.update(youtube_id_overturedb=None, no_theme=True)
    return validate_entry(updated)


def entry_path(entry: Identified, data_dir: Path) -> Path:
    """Return where an entry's file belongs: named after its preferred identifier.

    Raises:
        ValueError: When the entry has no identifier to name it after.
    """
    return data_dir.parent / entry_repo_path(entry)


def entry_json(entry: Entry) -> str:
    """Return the text an entry file holds."""
    return json.dumps(entry, indent=2, ensure_ascii=False) + "\n"


@dataclass(slots=True)
class EntryIndex:
    """The catalog's entries by file, and the file each identity belongs to."""

    entries: dict[Path, Entry] = field(default_factory=dict[Path, Entry])
    _paths: dict[Identity, Path] = field(default_factory=dict[Identity, Path])

    @classmethod
    def load(cls, root: Path) -> EntryIndex:
        """Index every entry of the catalog under *root*."""
        index = cls()
        for path, entry in entry_files(root):
            index.put(path, entry)
        return index

    def find(self, entry: Identified) -> Path | None:
        """Return the file of the entry *entry* shares an identity with.

        Raises:
            ValueError: When its identities belong to different files.
        """
        matches = {
            path
            for identity in entry_identities(entry)
            if (path := self._paths.get(identity)) is not None
        }
        if len(matches) > 1:
            names = sorted(path.name for path in matches)
            raise ValueError(f"Conflicting existing files matched for entry: {names}")
        return next(iter(matches), None)

    def put(self, path: Path, entry: Entry) -> None:
        """Record *entry* as the content of *path*, under each of its identities."""
        self.entries[path] = entry
        for identity in entry_identities(entry):
            self._paths[identity] = path

    def remove(self, path: Path) -> None:
        """Remove the entry at *path* and release each of its identities."""
        for identity in entry_identities(self.entries.pop(path)):
            self._paths.pop(identity, None)

    def update(self, path: Path, entry: Entry) -> Path:
        """Replace the entry at *path*, moving it to the file it is now named after.

        Raises:
            ValueError: When another entry already has that file.
        """
        target = entry_path(entry, path.parent.parent)
        if target != path:
            if target in self.entries:
                raise ValueError(f"{target.name} already exists")
            for identity in entry_identities(self.entries.pop(path)):
                self._paths.pop(identity, None)
        self.put(target, entry)
        return target


def entry_files(root: Path = ROOT) -> list[tuple[Path, Entry]]:
    """Return every entry file of the catalog with its validated entry."""
    if not (root / "data").is_dir():
        raise ValueError("Data directory does not exist")
    paths = sorted(
        path
        for folder in ENTRY_FOLDERS.values()
        for path in (root / "data" / folder).rglob("*.json")
    )
    resolved_data = root.resolve() / "data"
    for path in paths:
        if path.is_symlink() or not path.resolve().is_relative_to(resolved_data):
            raise ValueError(f"Catalog entry must be a regular local file: {path}")
    entries = validate_entries([json.loads(path.read_text()) for path in paths])
    files = list(zip(paths, entries, strict=True))
    for path, entry in files:
        validate_entry_path(path, entry, root)
    return files


def preset_repo_path(preset_id: str) -> str:
    """Return the repository path of a preset's file: ``data/presets/decades.json``."""
    return f"{PRESET_DIR}/{preset_id}.json"


def preset_image_url(preset_id: str, name: str) -> str:
    """Return the published link of an image in a preset's folder."""
    return f"{_PRESET_IMAGES}{preset_id}/{name}"


def preset_image_path(url: str) -> str | None:
    """Return the repository path of a preset image link, or None for other art."""
    if not url.startswith(_PRESET_IMAGES):
        return None
    return f"{PRESET_DIR}/{url.removeprefix(_PRESET_IMAGES)}"


class PresetArt(NamedTuple):
    """One artwork link of a preset."""

    #: Where in the preset the link sits.
    where: str
    #: Poster or background.
    kind: str
    url: str


def preset_art(preset: dict[str, Any]) -> list[PresetArt]:
    """Return each artwork link of a preset."""
    return [
        PresetArt(f"collections.{index}.art.{slot}.url", slot, art[slot]["url"])
        for index, collection in enumerate(preset.get("collections", []))
        if (art := collection.get("art"))
        for slot in ("poster", "background")
        if art.get(slot)
    ]


def preset_provider_art(preset: dict[str, Any]) -> list[tuple[str, str]]:
    """Return each link of a preset to art another source serves, with its kind."""
    return [
        (kind, url)
        for _, kind, url in preset_art(preset)
        if art_source(url) != "overturedb"
    ]


def check_preset_art(preset: dict[str, Any]) -> None:
    """Require a preset's art to be the canonical links of preset art sources.

    Raises:
        ValueError: Naming the first link that is not.
    """
    for path, _, url in preset_art(preset):
        if art_source(url) not in PRESET_ART_SOURCES:
            raise ValueError(
                f"Link {path} to TMDB, TPDb, fanart.tv, TVDB or Mediux, "
                "or attach the image."
            )
        if (canonical := canonical_art_url(url)) != url:
            raise ValueError(f"Link {path} by its canonical form {canonical}")
        image = preset_image_path(url)
        own = f"{PRESET_DIR}/{preset['preset']['id']}/"
        if image is not None and not image.startswith(own):
            raise ValueError(f"Link {path} to one of the preset's own images")


def preset_files(root: Path = ROOT) -> list[tuple[Path, dict[str, Any]]]:
    """Return every preset file with its preset, sorted by ID.

    Overture's models say what a preset may hold; here each links only preset
    art. Each preset's folder holds exactly the images it links, and each is a
    JPEG or PNG of the right shape.
    """
    folder = root / PRESET_DIR
    if not folder.is_dir():
        return []
    resolved = folder.resolve()
    files: list[tuple[Path, dict[str, Any]]] = []
    linked: set[str] = set()
    for path in sorted(folder.rglob("*")):
        if path.is_symlink() or not path.resolve().is_relative_to(resolved):
            raise ValueError(f"Preset file must be a regular local file: {path}")
    for path in sorted(folder.glob("*.json")):
        preset = json.loads(path.read_text())
        expected = root / preset_repo_path(preset["preset"]["id"])
        if path.resolve() != expected.resolve():
            raise ValueError(
                f"{path.name} must be {preset_repo_path(preset['preset']['id'])}"
            )
        check_preset_art(preset)
        for _, kind, url in preset_art(preset):
            if (image := preset_image_path(url)) is None:
                continue
            preset_image_problem(root / image, kind)
            linked.add(image)
        files.append((path, preset))
    for path in sorted(folder.rglob("*")):
        relative = path.relative_to(root).as_posix()
        if path.is_file() and path.suffix != ".json" and relative not in linked:
            raise ValueError(f"No preset links {relative}")
        if path.is_file() and path.parent != folder and path.suffix == ".json":
            raise ValueError(f"Preset files sit directly in {PRESET_DIR}: {relative}")
    return files


def preset_image_problem(path: Path, kind: str) -> None:
    """Require a preset image to be a JPEG or PNG of *kind*'s shape and size.

    Raises:
        ValueError: Naming the image and what is wrong with it.
    """
    if not path.is_file():
        raise ValueError(f"Preset image is missing: {path.name}")
    if not PRESET_IMAGE_FILE.fullmatch(path.name):
        raise ValueError(f"Name preset images in lowercase words: {path.name}")
    data = path.read_bytes()
    if len(data) > MAX_PRESET_IMAGE_BYTES:
        raise ValueError(f"{path.name} is larger than 5 MB")
    image_format = "PNG" if path.suffix == ".png" else "JPEG"
    size = image_size(data, image_format)
    if size is None:
        raise ValueError(f"{path.name} is not a {image_format} image")
    if problem := aspect_problem(kind, *size) or resolution_warning(kind, *size):
        raise ValueError(f"{path.name}: {problem}")


def validate_entry_path(path: Path, entry: Entry, root: Path) -> None:
    """Check that an entry file is where ``entry_path`` puts it."""
    expected = entry_path(entry, root / "data")
    if path.resolve() != expected.resolve():
        folder = expected.parent.name
        raise ValueError(f"{path.name} must be data/{folder}/{expected.name}")


def planned_file_changes(
    original: dict[Path, Entry],
    planned: dict[Path, Entry],
    root: Path,
) -> tuple[dict[str, str], list[str]]:
    """Validate the whole plan and return (additions, deletions) relative to *root*."""
    validate_entries(list(planned.values()))
    for path, entry in planned.items():
        validate_entry_path(path, entry, root)
    additions = {
        path.relative_to(root).as_posix(): entry_json(entry)
        for path, entry in sorted(planned.items())
        if entry != original.get(path)
    }
    deletions = sorted(
        path.relative_to(root).as_posix() for path in original.keys() - planned.keys()
    )
    return additions, deletions


def art_fields(entry: Entry) -> list[tuple[str, str]]:
    """Return each artwork URL of *entry* with its kind: poster or background."""
    fields = [
        *(("poster", entry.get(field)) for field in POSTER_FIELDS),
        ("background", entry["background_url"]),
        *(("poster", season["poster_url"]) for season in entry.get("seasons", [])),
    ]
    return [(kind, url) for kind, url in fields if url is not None]


def art_urls(entries: Iterable[Entry]) -> set[str]:
    """Return every art link of *entries*."""
    return {url for entry in entries for _, url in art_fields(entry)}


def image_size(data: bytes, *formats: str) -> tuple[int, int] | None:
    """Return the (width, height) of an image whose header *data* holds.

    None for data of none of the *formats*, or cut off within its header.
    """
    try:
        with Image.open(io.BytesIO(data), formats=formats) as image:
            return image.size
    except OSError, Image.DecompressionBombError:
        return None


def aspect_problem(kind: str, width: int, height: int) -> str | None:
    """Describe how artwork breaks the 1% rule for its *kind*, or return None."""
    target = ASPECT_RATIOS[kind]
    ratio = width / height if height else 0.0
    if abs(ratio - target) / target <= ASPECT_TOLERANCE:
        return None
    return f"{width}x{height} has ratio {ratio:.3f}, outside 1% of {target:.3f}"


def resolution_warning(kind: str, width: int, height: int) -> str | None:
    """Describe artwork below the recommended resolution for its *kind*, or None."""
    min_width, min_height = MIN_RESOLUTIONS[kind]
    if width >= min_width and height >= min_height:
        return None
    return f"{width}x{height} is below the recommended {min_width}x{min_height}"


class TransientError(Exception):
    """A check could not finish now and may succeed when tried again."""


#: How a YouTube watch page states the video's length, in its player response.
_LENGTH_SECONDS = re.compile(rb'"lengthSeconds":"(\d+)"')
#: More than a watch page holds, so a runaway response cannot exhaust memory.
_WATCH_PAGE_LIMIT = 8 * 1024 * 1024


def _youtube(url: str) -> bytes:
    """Read a fixed YouTube URL, telling a lasting refusal from a passing one."""
    # Callers pass fixed HTTPS YouTube URLs; only the validated video ID varies.
    request = Request(url, headers={"User-Agent": "OvertureDB"})  # ruff: ignore[suspicious-url-open-usage] -- fixed HTTPS host
    try:
        with urlopen(request, timeout=20) as response:  # ruff: ignore[suspicious-url-open-usage] -- fixed HTTPS host
            page: bytes = response.read(_WATCH_PAGE_LIMIT)
            return page
    except HTTPError as exc:
        exc.close()
        if exc.code in {401, 403, 404}:
            raise
        raise TransientError(f"YouTube answered HTTP {exc.code}") from exc
    except OSError as exc:
        raise TransientError(str(exc)) from exc


def extract_youtube_id(value: object) -> str | None:
    """Extract an 11-character YouTube video ID from a URL or raw ID string."""
    if not value or not isinstance(value, str):
        return None

    cleaned = value.strip()
    if YOUTUBE_ID_PATTERN.fullmatch(cleaned):
        return cleaned

    try:
        parsed = urlsplit(cleaned)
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


def watch_url(youtube_id: str) -> str:
    """Return the address of a video's page."""
    return f"https://www.youtube.com/watch?{urlencode({'v': youtube_id})}"


#: What `theme_problem` says of a video that plays on YouTube alone.
NOT_EMBEDDABLE = "not embeddable"


def theme_problem(youtube_id: str) -> str | None:
    """Ask YouTube's keyless oEmbed endpoint whether a video is still available."""
    try:
        _youtube(
            "https://www.youtube.com/oembed?"
            + urlencode({"format": "json", "url": watch_url(youtube_id)})
        )
    except HTTPError as exc:
        if exc.code == HTTPStatus.NOT_FOUND:
            return "removed"
        return NOT_EMBEDDABLE if exc.code == HTTPStatus.UNAUTHORIZED else "private"
    return None


def theme_seconds(youtube_id: str) -> int | None:
    """Read how long a video is from its YouTube watch page, or None if unknown.

    YouTube often shows a cloud server a sign-in page instead of the video.
    """
    try:
        page = _youtube(watch_url(youtube_id))
    except HTTPError, TransientError:
        return None
    match = _LENGTH_SECONDS.search(page)
    return int(match.group(1)) if match else None


def public_https_destination(
    url: str,
    *,
    allowed_hosts: set[str] | frozenset[str] | None = None,
) -> SplitResult:
    """Return *url* split, once it is public HTTPS resolving only to public addresses.

    Raises:
        ValueError: The URL is malformed, not public HTTPS on an allowed host, or
            resolves to a private address.
    """
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError as exc:
        raise ValueError("URL is malformed") from exc
    host_allowed = allowed_hosts is None or parsed.hostname in allowed_hosts
    https = parsed.scheme == "https" and parsed.hostname is not None
    credentials = parsed.username is not None or parsed.password is not None
    if (
        not https
        or port not in {None, 443}
        or not host_allowed
        or credentials
        or has_unsafe_url_characters(url)
    ):
        raise ValueError(
            "URL must use public HTTPS on an allowed host without credentials"
        )
    addresses = socket.getaddrinfo(parsed.hostname, 443, type=socket.SOCK_STREAM)
    if not addresses or any(
        not ipaddress.ip_address(row[4][0]).is_global for row in addresses
    ):
        raise ValueError("URL host does not resolve exclusively to public addresses")
    return parsed


def check_art_destination(url: str) -> None:
    """Require catalog artwork whose host resolves only to public addresses."""
    check_catalog_art_url(url)
    public_https_destination(url)


class CheckedRedirects(HTTPRedirectHandler):
    """Follow at most three redirects, each only to a destination *check* accepts."""

    max_redirections = 3

    def __init__(self, check: Callable[[str], object]) -> None:
        """Use *check*, which raises a ValueError for a destination it refuses."""
        self._check = check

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
        self._check(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def parse_retry_after(header: str | None, default: float = 2.0) -> float:
    """Return the seconds a ``Retry-After`` header asks to wait, at least 0.5."""
    if not header:
        return default
    try:
        return max(0.5, float(header))
    except ValueError:
        pass
    try:
        dt = parsedate_to_datetime(header)
        return max(0.5, (dt - datetime.now(UTC)).total_seconds())
    except ValueError, TypeError, OverflowError:
        return default


def check_art_url(url: str, *, max_retries: int = 5) -> tuple[int, int] | None:
    """Check that *url* serves a JPEG or PNG and return its (width, height).

    The size is None when the header is not within MAX_PROBE_BYTES. The bytes
    alone tell the format: ThePosterDB serves some PNGs as JPEG and the reverse.
    """
    check_art_destination(url)
    # HTTPS and host validated above; CheckedRedirects validates each redirect.
    request = Request(  # ruff: ignore[suspicious-url-open-usage]
        url,
        headers={"Range": f"bytes=0-{MAX_PROBE_BYTES - 1}", "User-Agent": "OvertureDB"},
    )
    opener = build_opener(CheckedRedirects(check_art_destination))
    attempt = 0
    while True:
        try:
            with opener.open(request, timeout=20) as response:
                content_type = response.headers.get_content_type()
                if content_type not in _IMAGE_TYPES:
                    raise ValueError(_NOT_AN_IMAGE)
                data = b""
                size = None
                while len(data) < MAX_PROBE_BYTES and (chunk := response.read(16384)):
                    data += chunk
                    if size := image_size(data, *_IMAGE_SIGNATURES):
                        break
            break
        except HTTPError as exc:
            exc.close()
            if exc.code == HTTPStatus.TOO_MANY_REQUESTS and attempt < max_retries - 1:
                delay = parse_retry_after(
                    exc.headers.get("Retry-After"), default=2.0**attempt
                )
                time.sleep(min(delay, 60.0))
                attempt += 1
                continue
            raise

    if size is None and not (
        data.startswith(tuple(_IMAGE_SIGNATURES.values()))
        and len(data) >= MAX_PROBE_BYTES
    ):
        raise ValueError(_NOT_AN_IMAGE)
    return size


#: The contract schemas published beside the catalog.
CATALOG_SCHEMAS = ("entry.schema.json", "catalog.schema.json")


def _directory(title: str, files: dict[str, bytes], *links: str) -> dict[str, bytes]:
    """Return *files* with their checksums and a page linking them and *links*."""
    checksums = "".join(
        f"{hashlib.sha256(data).hexdigest()}  {name}\n" for name, data in files.items()
    )
    linked = [
        *(name for name in files if not name.startswith(("licenses/", "presets/"))),
        "SHA256SUMS",
        *links,
    ]
    page = (
        f'<!doctype html><html lang="en"><meta charset="utf-8"><title>{title}</title>'
        f"<h1>{title}</h1><ul>"
        + "".join(f'<li><a href="{href}">{href}</a></li>' for href in linked)
        + "</ul></html>\n"
    )
    return {**files, "SHA256SUMS": checksums.encode(), "index.html": page.encode()}


def build(output: Path, *, root: Path = ROOT, revision: str, generated_at: str) -> None:
    """Write the published catalog of the entries under *root* to *output*."""
    entries = sorted(
        (entry for _, entry in entry_files(root)),
        key=lambda entry: (
            entry["media_type"],
            entry["title"],
            entry["tmdb_id"] or 0,
            entry.get("tvdb_id") or 0,
            entry.get("imdb_id") or "",
        ),
    )
    header = validate_header(
        {
            "schema_version": SCHEMA_VERSION,
            "generated_at": generated_at,
            "source_revision": revision,
            "third_party_notices": "THIRD_PARTY_NOTICES.md",
        }
    )
    notices = {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted((root / "licenses").rglob("*"))
        if path.is_file()
    }
    if "licenses/THIRD_PARTY_NOTICES.md" not in notices:
        raise ValueError("Third-party notices are required for publication")
    notices["THIRD_PARTY_NOTICES.md"] = notices["licenses/THIRD_PARTY_NOTICES.md"]
    content = dump_catalog(header, entries)
    version = f"v{SCHEMA_VERSION}"
    bundle = _directory(
        f"OvertureDB {version}",
        {
            "catalog.jsonl": content,
            "catalog.jsonl.gz": gzip.compress(content, mtime=0),
            **{
                f"schema/{name}": (root / "schema" / name).read_bytes()
                for name in CATALOG_SCHEMAS
            },
            **notices,
        },
        "../",
    )
    groups = summarize(entries)
    statistics = statistics_json(groups, revision=revision, generated_at=generated_at)
    site = _directory(
        "OvertureDB",
        {
            "presets.json": dump_presets(
                {"generated_at": generated_at, "source_revision": revision},
                [preset for _, preset in preset_files(root)],
            ),
            "stats.json": (
                json.dumps(statistics, sort_keys=True, indent=2) + "\n"
            ).encode(),
            **{
                f"stats-{theme}.svg": dashboard(
                    groups,
                    revision=revision,
                    generated_at=generated_at,
                    dark=theme == "dark",
                ).encode()
                for theme in ("light", "dark")
            },
            **{
                f"presets/{path.relative_to(root / PRESET_DIR).as_posix()}": (
                    path.read_bytes()
                )
                for path in sorted((root / PRESET_DIR).glob("*/*"))
                if path.is_file()
            },
            **notices,
        },
        f"{version}/",
    )
    for name, data in (site | {f"{version}/{n}": d for n, d in bundle.items()}).items():
        target = output / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)


def validate_command(entry_paths: list[Path] | None, *, check_urls: bool) -> None:
    """Validate the catalog, or only *entry_paths*, and its art links with *check_urls*.

    Raises:
        ValueError: An entry is invalid, or a path is not a catalog entry.
    """
    if entry_paths:
        root = ROOT.resolve()
        paths = [path.resolve() for path in entry_paths]
        for path in paths:
            if (
                not path.is_file()
                or not path.is_relative_to(root / "data")
                or path.suffix != ".json"
            ):
                raise ValueError("Contribution must be an existing catalog entry")
        entries = validate_entries([json.loads(path.read_text()) for path in paths])
        for path, entry in zip(paths, entries, strict=True):
            validate_entry_path(path, entry, root)
        presets = []
    else:
        entries = [entry for _, entry in entry_files()]
        presets = [preset for _, preset in preset_files()]
    if check_urls:
        for url in sorted(
            art_urls(entries)
            | {url for preset in presets for _, url in preset_provider_art(preset)}
        ):
            check_art_url(url)


def build_command(output: Path) -> None:
    """Build the published catalog of this checkout's commit into *output*.

    Raises:
        ValueError: The checkout has changes the commit does not hold.
    """
    if git("status", "--porcelain", "--untracked-files=all"):
        raise ValueError(
            "Build from a clean checkout so source_revision identifies "
            "the complete source"
        )
    revision = git("rev-parse", "HEAD")
    timestamp = git("show", "-s", "--format=%ct", "HEAD")
    generated_at = datetime.fromtimestamp(int(timestamp), UTC).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    build(output, revision=revision, generated_at=generated_at)


def main() -> int:
    """Run the catalog command the arguments name, returning its exit status."""
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    validate = commands.add_parser("validate")
    validate.add_argument("--check-urls", action="store_true")
    validate.add_argument(
        "--entry", type=Path, nargs="+", help="Validate only these catalog entries"
    )
    publish = commands.add_parser("build")
    publish.add_argument("--output", type=Path, default=ROOT / "public")
    args = parser.parse_args()
    try:
        if args.command == "validate":
            validate_command(args.entry, check_urls=args.check_urls)
        else:
            build_command(args.output)
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"Catalog validation failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
