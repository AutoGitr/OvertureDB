"""Validate catalog contributions and build reproducible publication artifacts."""

lazy import argparse
lazy import gzip
lazy import hashlib
lazy import ipaddress
lazy import json
lazy import re
lazy import shutil
lazy import socket
lazy import struct
lazy import subprocess
lazy import sys
lazy import time
lazy from collections.abc import Iterable
lazy from dataclasses import dataclass, field
lazy from datetime import UTC, datetime
lazy from email.utils import parsedate_to_datetime
lazy from http import HTTPStatus
lazy from http.client import HTTPMessage
lazy from pathlib import Path
lazy from typing import IO, Any, override
lazy from urllib.error import HTTPError
lazy from urllib.parse import SplitResult, parse_qs, urlencode, urlsplit
lazy from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen

lazy from schema.contract import (
    ASPECT_RATIOS,
    ASPECT_TOLERANCE,
    ENTRY_FOLDERS,
    IDENTITY_FIELDS,
    IMDB_ID_PATTERN,
    POSTER_FIELDS,
    PRESET_DIR,
    PRESET_ID_PATTERN,
    SCHEMA_VERSION,
    YOUTUBE_ID_PATTERN,
    ArtField,
    Entry,
    Identified,
    Identifiers,
    Identity,
    art_source,
    check_catalog_art_url,
    dump_catalog,
    dump_presets,
    entry_fields,
    entry_identities,
    entry_repo_path,
    has_unsafe_url_characters,
    preset_art_urls,
    preset_image_path,
    preset_repo_path,
    validate_entries,
    validate_entry,
    validate_header,
    validate_preset,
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
#: The largest image a preset keeps in the repository.
MAX_PRESET_IMAGE_BYTES = 5 * 1024 * 1024
#: An image file in a preset's folder, as the ``overturedb`` art source links it.
PRESET_IMAGE_FILE = re.compile(rf"{PRESET_ID_PATTERN.pattern}\.(?:jpg|png)")
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
#: The bytes of a PNG up to the end of its width and height.
_PNG_HEADER_LENGTH = 24
#: The byte every JPEG marker starts with.
_JPEG_MARKER = 0xFF
#: JPEG markers without a length: TEM, the restarts and start of image.
_JPEG_STANDALONE = {0x01, *range(0xD0, 0xD9)}
#: JPEG start-of-frame markers, which carry the dimensions.
_JPEG_SOF = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE}


#: The repository path of a canonically named entry file.
_FILE_ID_VALUES = frozendict(
    {
        "tmdb_id": "[0-9]+",
        "tvdb_id": "[0-9]+",
        "imdb_id": IMDB_ID_PATTERN.pattern.strip("^$"),
    }
)
ENTRY_FILE = re.compile(
    rf"data/(?:{'|'.join(ENTRY_FOLDERS.values())})/(?:"
    + "|".join(
        f"{name.removesuffix('_id')}-{value}" for name, value in _FILE_ID_VALUES.items()
    )
    + r")\.json"
)


def new_entry(media_type: str, title: str, **fields: object) -> Entry:
    """Return a valid entry with every field set; *fields* fills the known ones."""
    values: dict[str, object] = {
        name: list[object]() if name == "seasons" else None
        for name in entry_fields(media_type)
    }
    return validate_entry(
        {**values, "media_type": media_type, "title": title, **fields}
    )


def merge_ids(entry: dict[str, object], ids: Identifiers) -> list[str]:
    """Add the identifiers *entry* lacks from *ids*; return what was added.

    Raises:
        ValueError: When *ids* gives an identifier the entry holds another
            value for, since the two then describe different titles.
    """
    added: list[str] = []
    for name in IDENTITY_FIELDS:
        value = ids.get(name)
        if value is None:
            continue
        current = entry.get(name)
        if current is None:
            entry[name] = value
            added.append(f"added {name}={value}")
        elif current != value:
            raise ValueError(
                f"Conflicting {name}: existing={current}, incoming={value}"
            )
    return added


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


def preset_files(root: Path = ROOT) -> list[tuple[Path, dict[str, Any]]]:
    """Return every preset file with its validated preset, sorted by ID.

    Each preset's folder holds exactly the images it links, and each is a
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
        preset = validate_preset(json.loads(path.read_text()), published=True)
        expected = root / preset_repo_path(preset["preset"]["id"])
        if path.resolve() != expected.resolve():
            raise ValueError(
                f"{path.name} must be {preset_repo_path(preset['preset']['id'])}"
            )
        for where, url in preset_art_urls(preset):
            if (image := preset_image_path(url)) is None:
                continue
            kind = "poster" if ".poster." in where else "background"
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
    signature = _PNG_SIGNATURE if path.suffix == ".png" else b"\xff\xd8\xff"
    size = image_size(data) if data.startswith(signature) else None
    if size is None:
        raise ValueError(f"{path.name} is not a {path.suffix[1:].upper()} image")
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


def preset_provider_urls(presets: list[dict[str, Any]]) -> set[str]:
    """Return the art links of presets that another source serves."""
    return {
        url
        for preset in presets
        for _, url in preset_art_urls(preset)
        if art_source(url) != "overturedb"
    }


def image_size(data: bytes) -> tuple[int, int] | None:
    """Return the (width, height) a PNG or JPEG header declares, if it is complete."""
    if data.startswith(_PNG_SIGNATURE):
        if len(data) >= _PNG_HEADER_LENGTH and data[12:16] == b"IHDR":
            width, height = struct.unpack(">II", data[16:_PNG_HEADER_LENGTH])
            return (width, height) if width and height else None
        return None
    if not data.startswith(b"\xff\xd8"):
        return None
    offset = 2
    while offset + 9 <= len(data):
        if data[offset] != _JPEG_MARKER:
            return None
        marker = data[offset + 1]
        if marker == _JPEG_MARKER:
            offset += 1
        elif marker in _JPEG_STANDALONE:
            offset += 2
        elif marker in {0xD9, 0xDA}:
            return None
        elif marker in _JPEG_SOF:
            height, width = struct.unpack(">HH", data[offset + 5 : offset + 9])
            return (width, height) if width and height else None
        else:
            length = int.from_bytes(data[offset + 2 : offset + 4])
            if length <= 1:
                return None
            offset += 2 + length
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


def _watch_url(youtube_id: str) -> str:
    return f"https://www.youtube.com/watch?{urlencode({'v': youtube_id})}"


def theme_problem(youtube_id: str) -> str | None:
    """Ask YouTube's keyless oEmbed endpoint whether a video is still available."""
    try:
        _youtube(
            "https://www.youtube.com/oembed?"
            + urlencode({"format": "json", "url": _watch_url(youtube_id)})
        )
    except HTTPError as exc:
        return (
            "removed"
            if exc.code == HTTPStatus.NOT_FOUND
            else "private or not embeddable"
        )
    return None


def theme_seconds(youtube_id: str) -> int:
    """Read how long a video is from its YouTube watch page.

    Raises:
        TransientError: When YouTube did not answer or did not say.
    """
    if match := _LENGTH_SECONDS.search(_youtube(_watch_url(youtube_id))):
        return int(match.group(1))
    raise TransientError("YouTube did not say how long the video is")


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


class ArtRedirectHandler(HTTPRedirectHandler):
    """Follow an art link's redirects only to public HTTPS destinations."""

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
        check_art_destination(newurl)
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

    The size is None when the header is not within MAX_PROBE_BYTES.
    """
    check_art_destination(url)
    # HTTPS and host validated above; ArtRedirectHandler validates each redirect.
    request = Request(  # ruff: ignore[suspicious-url-open-usage]
        url,
        headers={"Range": f"bytes=0-{MAX_PROBE_BYTES - 1}", "User-Agent": "OvertureDB"},
    )
    opener = build_opener(ArtRedirectHandler())
    attempt = 0
    while True:
        try:
            with opener.open(request, timeout=20) as response:
                content_type = response.headers.get_content_type()
                data = b""
                size = None
                while len(data) < MAX_PROBE_BYTES and (chunk := response.read(16384)):
                    data += chunk
                    if size := image_size(data):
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

    if not (
        (
            content_type in {"image/jpeg", "image/jpg"}
            and data.startswith(b"\xff\xd8\xff")
        )
        or (content_type == "image/png" and data.startswith(_PNG_SIGNATURE))
    ) or (size is None and len(data) < MAX_PROBE_BYTES):
        raise ValueError("Artwork response is not a JPEG or PNG image")
    return size


#: The catalog contract schemas published in each versioned directory.
CATALOG_SCHEMAS = (
    "entry.schema.json",
    "catalog.schema.json",
)
#: The contract schemas published at the catalog root.
PUBLISHED_SCHEMAS = (
    *CATALOG_SCHEMAS,
    "preset.schema.json",
    "preset-vocabulary.json",
)


def _write_bundle(
    destination: Path,
    files: dict[str, bytes],
    *,
    schemas: tuple[str, ...],
    links: list[str],
    title: str,
    root: Path,
    notices: Path,
) -> None:
    """Write bundle files, hashes, notices, schemas and index into *destination*."""
    destination.mkdir(parents=True, exist_ok=True)
    for name, data in files.items():
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    (destination / "SHA256SUMS").write_text(
        "".join(
            f"{hashlib.sha256(data).hexdigest()}  {name}\n"
            for name, data in files.items()
        ),
        newline="\n",
    )
    shutil.copyfile(notices, destination / notices.name)
    shutil.copytree(root / "licenses", destination / "licenses", dirs_exist_ok=True)
    (destination / "schema").mkdir(exist_ok=True)
    for name in schemas:
        shutil.copyfile(root / "schema" / name, destination / "schema" / name)
    (destination / "index.html").write_text(
        f'<!doctype html><html lang="en"><meta charset="utf-8"><title>{title}</title>'
        f"<h1>{title}</h1><ul>"
        + "".join(f'<li><a href="{href}">{href}</a></li>' for href in links)
        + "</ul></html>\n",
        newline="\n",
    )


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
    notices = root / "licenses" / "THIRD_PARTY_NOTICES.md"
    if not notices.is_file():
        raise ValueError("Third-party notices are required for publication")
    content = dump_catalog(header, entries)
    catalog_artifacts = {
        "catalog.jsonl": content,
        "catalog.jsonl.gz": gzip.compress(content, mtime=0),
    }
    presets = [preset for _, preset in preset_files(root)]
    artifacts: dict[str, bytes] = {
        **catalog_artifacts,
        "presets.json": dump_presets(
            {"generated_at": generated_at, "source_revision": revision}, presets
        ),
    }
    groups = summarize(entries)
    artifacts["stats.json"] = (
        json.dumps(
            statistics_json(groups, revision=revision, generated_at=generated_at),
            sort_keys=True,
            indent=2,
        )
        + "\n"
    ).encode("utf-8")
    for theme in ("light", "dark"):
        artifacts[f"stats-{theme}.svg"] = dashboard(
            groups, revision=revision, generated_at=generated_at, dark=theme == "dark"
        ).encode("utf-8")
    preset_images = {
        f"presets/{path.relative_to(root / PRESET_DIR).as_posix()}": path.read_bytes()
        for path in sorted((root / PRESET_DIR).glob("*/*"))
        if path.is_file()
    }
    version_dir = f"v{SCHEMA_VERSION}"
    published = {**artifacts, **preset_images}
    _write_bundle(
        output,
        published,
        schemas=PUBLISHED_SCHEMAS,
        links=[
            *artifacts,
            "SHA256SUMS",
            *(f"schema/{name}" for name in PUBLISHED_SCHEMAS),
            notices.name,
            f"{version_dir}/",
        ],
        title="OvertureDB",
        root=root,
        notices=notices,
    )
    _write_bundle(
        output / version_dir,
        catalog_artifacts,
        schemas=CATALOG_SCHEMAS,
        links=[
            *catalog_artifacts,
            "SHA256SUMS",
            *(f"schema/{name}" for name in CATALOG_SCHEMAS),
            notices.name,
            "../",
        ],
        title=f"OvertureDB {version_dir}",
        root=root,
        notices=notices,
    )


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
        for url in sorted(art_urls(entries) | preset_provider_urls(presets)):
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
