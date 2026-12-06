"""
Serve the HTML report and handle safe quarantine actions.

The API only moves files that are already listed as duplicates in
reports/duplicates.csv. It never deletes files.
"""

from __future__ import annotations

import argparse
import base64
import csv
import html
import json
import mimetypes
import os
import unicodedata
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from collections import Counter, defaultdict
from datetime import datetime
from functools import lru_cache
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PurePosixPath, PureWindowsPath
from sqlite3 import Error as SQLiteError
from urllib.parse import parse_qs, urlparse, urlencode

import yaml
from library_source import SourceFiles, change_source, list_folders, saved_source, scan_library, validate_folder
from scan_progress import ProgressStore, run_streaming
from report_user_state import MAX_REQUEST_BYTES, ReportUserState, StateConflict
from report_listening_store import LISTENING_DB, path_key as listening_path_key
from audio_identity import public_result, signature as identity_signature
from identity_service import run_audit as audit_identity_files, correction_copy
from identity_review import IdentityReviewStore, apply_review, artist_candidates, path_key as review_path_key
from report_rename import atomic_write, rename_file
import track_tag_editor
from identity_findings import IdentityFindingsStore, apply_findings
from identity_apply import apply_recognized
from report_preferences import ReportPreferences

from mutagen import File as MutagenFile

from media_enrichment import (
    EnrichmentError,
    TrackMetadata,
    save_cover,
    save_lyrics,
    search_covers,
    search_lyrics,
)

from generate_html_report import (
    ReportRow,
    artist_album_summary,
    build_payload,
    collect_genres_from_tracks,
    collect_years_from_tracks,
    cover_api_url,
    duration_seconds,
    embedded_cover,
    embedded_cover_bytes,
    first_tag,
    has_embedded_lyrics,
    lyrics_for_track_with_source,
    make_display_tag,
    music_file_size_tag,
    read_review_rows,
    read_display_media,
    render_html as render_report_html,
    tag_values,
    track_genres,
    track_metadata_tags,
)


ROOT = Path(__file__).resolve().parents[1]
REPORT_HTML = ROOT / "reports" / "library.html"
REPORT_CSV = ROOT / "reports" / "duplicates.csv"
REVIEW_CSV = ROOT / "reports" / "duplicates_needs_review.csv"
FILE_ACTIONS_CSV = ROOT / "reports" / "file_actions.csv"
TAG_ACTIONS_CSV = ROOT / "reports" / "tag_actions.csv"
AUDIO_IDENTITY_JSON = ROOT / "reports" / "audio_identity.json"
COVER_BACKUP_DIR = ROOT / "reports" / "cover_backups"
BEETS_CONFIG = ROOT / "beets-config.yaml"
WEB_BEETS_CONFIG = ROOT / "reports" / "beets-web-config.yaml"

AUDIO_EXTENSIONS = {
    ".flac",
    ".alac",
    ".wav",
    ".aiff",
    ".aif",
    ".mp3",
    ".m4a",
    ".aac",
    ".ogg",
    ".opus",
    ".wma",
}
MANAGED_LIBRARY_FOLDER = "Library"
# Keep the legacy folder excluded until existing libraries are migrated.
MANAGED_STORAGE_FOLDERS = {"quarantine", "duplicates", "trash", "corrected"}

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")

_REPORT_CACHE: dict[str, object] = {}
_AUDIO_PATH_CACHE: dict[tuple[tuple[tuple[int, int], tuple[int, int]], str], str | None] = {}
_STORAGE_METADATA_CACHE: dict[str, dict] = {}
_ENRICHMENT_CANDIDATES: dict[str, dict[str, object]] = {}
ENRICHMENT_CANDIDATE_TTL = 15 * 60
LIBRARY_ENV_VARS = ("MUSIC_LIBRARY_PATH", "MUSIC_LIBRARY_ROOT", "LIBRARY_PATH")
SOURCE_SETTINGS = ROOT / "reports" / "source.json"
SOURCE_ACTIONS_CSV = ROOT / "reports" / "source_actions.csv"
SOURCE_BACKUPS = ROOT / "reports" / "source_backups"
_SOURCE_OVERRIDE = ""
_MUTATION_LOCK = threading.RLock()
_SOURCE_PROGRESS = ProgressStore()
_IDENTITY_PROGRESS = ProgressStore()
_IDENTITY_CANCEL = {}


def norm_path(value: str) -> str:
    return str(PureWindowsPath(value)).replace("/", "\\").casefold()


def is_windows_like_path(value: str) -> bool:
    value = str(value or "")
    return "\\" in value or bool(re.match(r"^[A-Za-z]:", value))


def join_storage_path(base: str, folder: str) -> str:
    base = str(base or "")
    if base.startswith("/"):
        return f"{base.rstrip('/')}/{folder}"
    if is_windows_like_path(base):
        return str(PureWindowsPath(base) / folder)
    return str(Path(base) / folder)


def storage_root_path(library: str) -> str:
    """Return the parent storage root when the report points at its Library folder."""
    library = str(library or "")
    if library.startswith("/"):
        path = PurePosixPath(library.rstrip("/") or "/")
    elif is_windows_like_path(library):
        path = PureWindowsPath(library)
    else:
        path = Path(library)

    if path.name.casefold() == MANAGED_LIBRARY_FOLDER.casefold():
        return str(path.parent)
    return library


def split_configured_path_list(raw: str) -> list[str]:
    raw = str(raw or "").strip()
    if not raw:
        return []
    separator = ";" if ";" in raw else os.pathsep
    if separator == ":" and re.match(r"^[A-Za-z]:[\\/]", raw):
        return [raw]
    return [item for item in raw.split(separator) if item.strip()]


def configured_library_paths() -> list[Path]:
    if _SOURCE_OVERRIDE:
        return [Path(_SOURCE_OVERRIDE)]
    paths: list[Path] = []
    seen: set[str] = set()
    for env_name in LIBRARY_ENV_VARS:
        raw = os.environ.get(env_name, "")
        for item in split_configured_path_list(raw):
            value = item.strip().strip('"')
            if not value:
                continue
            key = norm_path(value)
            if key not in seen:
                paths.append(Path(value))
                seen.add(key)
    return paths


def path_is_dir(path: Path) -> bool:
    try:
        return path.exists() and path.is_dir()
    except OSError:
        return False


def report_cache_key() -> tuple[tuple[int, int], tuple[int, int]]:
    def file_key(path: Path) -> tuple[int, int]:
        try:
            stat = path.stat()
            return (stat.st_mtime_ns, stat.st_size)
        except OSError:
            return (0, 0)

    return (file_key(REPORT_HTML), file_key(REPORT_CSV))


def report_metadata() -> dict[str, object]:
    key = report_cache_key()
    if _REPORT_CACHE.get("key") == key:
        return _REPORT_CACHE["metadata"]  # type: ignore[return-value]

    paths: list[str] = []
    roots: list[Path] = []

    for row in read_duplicate_rows():
        for item_key in ("kept_file", "moved_file"):
            value = row.get(item_key, "")
            if value:
                paths.append(value)

    try:
        payload = read_payload()
        library = payload.get("library", {}) if isinstance(payload, dict) else {}
        roots.extend(configured_library_paths())
        library_root = library.get("path", "")
        if library_root:
            roots.append(Path(library_root))
        for track in library.get("tracks", []):
            value = track.get("path", "")
            if value:
                paths.append(value)
    except Exception:
        pass

    unique_paths: list[str] = []
    seen_paths: set[str] = set()
    by_norm: dict[str, str] = {}
    by_name: dict[str, list[str]] = {}
    by_stem: dict[str, list[str]] = {}

    for value in paths:
        key_norm = norm_path(value)
        if not key_norm or key_norm in seen_paths:
            continue
        unique_paths.append(value)
        seen_paths.add(key_norm)
        by_norm[key_norm] = value

        name = PureWindowsPath(value).name or Path(value).name
        by_name.setdefault(name.casefold(), []).append(value)
        by_stem.setdefault(normalize_audio_name(PureWindowsPath(name).stem), []).append(value)

    unique_roots: list[Path] = []
    seen_roots: set[str] = set()
    for root in roots:
        root_key = norm_path(str(root))
        if root_key not in seen_roots:
            unique_roots.append(root)
            seen_roots.add(root_key)

    metadata: dict[str, object] = {
        "paths": unique_paths,
        "path_set": set(seen_paths),
        "by_norm": by_norm,
        "by_name": by_name,
        "by_stem": by_stem,
        "roots": unique_roots,
    }
    _REPORT_CACHE.clear()
    _REPORT_CACHE.update({"key": key, "metadata": metadata})
    return metadata


def render_html(payload: dict) -> str:
    return render_report_html(apply_findings(payload,REPORT_HTML.parent/'identity_findings.json'))


def read_embedded_payload(report: Path) -> dict:
    text = report.read_text(encoding="utf-8")
    match = re.search(
        r'<script id="payload" type="application/json">(.*?)</script>',
        text,
        re.S,
    )
    if not match:
        raise RuntimeError("Embedded report payload was not found")
    return json.loads(html.unescape(match.group(1)))


def read_payload(report: Path | None = None) -> dict:
    return apply_findings(read_embedded_payload(report or REPORT_HTML), REPORT_HTML.parent / "identity_findings.json")


@lru_cache(maxsize=1)
def report_track_index(report: Path, mtime_ns: int, size: int) -> tuple[str, dict[Path, bool]]:
    library = read_embedded_payload(report).get("library", {})
    tracks = {Path(track["path"]): bool(track.get("has_cover"))
              for track in library.get("tracks", []) if track.get("path")}
    return library.get("path", ""), tracks


def current_report_track_index() -> tuple[str, dict[Path, bool]]:
    stamp = REPORT_HTML.stat()
    return report_track_index(REPORT_HTML, stamp.st_mtime_ns, stamp.st_size)


@lru_cache(maxsize=1)
def report_listening_tags(report: Path, mtime_ns: int, size: int) -> dict[str, tuple[str, str]]:
    tracks = read_embedded_payload(report).get("library", {}).get("tracks", [])
    return {
        listening_path_key(track["path"]): (
            " · ".join(tag_values(track, "title")),
            " · ".join(tag_values(track, "artist") or tag_values(track, "albumartist")),
        )
        for track in tracks if track.get("path")
    }


def current_report_listening_tags() -> dict[str, tuple[str, str]]:
    try:
        stamp = REPORT_HTML.stat()
        return report_listening_tags(REPORT_HTML, stamp.st_mtime_ns, stamp.st_size)
    except (OSError, RuntimeError, ValueError):
        return {}


def report_listening_summary(start: int, end: int) -> dict:
    return ReportUserState(REPORT_HTML.parent).listening_summary(start, end, current_report_listening_tags())


def report_library_path() -> str:
    try:
        root, _ = current_report_track_index()
    except Exception:
        return ""
    return str(root or "")


def library_path() -> str:
    configured = configured_library_paths()
    if configured:
        existing = next((path for path in configured if path_is_dir(path)), None)
        if existing is not None:
            return str(existing)
        raise RuntimeError(f"Configured library folder does not exist: {configured[0]}")

    library = report_library_path()
    if library:
        if path_is_dir(Path(library)):
            return library
        raise RuntimeError(
            "Report library folder does not exist. Set MUSIC_LIBRARY_PATH "
            f"to the mounted library path. Stored value: {library}"
        )
    raise RuntimeError("Report does not contain a library path")


def change_library_source(body: dict) -> dict:
    global _SOURCE_OVERRIDE
    if body.get("confirm") != "CHANGE_LIBRARY_SOURCE":
        raise RuntimeError("Смена источника и пересканирование требуют подтверждения.")
    progress = _SOURCE_PROGRESS.start(body["progress_id"]) if body.get("progress_id") else None
    files = SourceFiles(REPORT_HTML, REPORT_CSV, REVIEW_CSV, SOURCE_SETTINGS, SOURCE_ACTIONS_CSV, SOURCE_BACKUPS)
    try:
        result = change_source(str(body.get("path", "")), str(body.get("confirm", "")), files, run_command, report_library_path(), progress)
    except Exception as error:
        if progress:
            progress({"stage": "failed", "status": "failed", "error": str(error)})
        raise
    _SOURCE_OVERRIDE = result["path"]
    _REPORT_CACHE.clear()
    _AUDIO_PATH_CACHE.clear()
    _ENRICHMENT_CANDIDATES.clear()
    if progress:
        progress({"stage": "completed", "status": "completed", "processed": 1, "total": 1, "current": ""})
    return result


def quarantine_path(library: str) -> str:
    return join_storage_path(storage_root_path(library), "Quarantine")


def trash_path(library: str) -> str:
    return join_storage_path(storage_root_path(library), "Trash")


def storage_manager():
    from storage_files import ManagedStorage
    library = Path(library_path()).resolve()
    roots = {'quarantine': Path(quarantine_path(str(library))), 'trash': Path(trash_path(str(library)))}
    for root in roots.values():
        resolved = root.resolve()
        if resolved == library or resolved in library.parents:
            raise RuntimeError('Папка хранения не может совпадать с библиотекой или содержать её.')
    return ManagedStorage(roots, log=append_file_action)


def list_storage_files(storage: str) -> dict:
    return storage_manager().list(storage)


def storage_file_metadata(storage: str, relative: str) -> dict:
    plan, source, _, info = storage_manager()._plan({'storage': storage, 'file': relative, 'action': 'delete'})
    key = plan['plan_token']
    if key not in _STORAGE_METADATA_CACHE:
        track = track_payload_from_file(source) if source.suffix.lower() in AUDIO_EXTENSIONS else {'name': source.name, 'tags': [], 'duration': 0}
        if source.suffix.lower() in {'.wav', '.aif', '.aiff'}:
            try:
                audio = MutagenFile(source)
            except Exception:
                audio = None
            for tag_key, kind, label in [('TIT2','title','название'), ('TPE1','artist','исполнитель'), ('TALB','album','альбом')]:
                if audio is not None and audio.tags and tag_key in audio.tags and not any(tag.get('kind') == kind for tag in track['tags']):
                    track['tags'].append(make_display_tag(label, str(audio.tags[tag_key]), kind))
        track['cover_data_uri'] = ''
        track['cover_url'] = '/api/cover?' + urlencode({'storage': storage, 'file': relative, 'v': info.st_mtime_ns}) if track.get('has_cover') else ''
        if len(_STORAGE_METADATA_CACHE) >= 64:
            _STORAGE_METADATA_CACHE.pop(next(iter(_STORAGE_METADATA_CACHE)), None)
        _STORAGE_METADATA_CACHE[key] = track
    return {'ok': True, 'track': _STORAGE_METADATA_CACHE[key]}


def storage_operation(body: dict) -> dict:
    result = storage_manager().operation(body)
    if result.get('status') in {'moved', 'deleted'}:
        _AUDIO_PATH_CACHE.clear()
    return result


def managed_music_base(source: Path, library: Path) -> Path:
    """Return the folder whose structure should be preserved in storage folders."""
    library_folder = library / MANAGED_LIBRARY_FOLDER
    try:
        source.relative_to(library_folder)
        return library_folder
    except ValueError:
        return library


def managed_relative_path(source: Path, library: Path) -> Path:
    base = managed_music_base(source, library)
    try:
        return source.relative_to(base)
    except ValueError:
        try:
            return source.relative_to(library)
        except ValueError:
            return Path(source.name)


def content_roots_for_library(root: Path) -> list[Path]:
    library_folder = root / MANAGED_LIBRARY_FOLDER
    if library_folder.exists() and library_folder.is_dir():
        return [library_folder]
    return [root]


def path_inside(path: Path, root: Path) -> bool:
    path_text = str(path)
    root_text = str(root)
    if path_text.startswith("/") or root_text.startswith("/"):
        path_key = path_text.replace("\\", "/").rstrip("/").casefold()
        root_key = root_text.replace("\\", "/").rstrip("/").casefold()
        return path_key == root_key or path_key.startswith(root_key + "/")

    path_key = norm_path(path_text)
    root_key = norm_path(root_text).rstrip("\\")
    return path_key == root_key or path_key.startswith(root_key + "\\")


def is_managed_storage_path(path: Path, root: Path) -> bool:
    for folder in MANAGED_STORAGE_FOLDERS:
        storage_root = root / folder
        if path_inside(path, storage_root):
            return True
    return False


def current_duplicate_files() -> set[str]:
    if not REPORT_CSV.exists():
        return set()
    with REPORT_CSV.open("r", encoding="utf-8-sig", newline="") as f:
        paths: set[str] = set()
        for row in csv.DictReader(f):
            for key in ("kept_file", "moved_file"):
                value = row.get(key, "")
                if value:
                    paths.add(value)
        return paths


def read_review_report_rows() -> list[dict[str, str]]:
    if not REVIEW_CSV.exists():
        return []
    with REVIEW_CSV.open("r", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def current_review_files() -> set[str]:
    return {row.get("file", "") for row in read_review_report_rows() if row.get("file")}


def write_review_report_rows(rows: list[dict[str, str]]) -> None:
    REVIEW_CSV.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = ["review_group", "file", "reason", "quality", "artist", "title", "album", "track"]
    with REVIEW_CSV.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def read_duplicate_rows() -> list[dict[str, str]]:
    if not REPORT_CSV.exists():
        return []
    with REPORT_CSV.open("r", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def write_duplicate_rows(rows: list[dict[str, str]]) -> None:
    REPORT_CSV.parent.mkdir(parents=True, exist_ok=True)
    with REPORT_CSV.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=[
                "duplicate_group",
                "kept_file",
                "moved_file",
                "reason",
                "kept_quality",
                "moved_quality",
            ],
        )
        writer.writeheader()
        writer.writerows(rows)


def append_file_action(action: str, source: str, destination: str, status: str) -> None:
    FILE_ACTIONS_CSV.parent.mkdir(parents=True, exist_ok=True)
    exists = FILE_ACTIONS_CSV.exists()
    with FILE_ACTIONS_CSV.open("a", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=[
                "timestamp",
                "action",
                "source_file",
                "destination_file",
                "status",
            ],
        )
        if not exists:
            writer.writeheader()
        writer.writerow(
            {
                "timestamp": datetime.now().isoformat(timespec="seconds"),
                "action": action,
                "source_file": source,
                "destination_file": destination,
                "status": status,
            }
        )


def append_tag_action(source: str, destination: str, old_tags: dict[str, object], new_tags: dict[str, object], status: str) -> None:
    TAG_ACTIONS_CSV.parent.mkdir(parents=True, exist_ok=True)
    exists = TAG_ACTIONS_CSV.exists()
    with TAG_ACTIONS_CSV.open("a", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=["timestamp", "source_file", "destination_file", "old_tags_json", "new_tags_json", "status"])
        if not exists: writer.writeheader()
        writer.writerow({"timestamp": datetime.now().isoformat(timespec="seconds"), "source_file": source, "destination_file": destination, "old_tags_json": json.dumps(old_tags, ensure_ascii=False), "new_tags_json": json.dumps(new_tags, ensure_ascii=False), "status": status})


def safe_quarantine_path(original: Path, library: Path, quarantine: Path) -> Path:
    relative = managed_relative_path(original, library)
    destination = quarantine / relative
    if not destination.exists():
        return destination

    stem = destination.stem
    suffix = destination.suffix
    parent = destination.parent
    index = 1
    while True:
        candidate = parent / f"{stem}__duplicate_{index}{suffix}"
        if not candidate.exists():
            return candidate
        index += 1


def safe_storage_path(original: Path, library: Path, storage: Path, suffix_marker: str) -> Path:
    relative = managed_relative_path(original, library)
    destination = storage / relative
    if not destination.exists():
        return destination

    stem = destination.stem
    suffix = destination.suffix
    parent = destination.parent
    index = 1
    while True:
        candidate = parent / f"{stem}__{suffix_marker}_{index}{suffix}"
        if not candidate.exists():
            return candidate
        index += 1


def move_file_with_retry(source: Path, destination: Path, attempts: int = 6) -> None:
    """Move a file after giving browser audio streams time to release it on Windows."""
    for attempt in range(attempts):
        try:
            shutil.move(str(source), str(destination))
            return
        except OSError as exc:
            if getattr(exc, "winerror", None) != 32 or attempt == attempts - 1:
                raise
            time.sleep(0.2)


def update_report_without_scan(remaining_rows: list[dict[str, str]], moved_paths: set[str]) -> None:
    payload = read_payload()
    library = payload.get("library", {})
    tracks = [
        track
        for track in library.get("tracks", [])
        if norm_path(track.get("path", "")) not in moved_paths
    ]
    library["tracks"] = tracks
    library["total_files"] = len(tracks)
    library["audio_files"] = sum(
        1
        for track in tracks
        if "статус: не читается" not in " ".join(
            f"{tag.get('label', '')}: {tag.get('value', '')}"
            for tag in track.get("tags", [])
            if isinstance(tag, dict)
        ).lower()
    )

    formats: dict[str, int] = {}
    for track in tracks:
        for tag in track.get("tags", []):
            if isinstance(tag, dict) and tag.get("kind") == "format":
                fmt = str(tag.get("value", "")).upper()
                if fmt:
                    formats[fmt] = formats.get(fmt, 0) + 1
                break
    library["formats"] = dict(sorted(formats.items()))
    library["genres"] = collect_genres_from_tracks(tracks)
    library["years"] = collect_years_from_tracks(tracks)

    report_rows = [
        ReportRow(
            duplicate_group=row.get("duplicate_group", ""),
            kept_file=row.get("kept_file", ""),
            moved_file=row.get("moved_file", ""),
            reason=row.get("reason", ""),
            kept_quality=row.get("kept_quality", ""),
            moved_quality=row.get("moved_quality", ""),
        )
        for row in remaining_rows
    ]
    new_payload = build_payload(report_rows, library, read_review_rows(REVIEW_CSV))
    IdentityFindingsStore(REPORT_HTML.parent/'identity_findings.json').sync(new_payload,REPORT_HTML.parent/'identity_review.json')
    REPORT_HTML.write_text(render_html(new_payload), encoding="utf-8")
    _REPORT_CACHE.clear()
    _AUDIO_PATH_CACHE.clear()


def update_duplicate_reports_after_move(rows: list[dict[str, str]], moved_paths: set[str]) -> dict:
    references = defaultdict(list)
    for row in rows:
        references[(row["duplicate_group"], norm_path(row["kept_file"]))].append(row)

    remaining = []
    reload = False
    for (_, kept), candidates in references.items():
        survivors = [row for row in candidates if norm_path(row["moved_file"]) not in moved_paths]
        if kept not in moved_paths:
            remaining.extend(survivors)
        elif len(survivors) >= 2:
            # The scanner writes candidates in descending quality order.
            reference, *others = survivors
            remaining.extend(
                dict(row, kept_file=reference["moved_file"], kept_quality=reference["moved_quality"])
                for row in others
            )
            reload = True

    review_rows = read_review_report_rows()
    affected = {row["review_group"] for row in review_rows if norm_path(row["file"]) in moved_paths}
    if affected:
        survivors = [row for row in review_rows if norm_path(row["file"]) not in moved_paths]
        counts = Counter(row["review_group"] for row in survivors)
        first_rows = {}
        for row in review_rows:
            first_rows.setdefault(row["review_group"], norm_path(row["file"]))
        reload |= any(counts[group] >= 2 and first_rows[group] in moved_paths for group in affected)
        write_review_report_rows([
            row for row in survivors if row["review_group"] not in affected or counts[row["review_group"]] >= 2
        ])

    write_duplicate_rows(remaining)
    update_report_without_scan(remaining, moved_paths)
    return {"remaining_duplicates": len(remaining), "reload": reload}


def move_duplicate_files(only_file: str | None = None, worse_only: bool = False) -> dict:
    library = Path(library_path())
    quarantine = Path(quarantine_path(str(library)))
    rows = read_duplicate_rows()
    wanted = norm_path(only_file) if only_file else None
    moved = []
    selected: set[str] = set()
    processed: set[str] = set()

    if wanted is None:
        selected = {
            norm_path(row.get("moved_file", ""))
            for row in rows
            if row.get("moved_file")
        }
    else:
        for row in rows:
            for key in ("kept_file", "moved_file"):
                value = row.get(key, "")
                if value and norm_path(value) == wanted:
                    selected.add(norm_path(value))

    for row in rows:
        row_paths = [row.get("kept_file", ""), row.get("moved_file", "")]
        row_selected_paths = [
            path
            for path in row_paths
            if path and norm_path(path) in selected and (not worse_only or path == row.get("moved_file", ""))
        ]
        for source_text in row_selected_paths:
            source = Path(source_text)
            source_key = norm_path(str(source))
            if source_key in processed:
                continue
            processed.add(source_key)
            if not source.exists():
                moved.append({"source": str(source), "status": "already_missing"})
                append_file_action("quarantine", str(source), "", "already_missing")
                continue

            destination = safe_storage_path(source, library, quarantine, "duplicate")
            destination.parent.mkdir(parents=True, exist_ok=True)
            move_file_with_retry(source, destination)
            moved.append({"source": str(source), "destination": str(destination), "status": "moved"})
            append_file_action("quarantine", str(source), str(destination), "moved")

    if wanted is not None and not moved:
        raise RuntimeError("Selected duplicate was not found in the current CSV report.")

    moved_paths = {norm_path(item["source"]) for item in moved}
    report = update_duplicate_reports_after_move(rows, moved_paths)
    return {
        "ok": True,
        "quarantine": str(quarantine),
        "moved": moved,
        "moved_paths": sorted(moved_paths),
        **report,
    }


def move_from_csv(only_file: str | None = None) -> dict:
    return move_duplicate_files(only_file, worse_only=only_file is None)


def quarantine_review_file(file_path: str) -> dict:
    source = resolve_audio_path(file_path)
    if source is None or not path_exists(source):
        raise RuntimeError(f"Audio file was not found: {file_path}")
    if source.suffix.lower() not in AUDIO_EXTENSIONS:
        raise RuntimeError(f"Unsupported audio file type: {source}")
    if not source_inside_library(source):
        raise RuntimeError(f"File is outside the reported music library: {source}")

    review_rows = read_review_report_rows()
    source_key = norm_path(str(source))
    affected_groups = {
        row.get("review_group", "")
        for row in review_rows
        if norm_path(row.get("file", "")) == source_key
    }
    if not affected_groups:
        raise RuntimeError("Selected file was not found in the review report.")

    library = Path(library_path())
    quarantine = Path(quarantine_path(str(library)))
    destination = safe_storage_path(source, library, quarantine, "duplicate")
    destination.parent.mkdir(parents=True, exist_ok=True)
    move_file_with_retry(source, destination)
    append_file_action("quarantine_review", str(source), str(destination), "moved")

    report = update_duplicate_reports_after_move(read_duplicate_rows(), {source_key})
    return {
        "ok": True,
        "quarantine": str(quarantine),
        "moved": [{"source": str(source), "destination": str(destination), "status": "moved"}],
        "moved_paths": [source_key],
        **report,
    }


def trash_file(file_path: str) -> dict:
    source = resolve_audio_path(file_path)
    if source is None or not path_exists(source):
        raise RuntimeError(f"Audio file was not found: {file_path}")
    if source.suffix.lower() not in AUDIO_EXTENSIONS:
        raise RuntimeError(f"Unsupported audio file type: {source}")
    if not source_inside_library(source):
        raise RuntimeError(f"File is outside the reported music library: {source}")

    library = Path(library_path())
    trash = Path(trash_path(str(library)))
    destination = safe_storage_path(source, library, trash, "trash")
    destination.parent.mkdir(parents=True, exist_ok=True)
    move_file_with_retry(source, destination)
    append_file_action("trash", str(source), str(destination), "moved")

    source_key = norm_path(str(source))
    report = update_duplicate_reports_after_move(read_duplicate_rows(), {source_key})
    return {
        "ok": True,
        "trash": str(trash),
        "source": str(source),
        "destination": str(destination),
        "moved_paths": [source_key],
        **report,
    }


def run_command(args: list[str], progress=None) -> subprocess.CompletedProcess[str]:
    try:
        if progress:
            return run_streaming(args, ROOT, progress)
        return subprocess.run(
            args,
            cwd=ROOT,
            env={
                **dict(os.environ),
                "NO_COLOR": "1",
                "PYTHONIOENCODING": "utf-8",
            },
            text=True,
            encoding="utf-8",
            errors="replace",
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=300,
        )
    except OSError as exc:
        raise RuntimeError(str(exc)) from exc


def rescan_current_library(body: dict) -> dict:
    if body.get("confirm") != "RESCAN_LIBRARY":
        raise RuntimeError("Пересканирование требует подтверждения.")
    library = library_path()
    method = body.get('identity_method', ReportPreferences(REPORT_HTML.parent).read(library).get('identity_method', 'local'))
    if method not in {'local', 'acoustid', 'combined'}:
        raise RuntimeError('Неизвестный способ проверки несоответствий.')
    if method != 'local' and body.get('identity_confirm') != 'ALLOW_IDENTITY_LOOKUP':
        raise RuntimeError('Подтвердите распознавание несоответствий через AcoustID и Shazam.')
    progress = _SOURCE_PROGRESS.start(body["progress_id"]) if body.get("progress_id") else None
    files = SourceFiles(REPORT_HTML, REPORT_CSV, REVIEW_CSV, SOURCE_SETTINGS, SOURCE_ACTIONS_CSV, SOURCE_BACKUPS)
    identity = {'method': method, 'processed': 0, 'total': 0}

    def collect_identity(staged_report):
        payload = read_payload(staged_report)
        tracks = payload.get('library', {}).get('tracks', [])
        if progress:
            progress({'stage': 'identity', 'processed': 0, 'total': len(tracks), 'current': ''})
        if tracks:
            audit = audit_identity_files({'scope': 'library', 'method': method, 'confirm': body.get('identity_confirm', '')},
                payload, Path(library), AUDIO_IDENTITY_JSON, shazam=recognize_identity_segments,
                progress=progress or (lambda event: None))
            identity.update(processed=audit['processed'], total=audit['total'])
        identity_results(payload)
        staged_report.write_text(render_html(payload), encoding='utf-8')

    try:
        result = scan_library(Path(library), files, run_command, library, progress, prepare_report=collect_identity)
    except Exception as error:
        if progress:
            progress({"stage": "failed", "status": "failed", "error": str(error)})
        raise
    _REPORT_CACHE.clear()
    _AUDIO_PATH_CACHE.clear()
    _ENRICHMENT_CANDIDATES.clear()
    if progress:
        progress({"stage": "completed", "status": "completed", "processed": 1, "total": 1, "current": ""})
    return {**result, 'identity': identity}


def refresh_html_report(library: str) -> dict[str, object]:
    result = run_command(
        [
            sys.executable,
            "scripts/generate_html_report.py",
            "--csv",
            str(REPORT_CSV),
            "--library",
            library,
            "--out",
            str(REPORT_HTML),
        ]
    )
    if result.returncode != 0:
        raise RuntimeError(result.stdout)
    _REPORT_CACHE.clear()
    _AUDIO_PATH_CACHE.clear()
    return {
        "command": " ".join(result.args),
        "returncode": result.returncode,
        "output": result.stdout,
    }


def track_payload_from_file(path: Path) -> dict:
    has_cover, cover_data_uri = embedded_cover(path)
    has_lyrics = has_embedded_lyrics(path)
    cover_url = cover_api_url(str(path)) + f"&v={path.stat().st_mtime_ns}" if has_cover else ""
    track_tags = [
        make_display_tag("формат", path.suffix.lower().lstrip(".").upper(), "format"),
        make_display_tag("обложка", "есть" if has_cover else "нет", "cover"),
        make_display_tag("текст песни", "есть" if has_lyrics else "нет", "lyrics"),
        music_file_size_tag(path),
    ]

    try:
        audio = MutagenFile(path, easy=True)
    except Exception:
        audio = None

    if audio is None:
        track_tags.append(make_display_tag("статус", "не распознан", "status"))
    else:
        info = getattr(audio, "info", None)
        bitrate = int(getattr(info, "bitrate", 0) or 0)
        sample_rate = int(getattr(info, "sample_rate", 0) or 0)
        bit_depth = int(getattr(info, "bits_per_sample", 0) or 0)
        if bitrate > 0:
            track_tags.append(make_display_tag("битрейт", f"{round(bitrate / 1000)} kbps", "bitrate"))
        if bit_depth > 0:
            track_tags.append(make_display_tag("разрядность", f"{bit_depth} бит", "bit_depth"))
        if sample_rate > 0:
            track_tags.append(make_display_tag("частота дискретизации", f"{sample_rate / 1000:g} kHz", "sample_rate"))

        track_tags.extend(track_metadata_tags(audio.tags or {}, read_display_media(path)))

    track = {
        "name": path.name,
        "file_signature": identity_signature(path),
        "path": str(path),
        "folder": str(path.parent),
        "tags": track_tags,
        "duration": duration_seconds(getattr(getattr(audio, "info", None), "length", None)),
        "has_cover": has_cover,
        "cover_data_uri": cover_data_uri,
        "cover_url": cover_url,
    }
    track["genres"] = track_genres(track)
    return track


def refresh_report_tracks(files: list[str]) -> dict[str, object]:
    payload = read_payload()
    library = payload.get("library", {})
    tracks = list(library.get("tracks", []))
    selected = {norm_path(path) for path in files}
    replaced = 0
    refreshed_tracks: list[dict] = []

    for index, track in enumerate(tracks):
        if norm_path(track.get("path", "")) not in selected:
            continue
        source = resolve_audio_path(track.get("path", ""))
        if source is None:
            continue
        refreshed_track = track_payload_from_file(source)
        tracks[index] = refreshed_track
        refreshed_tracks.append(refreshed_track)
        replaced += 1

    library["tracks"] = tracks
    library.update(artist_album_summary(tracks))
    library["files_with_cover"] = sum(bool(track.get("has_cover")) for track in tracks)
    library["files_with_lyrics"] = sum(
        any(tag.get("kind") == "lyrics" and str(tag.get("value", "")).lower() == "есть" for tag in track.get("tags", []))
        for track in tracks
    )
    library["genres"] = collect_genres_from_tracks(tracks)
    library["years"] = collect_years_from_tracks(tracks)
    library["identity_mismatches"] = sum(bool(track.get("identity_mismatch")) for track in tracks)

    report_rows = [
        ReportRow(
            duplicate_group=row.get("duplicate_group", ""),
            kept_file=row.get("kept_file", ""),
            moved_file=row.get("moved_file", ""),
            reason=row.get("reason", ""),
            kept_quality=row.get("kept_quality", ""),
            moved_quality=row.get("moved_quality", ""),
        )
        for row in read_duplicate_rows()
    ]
    atomic_write(REPORT_HTML, render_html(build_payload(report_rows, library, read_review_rows(REVIEW_CSV))).encode("utf-8"))
    _REPORT_CACHE.clear()
    _AUDIO_PATH_CACHE.clear()
    return {"updated_tracks": replaced, "tracks": refreshed_tracks}


def track_editor_path(file: object) -> tuple[Path, bool]:
    if not isinstance(file, str) or not file or "\0" in file:
        raise RuntimeError("Выберите один трек.")
    root, tracks = current_report_track_index()
    source = Path(file)
    if (not root or not source.is_absolute() or source.suffix.lower() not in AUDIO_EXTENSIONS
            or source not in tracks):
        raise RuntimeError("Трек отсутствует в текущем отчёте.")
    library = Path(root).resolve()
    if (source.resolve(strict=True) != source or not source.is_file()
            or is_managed_storage_path(source, library)
            or not any(source.is_relative_to(folder.resolve()) for folder in content_roots_for_library(library))):
        raise RuntimeError("Файл не найден внутри текущей библиотеки.")
    return source, tracks[source]


def read_track_editor(file: str) -> dict:
    source, report_has_cover = track_editor_path(file)
    version = track_tag_editor.revision(source)
    media = track_tag_editor.open_media(source)
    has_cover = report_has_cover or bool(media.images)
    return {
        "ok": True, "name": source.name, "revision": version,
        "fields": list(track_tag_editor.describe_fields(media).values()),
        "cover_url": cover_api_url(str(source)) + f"&v={source.stat().st_mtime_ns}" if has_cover else "",
        "can_embed_cover": bool(track_tag_editor.writable_styles(media, "images")),
    }


def edit_track_tags(body: dict) -> dict:
    if not isinstance(body, dict) or body.get("mode", "dry-run") not in ("dry-run", "real"):
        raise RuntimeError("Некорректный запрос редактирования.")
    real = body.get("mode") == "real"
    if real and body.get("confirm") != "EDIT_TRACK_TAGS":
        raise RuntimeError("Подтвердите запись изменений.")
    source, _ = track_editor_path(body.get("file"))
    version = track_tag_editor.revision(source)
    if body.get("revision") != version:
        raise RuntimeError("Файл изменился. Откройте редактор заново.")
    media = track_tag_editor.open_media(source)
    fields, changes, image, sidecar, lyrics = track_tag_editor.prepare_edit(source, media, body, AUDIO_EXTENSIONS)
    items = [fields[name]["label"] for name in changes]
    if image is not None:
        items.append("Встроенная обложка")
    if sidecar:
        status = "замена" if sidecar.exists() else "создание"
        items.append(f"Текст песни — {sidecar.name} ({status})")
    if not items:
        raise RuntimeError("Нет изменений для сохранения.")
    if not real:
        return {"ok": True, "items": items}
    backup_root = REPORT_HTML.parent / "tag_backups"
    backup_root.mkdir(parents=True, exist_ok=True)
    backup, refresh = track_tag_editor.apply_edit(
        source, changes, image, sidecar, lyrics, backup_root, version,
        lambda: refresh_report_tracks([str(source)]),
    )
    message = "Изменения сохранены."
    try:
        append_tag_action(str(source), str(backup), {name: fields[name]["value"] for name in changes},
                          {name: body["tags"][name] for name in changes}, "track_editor_saved")
        if image is not None:
            append_file_action("track_editor_cover", str(source), str(backup / source.name), "embedded")
        if sidecar:
            append_file_action("track_editor_lyrics", str(source), str(sidecar), "saved")
    except OSError:
        message += " Не удалось записать журнал. Резервная копия сохранена."
    print(f"Редактор тегов: {source} → {backup}", flush=True)
    return {"ok": True, "message": message, "backup": str(backup), "refresh": refresh}


def quarantine_duplicates(only_file: str | None = None) -> dict:
    return move_from_csv(only_file)


def require_move_confirmation(body: dict, token: str) -> None:
    if body.get("mode") != "real":
        raise RuntimeError("Включите «Применить изменения», чтобы переместить файл.")
    if body.get("confirm") != token:
        raise RuntimeError("Подтвердите перемещение файла.")


def report_music_path_set() -> set[str]:
    paths = set()
    try:
        payload = read_payload()
        library = payload.get("library", {}) if isinstance(payload, dict) else {}
        for track in library.get("tracks", []):
            value = track.get("path", "")
            if value:
                paths.add(norm_path(value))
    except Exception:
        pass
    return paths


def validate_music_files(files: object) -> list[str]:
    if not isinstance(files, list):
        raise RuntimeError("Files must be a list.")

    allowed = report_music_path_set()
    selected: list[str] = []
    seen: set[str] = set()

    for value in files:
        raw = str(value or "").strip()
        if not raw:
            continue
        key = norm_path(raw)
        if key in seen:
            continue
        if key not in allowed:
            raise RuntimeError(f"File is not listed in the current music report: {raw}")

        source = resolve_audio_path(raw)
        if source is None or not path_exists(source):
            raise RuntimeError(f"Audio file was not found: {raw}")
        if source.suffix.lower() not in AUDIO_EXTENSIONS:
            raise RuntimeError(f"Unsupported audio file type: {source}")
        if not source_inside_library(source):
            raise RuntimeError(f"File is outside the reported music library: {source}")

        selected.append(str(source))
        seen.add(key)

    if not selected:
        raise RuntimeError("No music files were selected.")
    return selected


def enrichment_metadata(path: Path) -> TrackMetadata:
    try:
        audio = MutagenFile(path, easy=True)
    except Exception as exc:
        raise RuntimeError(f"Не удалось прочитать теги файла: {exc}") from exc
    if audio is None:
        raise RuntimeError("Не удалось распознать аудиофайл.")
    tags = audio.tags or {}
    return TrackMetadata(
        artist=first_tag(tags, ["artist"]),
        album_artist=first_tag(tags, ["albumartist", "artist"]),
        album=first_tag(tags, ["album"]),
        title=first_tag(tags, ["title"]) or path.stem,
        duration=round(float(getattr(getattr(audio, "info", None), "length", 0) or 0)),
    )


def cleanup_enrichment_candidates() -> None:
    cutoff = time.time() - ENRICHMENT_CANDIDATE_TTL
    expired = [key for key, item in _ENRICHMENT_CANDIDATES.items() if float(item.get("created", 0)) < cutoff]
    for key in expired:
        _ENRICHMENT_CANDIDATES.pop(key, None)


def search_enrichment(body: dict) -> dict[str, object]:
    kind = str(body.get("kind") or "")
    if kind not in {"cover", "lyrics"}:
        raise RuntimeError("Неизвестный тип дополнения.")
    source = Path(validate_music_files([body.get("file")])[0])
    if kind == "cover" and embedded_cover(source)[0]:
        raise RuntimeError("У этой записи уже есть обложка.")
    if kind == "lyrics" and has_embedded_lyrics(source):
        raise RuntimeError("У этой записи уже есть текст песни.")

    metadata = enrichment_metadata(source)
    try:
        found = search_covers(metadata) if kind == "cover" else search_lyrics(metadata)
    except EnrichmentError as exc:
        raise RuntimeError(str(exc)) from exc

    cleanup_enrichment_candidates()
    public_candidates = []
    for candidate in found[:8]:
        candidate_id = uuid.uuid4().hex
        _ENRICHMENT_CANDIDATES[candidate_id] = {
            "created": time.time(), "file": str(source), "kind": kind, "candidate": candidate,
        }
        public = {key: value for key, value in candidate.items() if key not in {"content", "download_url"}}
        public["id"] = candidate_id
        public_candidates.append(public)
    return {"ok": True, "kind": kind, "file": str(source), "candidates": public_candidates}


def save_enrichment(body: dict) -> dict[str, object]:
    if body.get("confirm") != "SAVE_ENRICHMENT":
        raise RuntimeError("Запись обложки или текста требует явного подтверждения.")
    cleanup_enrichment_candidates()
    candidate_id = str(body.get("candidate_id") or "")
    stored = _ENRICHMENT_CANDIDATES.get(candidate_id)
    if not stored:
        raise RuntimeError("Кандидат устарел. Выполните поиск ещё раз.")
    source = Path(validate_music_files([body.get("file")])[0])
    if norm_path(str(source)) != norm_path(str(stored.get("file") or "")):
        raise RuntimeError("Кандидат найден для другого файла.")
    kind = str(stored.get("kind") or "")
    candidate = stored.get("candidate")
    if not isinstance(candidate, dict):
        raise RuntimeError("Некорректный кандидат.")
    try:
        destination = save_cover(source, candidate) if kind == "cover" else save_lyrics(source, candidate)
    except EnrichmentError as exc:
        raise RuntimeError(str(exc)) from exc
    _ENRICHMENT_CANDIDATES.pop(candidate_id, None)
    append_file_action(f"save_{kind}", str(source), str(destination), "created")

    refresh_files = [str(source)]
    if kind == "cover":
        refresh_files = [path for path in report_metadata()["paths"] if Path(path).parent == source.parent] or refresh_files
    refreshed = refresh_report_tracks(refresh_files)
    label = "Обложка" if kind == "cover" else "Текст песни"
    return {
        "ok": True, "reload": True,
        "message": f"{label} сохранён рядом с аудиофайлом: {destination.name}",
        "destination": str(destination), "refresh": refreshed,
    }


def strip_ansi(value: str) -> str:
    return ANSI_RE.sub("", value or "")


def web_beets_config_path(action: str, mode: str) -> Path:
    if not BEETS_CONFIG.exists():
        raise RuntimeError(f"Beets config was not found: {BEETS_CONFIG}")

    with BEETS_CONFIG.open("r", encoding="utf-8") as f:
        config = yaml.safe_load(f) or {}

    # Веб-операции должны работать с текущей библиотекой из отчёта,
    # а не с примерным путём из beets-config.yaml вроде D:\Music\Sorted.
    current_library = library_path()
    config["directory"] = current_library

    import_config = dict(config.get("import") or {})
    import_config.update(
        {
            "write": True,
            "timid": False,
            "resume": False,
            "incremental": False,
            "duplicate_action": "skip",
        }
    )

    if action == "layout" and mode == "real":
        # Именно разложить: переместить исходный файл в структуру paths.
        import_config.update({"copy": False, "move": True})
    else:
        # Для тегов и dry-run ничего физически не перемещаем.
        # tag + real пишет теги в текущий файл, но не раскладывает его.
        import_config.update({"copy": False, "move": False})

    config["import"] = import_config

    WEB_BEETS_CONFIG.parent.mkdir(parents=True, exist_ok=True)
    with WEB_BEETS_CONFIG.open("w", encoding="utf-8") as f:
        yaml.safe_dump(config, f, allow_unicode=True, sort_keys=False)
    return WEB_BEETS_CONFIG


def build_beets_args(action: str, mode: str, files: list[str]) -> list[str]:
    if action not in {"tag", "layout"}:
        raise RuntimeError("Unknown music operation.")
    if mode not in {"dry-run", "real"}:
        raise RuntimeError("Choose dry-run or real processing mode.")
    args = [
        "beet",
        "-c",
        str(web_beets_config_path(action, mode)),
        "import",
        "--quiet",
        "--quiet-fallback=skip",
    ]
    if mode == "dry-run":
        args.append("--pretend")
    if action == "layout":
        args.append("--noautotag")
    args.extend(files)
    return args


def estimated_windows_command_length(args: list[str]) -> int:
    total = 0
    for arg in args:
        total += len(str(arg)) + 3
    return total


def chunk_beets_commands(action: str, mode: str, files: list[str]) -> list[list[str]]:
    # Keep well below Windows' command-line limit because paths can contain
    # spaces and subprocess quoting adds extra characters.
    max_command_length = 24000
    base = build_beets_args(action, mode, [])
    commands: list[list[str]] = []
    current: list[str] = []

    for file_path in files:
        candidate = base + current + [file_path]
        if current and estimated_windows_command_length(candidate) > max_command_length:
            commands.append(base + current)
            current = [file_path]
            continue

        if estimated_windows_command_length(candidate) > max_command_length:
            raise RuntimeError(f"File path is too long for beets command: {file_path}")
        current.append(file_path)

    if current:
        commands.append(base + current)
    return commands


def skipped_count_from_outputs(outputs: list[str]) -> int:
    skipped = 0
    for output in outputs:
        for match in re.finditer(r"Skipped\s+(\d+)\s+paths?", output, re.I):
            skipped += int(match.group(1))
    return skipped




INVALID_FILENAME_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')


def safe_path_part(value: str, fallback: str) -> str:
    value = str(value or "").strip()
    value = INVALID_FILENAME_CHARS_RE.sub(" ", value)
    value = re.sub(r"\s+", " ", value).strip(" .")
    return value or fallback


def tag_value_for_layout(audio, names: list[str]) -> str:
    if not audio or not getattr(audio, "tags", None):
        return ""
    for name in names:
        value = first_tag(audio.tags, [name])
        if value:
            return str(value).strip()
    return ""


def track_number_for_layout(value: str) -> str:
    value = str(value or "").strip()
    match = re.search(r"\d+", value)
    if not match:
        return ""
    return match.group(0).zfill(2)


def year_for_layout(value: str) -> str:
    value = str(value or "").strip()
    match = re.search(r"\d{4}", value)
    return match.group(0) if match else ""


def unique_destination_path(destination: Path) -> Path:
    if not destination.exists():
        return destination

    stem = destination.stem
    suffix = destination.suffix
    parent = destination.parent

    for index in range(2, 10000):
        candidate = parent / f"{stem} ({index}){suffix}"
        if not candidate.exists():
            return candidate

    raise RuntimeError(f"Could not create a unique destination for: {destination}")


def layout_library_root() -> Path:
    root = Path(library_path())
    managed = root / MANAGED_LIBRARY_FOLDER
    return managed if managed.exists() and managed.is_dir() else root


def path_matches_layout(source: Path, folder: Path, file_name: str) -> bool:
    expected = Path(file_name)
    if norm_path(str(source.parent)) != norm_path(str(folder)):
        return False
    if source.suffix.casefold() != expected.suffix.casefold():
        return False
    return source.stem == expected.stem or bool(
        re.fullmatch(re.escape(expected.stem) + r" \(\d+\)", source.stem)
    )


def manual_layout_file(source_raw: str) -> dict[str, str]:
    source = resolve_audio_path(source_raw)
    if source is None or not path_exists(source):
        raise RuntimeError(f"Audio file was not found: {source_raw}")

    if source.suffix.lower() not in AUDIO_EXTENSIONS:
        raise RuntimeError(f"Unsupported audio file type: {source}")

    if not source_inside_library(source):
        raise RuntimeError(f"File is outside the reported music library: {source}")

    audio = MutagenFile(source, easy=True)

    artist = tag_value_for_layout(audio, ["albumartist", "albumartistsort", "artist"])
    album = tag_value_for_layout(audio, ["album"])
    title = tag_value_for_layout(audio, ["title"])

    artist_part = safe_path_part(artist, "Unknown Artist")
    album_part = safe_path_part(album, "Unknown Album")
    title_part = safe_path_part(title, source.stem)

    folder = layout_library_root() / artist_part / album_part
    file_name = safe_path_part(f"{title_part} - {artist_part}", source.stem) + source.suffix.lower()
    if path_matches_layout(source, folder, file_name):
        return {"source": str(source), "destination": str(source), "status": "already_in_place"}
    destination = unique_destination_path(folder / file_name)

    folder.mkdir(parents=True, exist_ok=True)
    move_file_with_retry(source, destination)

    return {
        "source": str(source),
        "destination": str(destination),
        "status": "moved",
    }


def run_manual_layout(files: list[str], mode: str) -> dict[str, object]:
    planned: list[dict[str, str]] = []

    for file_path in files:
        source = resolve_audio_path(file_path)
        if source is None:
            raise RuntimeError(f"Audio file was not found: {file_path}")

        audio = MutagenFile(source, easy=True)
        artist = tag_value_for_layout(audio, ["albumartist", "albumartistsort", "artist"])
        album = tag_value_for_layout(audio, ["album"])
        title = tag_value_for_layout(audio, ["title"])

        artist_part = safe_path_part(artist, "Unknown Artist")
        album_part = safe_path_part(album, "Unknown Album")
        title_part = safe_path_part(title, source.stem)

        folder = layout_library_root() / artist_part / album_part
        file_name = safe_path_part(f"{title_part} - {artist_part}", source.stem) + source.suffix.lower()
        already = path_matches_layout(source, folder, file_name)
        destination = source if already else unique_destination_path(folder / file_name)
        planned.append({"source": str(source), "destination": str(destination), "status": "already_in_place" if already else "planned"})

    if mode == "dry-run":
        return {
            "ok": True,
            "moved": 0,
            "planned": len(planned),
            "items": planned,
        }

    moved: list[dict[str, str]] = []
    for file_path in files:
        moved.append(manual_layout_file(file_path))

    return {
        "ok": True,
        "moved": sum(1 for item in moved if item.get("status") == "moved"),
        "planned": len(moved),
        "items": moved,
    }




IDENTITY_TAG_FIELDS = {"artist": "recognized_artist", "albumartist": "recognized_artist", "title": "recognized_title", "album": "recognized_album", "date": "recognized_year", "genre": "recognized_genre"}


def identity_results(payload=None) -> list[dict]:
    payload = payload if payload is not None else read_payload()
    IdentityFindingsStore(REPORT_HTML.parent/'identity_findings.json').sync(payload,REPORT_HTML.parent/'identity_review.json')
    return [public_result(track) for track in payload.get('library',{}).get('tracks',[])]


def rename_identity_file(body: dict) -> dict:
    payload=read_payload()
    directory=REPORT_HTML.parent
    result=rename_file(body,payload,REPORT_HTML,Path(payload['library']['path']),
        [AUDIO_IDENTITY_JSON,directory/'identity_review.json',directory/'identity_findings.json',directory/'player-library.json',directory/'player-session.json'],
        [REPORT_CSV,REVIEW_CSV,AUDIO_IDENTITY_JSON.with_suffix('.csv')],render_html,cover_api_url,append_file_action)
    if result['status']=='renamed':
        _REPORT_CACHE.clear();_AUDIO_PATH_CACHE.clear()
    return result


def apply_recognized_identity(body: dict) -> dict:
    return apply_recognized(body,sys.modules[__name__])


def update_identity_review(body: dict) -> dict:
    payload=read_payload()
    rows=identity_results(payload)
    by_path={review_path_key(row['path']):row for row in rows}
    action=body.get('action')
    if action not in {'hide','restore','restore_all','artist'}:
        raise RuntimeError('Неизвестное действие с несоответствием.')
    if action=='artist':
        anchor=by_path.get(review_path_key(body.get('anchor','')))
        if anchor is None:raise RuntimeError('Выберите запись из текущей библиотеки.')
        candidates=artist_candidates(rows,anchor)
        files=[row['path'] for row in candidates]
        if body.get('preview'):
            return {'ok':True,'files':files,'artist':anchor.get('tagged_artist') or anchor.get('artist',''),'count':len(files)}
        if body.get('confirm')!='HIDE_IDENTITY_ARTIST':
            raise RuntimeError('Подтвердите скрытие совпавших записей исполнителя.')
        requested=body.get('files')
        if not isinstance(requested,list) or any(not isinstance(path,str) for path in requested) or {review_path_key(path) for path in requested}!={review_path_key(path) for path in files}:
            raise RuntimeError('Результаты изменились. Повторите выбор записей исполнителя.')
        if not files:return {'ok':True,'changed':[],'rows':rows}
    elif action=='restore_all':
        if body.get('confirm')!='RESTORE_IDENTITY_EXCLUSIONS':
            raise RuntimeError('Подтвердите возврат скрытых записей.')
        files=body.get('files')
        if not isinstance(files,list) or not files or any(not isinstance(path,str) or not by_path.get(review_path_key(path),{}).get('identity_dismissed') for path in files):
            raise RuntimeError('Выберите скрытые записи текущей библиотеки.')
    else:
        files=body.get('files')
        if not isinstance(files,list) or len(files)!=1:
            raise RuntimeError('Для одной записи требуется ровно один файл.')
    store=IdentityReviewStore(REPORT_HTML.parent/'identity_review.json')
    changed=store.change(payload.get('library',{}).get('path',''),rows,files,action not in {'restore','restore_all'},'artist' if action=='artist' else 'all' if action=='restore_all' else 'single')
    return {'ok':True,'changed':changed,'rows':identity_results(payload)}


def recognize_identity_segments(source: Path) -> list[dict]:
    result = subprocess.run(
        [str(shazam_runtime_python()), str(ROOT/'scripts'/'shazam_recognize.py'), '--file', str(source), '--segments'],
        cwd=ROOT, env={**os.environ,'PYTHONIOENCODING':'utf-8'}, text=True, encoding='utf-8',
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=180,
    )
    return shazam_response(result).get('segments', [])


def run_identity_audit(body: dict) -> dict:
    scan_id = body.get('progress_id')
    progress = _IDENTITY_PROGRESS.start(scan_id)
    cancelled = threading.Event()
    _IDENTITY_CANCEL[scan_id] = cancelled
    payload = read_payload()
    try:
        result = audit_identity_files(body, payload, Path(library_path()), AUDIO_IDENTITY_JSON,
                                      shazam=recognize_identity_segments, progress=progress, cancelled=cancelled.is_set)
        payload['library']['identity_mismatches'] = sum(row['status'] == 'mismatch' for row in identity_results(payload))
        temporary = REPORT_HTML.with_name('.identity-' + uuid.uuid4().hex + '.html')
        temporary.write_text(render_html(payload),encoding='utf-8')
        temporary.replace(REPORT_HTML)
        _REPORT_CACHE.clear()
        progress({'stage':'completed','status':'cancelled' if result['cancelled'] else 'completed',
                  'processed':result['processed'],'total':result['total'],'current':''})
        return {**result,'rows':identity_results(payload)}
    except Exception as error:
        progress({'stage':'failed','status':'failed','error':str(error)})
        raise
    finally:
        _IDENTITY_CANCEL.pop(scan_id,None)


def identity_track_for_file(file_path: str) -> dict:
    wanted = norm_path(file_path)
    for track in read_payload().get("library", {}).get("tracks", []):
        if norm_path(str(track.get("path", ""))) == wanted: return track
    raise RuntimeError("File is not listed in the current music report.")


def identity_destination(source: Path, values: dict[str, str]) -> Path:
    artist = safe_path_part(values.get("albumartist") or values.get("artist"), "Unknown Artist")
    album = safe_path_part(values.get("album", ""), "Unknown Album")
    title = safe_path_part(values.get("title", ""), source.stem)
    destination = layout_library_root() / artist / album / (safe_path_part(f"{title} - {artist}", source.stem) + source.suffix.lower())
    return destination if norm_path(str(source)) == norm_path(str(destination)) else unique_destination_path(destination)


def update_identity_cache(source: str, destination: str) -> None:
    if not AUDIO_IDENTITY_JSON.exists(): return
    try: data = json.loads(AUDIO_IDENTITY_JSON.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError): return
    files = data.get("files", {})
    key = next((key for key in files if norm_path(key) == norm_path(source)), None)
    item = files.pop(key, None) if key else None
    if item is not None:
        item.update({"status": "corrected", "mismatch": False})
        files[destination] = item
        AUDIO_IDENTITY_JSON.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def backup_and_remove_embedded_cover(path: Path) -> dict[str, object]:
    audio = MutagenFile(path, easy=False)
    if audio is None:
        return {"removed": False, "reason": "unsupported"}
    cover_data = b""; cover_mime = "image/jpeg"
    pictures = list(getattr(audio, "pictures", []) or [])
    if pictures:
        cover_data = bytes(getattr(pictures[0], "data", b"") or b"")
        cover_mime = str(getattr(pictures[0], "mime", "image/jpeg") or "image/jpeg")
    keys_to_remove: list[object] = []
    tags = getattr(audio, "tags", None)
    if tags is not None:
        for key, value in list(tags.items()):
            key_text = str(key).lower()
            if not (key_text.startswith("apic") or key_text == "covr" or "metadata_block_picture" in key_text):
                continue
            keys_to_remove.append(key); values = value if isinstance(value, list) else [value]
            if cover_data: continue
            for item in values:
                data = bytes(getattr(item, "data", b"") or b""); mime = str(getattr(item, "mime", "image/jpeg") or "image/jpeg")
                if not data and "metadata_block_picture" in key_text:
                    try:
                        from mutagen.flac import Picture
                        picture = Picture(base64.b64decode(str(item))); data, mime = picture.data, picture.mime
                    except Exception: data = b""
                if not data and key_text == "covr":
                    try: data = bytes(item)
                    except Exception: data = b""
                if data: cover_data, cover_mime = data, mime; break
    if not pictures and not keys_to_remove: return {"removed": False, "reason": "no_embedded_cover"}
    if not cover_data: return {"removed": False, "reason": "backup_unavailable"}
    extension = ".png" if "png" in cover_mime.lower() else ".jpg"
    COVER_BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    backup = COVER_BACKUP_DIR / f"{safe_path_part(path.stem, 'cover')}-{uuid.uuid4().hex[:10]}{extension}"
    backup.write_bytes(cover_data)
    if pictures and hasattr(audio, "clear_pictures"): audio.clear_pictures()
    if tags is not None:
        for key in keys_to_remove:
            try: del tags[key]
            except KeyError: pass
    audio.save(); append_file_action("cover_backup_removed", str(path), str(backup), "saved_and_removed")
    return {"removed": True, "backup": str(backup)}


def restore_easy_tags(path: Path, old_tags: dict[str, object]) -> None:
    audio = MutagenFile(path, easy=True)
    if audio is None: return
    if audio.tags is None: audio.add_tags()
    for key, value in old_tags.items():
        if value is None:
            try: del audio[key]
            except KeyError: pass
        else: audio[key] = value
    audio.save()


def python_has_module(candidate: Path, module: str) -> bool:
    try:
        result = subprocess.run(
            [str(candidate), "-c", f"import {module}"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


def shazam_runtime_python() -> Path:
    candidates = []
    configured = ROOT / "reports" / "shazam-python.txt"
    if configured.exists():
        try:
            candidates.append(Path(configured.read_text(encoding="utf-8-sig").strip()))
        except OSError:
            pass
    if os.environ.get("SHAZAM_PYTHON"):
        candidates.append(Path(os.environ["SHAZAM_PYTHON"]))
    candidates.extend([
        Path(sys.executable),
        Path("/usr/local/bin/python3"),
        Path("/usr/local/bin/python"),
        Path("/usr/bin/python3"),
        ROOT / ".venv-shazam" / "Scripts" / "python.exe",
        Path("C:/tmp/music-shazam-venv/Scripts/python.exe"),
    ])

    checked: list[str] = []
    seen: set[str] = set()
    for candidate in candidates:
        candidate_text = str(candidate).strip()
        if not candidate_text or candidate_text.casefold() in seen:
            continue
        seen.add(candidate_text.casefold())
        checked.append(candidate_text)
        if candidate.is_file() and python_has_module(candidate, "shazamio, imageio_ffmpeg, mutagen"):
            return candidate

    raise RuntimeError(
        "Не найден Python со всеми зависимостями Shazam (shazamio, imageio-ffmpeg, mutagen). "
        "В контейнере пересоберите image, чтобы установился requirements-shazam.txt, "
        "или укажите путь в reports/shazam-python.txt. Проверено: " + "; ".join(checked)
    )


def shazam_response(result) -> dict:
    if result.stderr.strip():
        print('Shazam helper: '+result.stderr.strip(),flush=True)
    lines=[line.strip() for line in result.stdout.splitlines() if line.strip().startswith('{')]
    try:
        data=json.loads(lines[-1]) if lines else {}
    except (ValueError,TypeError):
        data={}
    if result.returncode or not data:
        raise RuntimeError(data.get('error') or 'Не удалось выполнить распознавание Shazam. Проверьте зависимости и повторите попытку.')
    if not data.get('ok') and not data.get('segments'):
        raise RuntimeError(data.get('error') or 'Shazam не распознал запись.')
    return data


def recognize_with_shazam(source: Path) -> dict[str, object]:
    result = subprocess.run(
        [str(shazam_runtime_python()), str(ROOT / "scripts" / "shazam_recognize.py"), "--file", str(source)],
        cwd=ROOT,
        env={**dict(os.environ), "PYTHONIOENCODING": "utf-8", "NO_COLOR": "1"},
        text=True,
        encoding="utf-8",
        errors="replace",
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=120,
    )
    data = shazam_response(result)
    if not data.get("ok") or not data.get("artist") or not data.get("title"):
        raise RuntimeError(str(data.get("error") or "Shazam не распознал исполнителя и название."))
    return data


def run_shazam_tagging(files: list[str], mode: str, lookup_allowed: bool, confirmed: bool) -> dict[str, object]:
    if not lookup_allowed:
        raise RuntimeError("Для Shazam требуется явное подтверждение отправки аудиоотпечатка.")
    plans: list[dict[str, object]] = []
    for file_path in files:
        source = resolve_audio_path(file_path)
        if source is None or not path_exists(source):
            raise RuntimeError(f"Аудиофайл не найден: {file_path}")
        if not source_inside_library(source):
            raise RuntimeError(f"Файл находится за пределами библиотеки отчёта: {source}")
        recognized = recognize_with_shazam(source)
        audio = MutagenFile(source, easy=True)
        if audio is None:
            raise RuntimeError(f"Не удалось открыть теги: {source}")
        if audio.tags is None:
            audio.add_tags()
        current_artist = first_tag(audio.tags, ["artist", "albumartist"])
        current_title = first_tag(audio.tags, ["title"])
        old_tags: dict[str, object] = {}
        for key in IDENTITY_TAG_FIELDS:
            value = audio.tags.get(key)
            old_tags[key] = list(value) if isinstance(value, list) else value
        new_tags = {
            "artist": str(recognized.get("artist", "")).strip(),
            "albumartist": str(recognized.get("artist", "")).strip(),
            "title": str(recognized.get("title", "")).strip(),
        }
        for key, source_key in (("album", "album"), ("date", "year"), ("genre", "genre")):
            value = str(recognized.get(source_key, "")).strip()
            if value:
                new_tags[key] = value
        mismatch = not (
            normalize_audio_name(current_artist) == normalize_audio_name(new_tags["artist"])
            and normalize_audio_name(current_title) == normalize_audio_name(new_tags["title"])
        )
        plans.append({"source": str(source), "old_tags": old_tags, "new_tags": new_tags, "recognized": recognized, "mismatch": mismatch})

    if mode == "dry-run":
        return {"ok": True, "reload": False, "message": f"Shazam dry run завершён. Распознано файлов: {len(plans)}.", "items": plans}
    if not confirmed:
        raise RuntimeError("Запись тегов Shazam требует явного подтверждения.")

    layout_items: list[dict[str, str]] = []
    unchanged_paths: list[str] = []
    results: list[dict[str, object]] = []
    for plan in plans:
        source = Path(str(plan["source"])); final_path = source
        audio = MutagenFile(source, easy=True)
        if audio is None:
            raise RuntimeError(f"Не удалось открыть теги: {source}")
        if audio.tags is None:
            audio.add_tags()
        try:
            for key, value in dict(plan["new_tags"]).items():
                audio[key] = [str(value)]
            audio.save()
            layout_item = manual_layout_file(str(source))
            final_path = Path(layout_item.get("destination") or source)
        except Exception:
            rollback_path = final_path if path_exists(final_path) else source
            if path_exists(rollback_path):
                restore_easy_tags(rollback_path, dict(plan["old_tags"]))
            raise
        cover_result = {"removed": False, "reason": "preserved_by_shazam"}
        append_tag_action(str(source), str(final_path), dict(plan["old_tags"]), dict(plan["new_tags"]), "updated_by_shazam")
        update_identity_cache(str(source), str(final_path))
        if norm_path(str(source)) != norm_path(str(final_path)):
            append_file_action("shazam_layout", str(source), str(final_path), "moved")
            layout_items.append({"source": str(source), "destination": str(final_path), "status": "moved"})
        else:
            unchanged_paths.append(str(final_path))
        results.append({**plan, "destination": str(final_path), "cover": cover_result})

    refresh: dict[str, object] = {"tracks": []}
    if layout_items:
        refresh = update_report_after_layout(layout_items)
    if unchanged_paths:
        unchanged_refresh = refresh_report_tracks(unchanged_paths)
        refresh["tracks"] = list(refresh.get("tracks", [])) + list(unchanged_refresh.get("tracks", []))
    return {"ok": True, "reload": True, "message": f"Shazam: теги и пути обновлены. Обработано файлов: {len(results)}.", "items": results, "refresh": refresh, "track": (refresh.get("tracks") or [None])[0] if len(results) == 1 else None}


def run_identity_correction(file_path: str, mode: str, confirmed: bool) -> dict[str, object]:
    source = resolve_audio_path(file_path)
    if source is None or not path_exists(source): raise RuntimeError(f"Аудиофайл не найден: {file_path}")
    if not source_inside_library(source): raise RuntimeError(f"Файл находится за пределами библиотеки отчёта: {source}")
    track = identity_track_for_file(str(source)); identity = track.get("identity") or {}
    if not track.get("identity_mismatch") or not identity.get("recognized_artist") or not identity.get("recognized_title"): raise RuntimeError("В отчёте нет подтверждённого исправления для этого файла.")
    audio = MutagenFile(source, easy=True)
    if audio is None: raise RuntimeError(f"Не удалось открыть теги: {source}")
    if audio.tags is None: audio.add_tags()
    old_tags: dict[str, object] = {}; current: dict[str, str] = {}
    for key in IDENTITY_TAG_FIELDS:
        value = audio.tags.get(key); old_tags[key] = list(value) if isinstance(value, list) else value; current[key] = first_tag(audio.tags, [key])
    new_tags = {key: str(identity.get(identity_key, "")).strip() for key, identity_key in IDENTITY_TAG_FIELDS.items() if str(identity.get(identity_key, "")).strip()}
    destination = identity_destination(source, {**current, **new_tags})
    plan = {"source": str(source), "destination": str(destination), "old_tags": old_tags, "new_tags": new_tags}
    if mode == "dry-run": return {"ok": True, "reload": False, "message": f"Dry run: теги будут обновлены; новый путь: {destination}", "plan": plan}
    if not confirmed: raise RuntimeError("Исправление тегов и пути требует явного подтверждения.")
    try:
        for key, value in new_tags.items(): audio[key] = [value]
        audio.save(); layout_item = manual_layout_file(str(source)); final_path = Path(layout_item.get("destination") or source)
    except Exception:
        if path_exists(source): restore_easy_tags(source, old_tags)
        raise
    cover_result = backup_and_remove_embedded_cover(final_path)
    append_tag_action(str(source), str(final_path), old_tags, new_tags, "updated")
    update_identity_cache(str(source), str(final_path))
    if norm_path(str(source)) != norm_path(str(final_path)):
        append_file_action("identity_layout", str(source), str(final_path), "moved"); refresh = update_report_after_layout([{"source": str(source), "destination": str(final_path), "status": "moved"}])
    else: refresh = refresh_report_tracks([str(final_path)])
    cover_message = " Неверная обложка удалена, резервная копия сохранена." if cover_result.get("removed") else ""
    return {"ok": True, "reload": True, "message": f"Теги и путь исправлены: {final_path}.{cover_message}", "plan": plan, "cover": cover_result, "refresh": refresh, "track": (refresh.get("tracks") or [None])[0]}


def apply_path_replacements_to_csv(replacements: dict[str, str]) -> int:
    if not replacements or not REPORT_CSV.exists():
        return 0

    normalized = {norm_path(source): destination for source, destination in replacements.items()}
    rows = read_duplicate_rows()
    changed = 0

    for row in rows:
        for key in ("kept_file", "moved_file"):
            value = row.get(key, "")
            replacement = normalized.get(norm_path(value))
            if replacement:
                row[key] = replacement
                changed += 1

    if changed:
        write_duplicate_rows(rows)

    return changed


def apply_path_replacements_to_payload(replacements: dict[str, str]) -> dict[str, object]:
    payload = read_payload()
    library = payload.get("library", {})
    tracks = list(library.get("tracks", []))
    normalized = {norm_path(source): destination for source, destination in replacements.items()}

    updated_tracks = 0
    changed_tracks: list[dict] = []

    for index, track in enumerate(tracks):
        old_path = str(track.get("path", ""))
        new_path = normalized.get(norm_path(old_path))

        if not new_path:
            continue

        source = resolve_audio_path(new_path)
        if source is not None and path_exists(source):
            tracks[index] = track_payload_from_file(source)
        else:
            track["path"] = new_path
            track["folder"] = str(Path(new_path).parent)
            track["name"] = Path(new_path).name
            tracks[index] = track

        changed_tracks.append(tracks[index])
        updated_tracks += 1

    library["tracks"] = tracks
    library["files_with_cover"] = sum(bool(track.get("has_cover")) for track in tracks)
    library["files_with_lyrics"] = sum(
        any(tag.get("kind") == "lyrics" and str(tag.get("value", "")).lower() == "есть" for tag in track.get("tags", []))
        for track in tracks
    )
    library["genres"] = collect_genres_from_tracks(tracks)
    library["years"] = collect_years_from_tracks(tracks)
    library["identity_mismatches"] = sum(bool(track.get("identity_mismatch")) for track in tracks)

    return {
        "payload": payload,
        "updated_tracks": updated_tracks,
        "tracks": changed_tracks,
    }


def rebuild_report_html_from_current_data(library: dict) -> None:
    report_rows = [
        ReportRow(
            duplicate_group=row.get("duplicate_group", ""),
            kept_file=row.get("kept_file", ""),
            moved_file=row.get("moved_file", ""),
            reason=row.get("reason", ""),
            kept_quality=row.get("kept_quality", ""),
            moved_quality=row.get("moved_quality", ""),
        )
        for row in read_duplicate_rows()
    ]

    REPORT_HTML.write_text(render_html(build_payload(report_rows, library, read_review_rows(REVIEW_CSV))), encoding="utf-8")
    _REPORT_CACHE.clear()
    _AUDIO_PATH_CACHE.clear()


def update_report_after_layout(layout_items: list[dict[str, str]]) -> dict[str, object]:
    replacements = {
        item["source"]: item["destination"]
        for item in layout_items
        if item.get("status") == "moved"
        and item.get("source")
        and item.get("destination")
    }

    if not replacements:
        return {
            "updated_tracks": 0,
            "updated_csv_paths": 0,
            "replacements": 0,
            "tracks": [],
        }

    csv_changed = apply_path_replacements_to_csv(replacements)
    payload_result = apply_path_replacements_to_payload(replacements)
    payload = payload_result["payload"]
    library = payload.get("library", {})

    rebuild_report_html_from_current_data(library)

    return {
        "updated_tracks": payload_result["updated_tracks"],
        "updated_csv_paths": csv_changed,
        "replacements": len(replacements),
        "tracks": payload_result.get("tracks", []),
    }


def run_music_operation(body: dict) -> dict:
    action = str(body.get("action", ""))
    mode = str(body.get("mode", "dry-run"))
    scope = str(body.get("scope", "filtered"))

    if action not in {"tag", "shazam-tag", "layout", "identity-correction"}:
        raise RuntimeError("Unknown music operation.")
    if mode not in {"dry-run", "real"}:
        raise RuntimeError("Choose dry-run or real processing mode.")
    if scope not in {"single", "filtered"}:
        raise RuntimeError("Unknown music operation scope.")

    files = validate_music_files(body.get("files", []))

    if scope == "single" and len(files) != 1:
        raise RuntimeError("Single-record operation must contain exactly one file.")

    scope_name = "одной записи" if scope == "single" else "отфильтрованного списка"
    mode_name = "dry run" if mode == "dry-run" else "реальная обработка"

    if action == "identity-correction":
        if scope != "single" or len(files) != 1:
            raise RuntimeError("Identity correction is available for exactly one card.")
        return run_identity_correction(files[0], mode, body.get("confirm") == "APPLY_IDENTITY_CORRECTION")

    if action == "shazam-tag":
        token = str(body.get("confirm", ""))
        return run_shazam_tagging(
            files,
            mode,
            token in {"ALLOW_SHAZAM_LOOKUP", "APPLY_SHAZAM_TAGS"},
            token == "APPLY_SHAZAM_TAGS",
        )

    if action == "layout":
        layout_result = run_manual_layout(files, mode)

        if mode == "real":
            refresh_result = update_report_after_layout(layout_result["items"])
        else:
            refresh_result = None

        if mode == "dry-run":
            sample = layout_result["items"][:3]
            sample_text = "; ".join(f'{item["source"]} -> {item["destination"]}' for item in sample)
            message = f"Раскладка: dry run для {scope_name}. Файлов: {len(files)}. Будет перемещено: {layout_result['planned']}."
            if sample_text:
                message += f" Пример: {sample_text}"
        else:
            message = f"Раскладка: реальная обработка для {scope_name}. Перемещено файлов: {layout_result['moved']} из {len(files)}."
            if refresh_result:
                message += f" Отчёт обновлён: путей в списке музыки — {refresh_result.get('updated_tracks', 0)}, путей в CSV дублей — {refresh_result.get('updated_csv_paths', 0)}."

        return {
            "ok": True,
            "reload": mode == "real",
            "message": message,
            "commands": 0,
            "skipped": 0,
            "output": "",
            "layout": layout_result,
            "refresh": refresh_result,
            "track": (refresh_result or {}).get("tracks", [None])[0] if scope == "single" and refresh_result else None,
        }

    commands = chunk_beets_commands(action, mode, files)
    outputs = []
    for index, command in enumerate(commands, start=1):
        result = run_command(command)
        output = strip_ansi(result.stdout)
        outputs.append(output)
        if result.returncode != 0:
            raise RuntimeError(
                f"beet command failed in batch {index}/{len(commands)}:\n"
                f"{output or 'no output'}"
            )

    refresh_result = None
    if mode == "real":
        refresh_result = refresh_report_tracks(files)

    action_name = "Проставление тегов"
    skipped = skipped_count_from_outputs(outputs)
    message = f"{action_name}: {mode_name} завершена для {scope_name}. Файлов: {len(files)}. Пакетов: {len(commands)}."
    if skipped:
        message += f" Пропущено: {skipped}."

    return {
        "ok": True,
        "reload": mode == "real",
        "message": message,
        "commands": len(commands),
        "skipped": skipped,
        "output": "\n".join(outputs)[-4000:],
        "refresh": refresh_result,
        "track": (refresh_result or {}).get("tracks", [None])[0] if scope == "single" and refresh_result else None,
    }


def normalize_audio_name(value: str) -> str:
    value = unicodedata.normalize("NFKC", value or "")
    value = value.lower().replace("ё", "е")
    value = re.sub(r"\b(feat|ft|featuring)\.?\b", " ", value)
    value = value.replace("&", " and ")
    value = re.sub(r"[^a-zа-я0-9]+", " ", value)
    value = re.sub(r"\s+", " ", value).strip()
    return value


def path_exists(path: Path) -> bool:
    try:
        return path.exists() and path.is_file()
    except OSError:
        return False


def report_audio_paths() -> list[str]:
    metadata = report_metadata()
    return list(metadata["paths"])  # type: ignore[arg-type]


def library_roots_from_report() -> list[Path]:
    metadata = report_metadata()
    roots = list(metadata["roots"])  # type: ignore[arg-type]
    configured = configured_library_paths()
    for root in configured:
        if all(norm_path(str(root)) != norm_path(str(existing)) for existing in roots):
            roots.insert(0, root)
    return roots


def path_parts_for_mapping(value: str) -> list[str]:
    raw = (value or "").strip().strip('"')
    if not raw:
        return []
    parts = list(PureWindowsPath(raw.replace("/", "\\")).parts)
    cleaned: list[str] = []
    for part in parts:
        if not part or part in {"\\", "/"} or part.endswith("\\") or re.match(r"^[A-Za-z]:\\?$", part):
            continue
        cleaned.append(part)
    return cleaned


def relative_tail_candidates(value: str) -> list[Path]:
    parts = path_parts_for_mapping(value)
    tails: list[Path] = []

    for index, part in enumerate(parts):
        if part.casefold() == MANAGED_LIBRARY_FOLDER.casefold() and index + 1 < len(parts):
            tails.append(Path(*parts[index + 1 :]))
            tails.append(Path(*parts[index:]))

    for index in range(max(0, len(parts) - 4), len(parts)):
        tail = parts[index:]
        if tail:
            tails.append(Path(*tail))

    unique: list[Path] = []
    seen: set[str] = set()
    for tail in tails:
        key = norm_path(str(tail))
        if key and key not in seen:
            unique.append(tail)
            seen.add(key)
    return unique


def remapped_audio_candidates(requested: str) -> list[Path]:
    roots = [root for root in configured_library_paths() if path_is_dir(root)]
    if not roots:
        return []

    candidates: list[Path] = []
    for tail in relative_tail_candidates(requested):
        for root in roots:
            candidates.append(root / tail)
            if tail.parts and tail.parts[0].casefold() == MANAGED_LIBRARY_FOLDER.casefold():
                candidates.append(root / Path(*tail.parts[1:]))
            managed = root / MANAGED_LIBRARY_FOLDER
            if path_is_dir(managed):
                candidates.append(managed / tail)
                if tail.parts and tail.parts[0].casefold() == MANAGED_LIBRARY_FOLDER.casefold():
                    candidates.append(managed / Path(*tail.parts[1:]))

    unique: list[Path] = []
    seen: set[str] = set()
    for path in candidates:
        key = norm_path(str(path))
        if key not in seen:
            unique.append(path)
            seen.add(key)
    return unique


def candidates_for_audio_path(requested: str) -> list[Path]:
    requested = (requested or "").strip().strip('"')
    candidates: list[Path] = []

    if not requested:
        return candidates

    raw = requested.replace("/", "\\")
    requested_name = PureWindowsPath(raw).name or Path(requested).name
    requested_stem_norm = normalize_audio_name(PureWindowsPath(requested_name).stem)
    metadata = report_metadata()
    by_norm = metadata["by_norm"]  # type: ignore[assignment]
    by_name = metadata["by_name"]  # type: ignore[assignment]
    by_stem = metadata["by_stem"]  # type: ignore[assignment]

    # 1. Exact candidates.
    candidates.append(Path(requested))
    candidates.append(Path(raw))
    candidates.append(Path(str(PureWindowsPath(raw))))

    # 2. Paths already embedded in report / CSV.
    exact = by_norm.get(norm_path(requested)) or by_norm.get(norm_path(raw))
    if exact:
        candidates.append(Path(exact))

    for value in by_name.get(requested_name.casefold(), []):
        candidates.append(Path(value))

    for value in by_stem.get(requested_stem_norm, []):
        candidates.append(Path(value))

    candidates.extend(remapped_audio_candidates(requested))
    for value in by_name.get(requested_name.casefold(), []):
        candidates.extend(remapped_audio_candidates(value))

    unique: list[Path] = []
    seen: set[str] = set()
    for path in candidates:
        key = str(path).casefold()
        if key not in seen:
            unique.append(path)
            seen.add(key)

    return unique


def search_audio_in_libraries(requested: str) -> Path | None:
    raw = (requested or "").strip().strip('"').replace("/", "\\")
    requested_name = PureWindowsPath(raw).name or Path(requested).name
    requested_stem_norm = normalize_audio_name(PureWindowsPath(requested_name).stem)

    for report_root in library_roots_from_report():
        roots = content_roots_for_library(report_root)
        try:
            for root in roots:
                if not root.exists():
                    continue

                for path in root.rglob("*"):
                    if not path.is_file() or path.suffix.lower() not in AUDIO_EXTENSIONS:
                        continue

                    if (
                        path.name.casefold() == requested_name.casefold()
                        or normalize_audio_name(path.stem) == requested_stem_norm
                    ):
                        return path
        except Exception:
            continue
    return None


def quarantine_candidate_for_audio_path(requested: str) -> Path | None:
    raw = (requested or "").strip().strip('"')
    requested_path = Path(raw)

    for root in library_roots_from_report():
        relative = managed_relative_path(requested_path, root)
        quarantine_roots = (
            Path(quarantine_path(str(root))),
            Path(join_storage_path(storage_root_path(str(root)), "Duplicates")),
        )
        for quarantine_root in quarantine_roots:
            candidate = quarantine_root / relative
            if path_exists(candidate):
                return candidate

    return None


def resolve_audio_path(requested: str) -> Path | None:
    cache_key = (report_cache_key(), norm_path(requested))
    if cache_key in _AUDIO_PATH_CACHE:
        cached = _AUDIO_PATH_CACHE[cache_key]
        return Path(cached) if cached else None

    resolved: Path | None = None
    for candidate in candidates_for_audio_path(requested):
        if path_exists(candidate):
            resolved = candidate
            break

    if resolved is None:
        resolved = quarantine_candidate_for_audio_path(requested)

    if resolved is None:
        resolved = search_audio_in_libraries(requested)

    _AUDIO_PATH_CACHE[cache_key] = str(resolved) if resolved else None
    return resolved


def source_inside_library(source: Path) -> bool:
    for root in library_roots_from_report():
        if is_managed_storage_path(source, root):
            return False
        if any(path_inside(source, content_root) for content_root in content_roots_for_library(root)):
            return True
    return False


def client_closed_connection(exc: OSError) -> bool:
    return isinstance(exc, (BrokenPipeError, ConnectionAbortedError, ConnectionResetError))


def send_audio_file(handler: SimpleHTTPRequestHandler, head_only: bool = False) -> None:
    parsed = urlparse(handler.path)
    params = parse_qs(parsed.query)
    requested = params.get("file", [""])[0]

    if not requested:
        handler.send_error(400, "Missing file")
        return

    storage_source = False
    source = None
    for storage, root in [('quarantine', Path(quarantine_path(library_path()))), ('trash', Path(trash_path(library_path())))]:
        try:
            relative = Path(requested).relative_to(root)
        except ValueError:
            continue
        try:
            _, source, _, _ = storage_manager()._plan({'storage': storage, 'file': relative.as_posix(), 'action': 'delete'})
            storage_source = True
        except (RuntimeError, OSError):
            handler.send_error(404, 'Storage audio file not found or unavailable')
            return
        break
    if source is None:
        source = resolve_audio_path(requested)

    if source is None:
        checked = " | ".join(str(path) for path in candidates_for_audio_path(requested)[:40])
        handler.send_error(404, f"Audio file not found. Requested: {requested}. Checked: {checked}")
        return

    # Allow exact files from report, or resolved files that are inside the report library.
    if not storage_source:
        metadata = report_metadata()
        allowed_exact = norm_path(requested) in metadata["path_set"]  # type: ignore[operator]
        if not allowed_exact and not source_inside_library(source):
            handler.send_error(403, "File is not listed in the current report or library")
            return

    if source.suffix.lower() not in AUDIO_EXTENSIONS:
        handler.send_error(415, "Unsupported audio file type")
        return

    file_size = source.stat().st_size
    content_type = mimetypes.guess_type(str(source))[0] or "application/octet-stream"
    range_header = handler.headers.get("Range")

    if range_header:
        match = re.match(r"bytes=(\d+)-(\d*)", range_header)
        if not match:
            handler.send_error(416, "Invalid range")
            return

        start = int(match.group(1))
        end = int(match.group(2)) if match.group(2) else file_size - 1
        end = min(end, file_size - 1)

        if start >= file_size or start > end:
            handler.send_error(416, "Range not satisfiable")
            return

        length = end - start + 1
        handler.send_response(206)
        handler.send_header("Content-Type", content_type)
        handler.send_header("Accept-Ranges", "bytes")
        handler.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
        handler.send_header("Content-Length", str(length))
        handler.end_headers()
        if head_only:
            return

        try:
            with source.open("rb") as f:
                f.seek(start)
                remaining = length
                while remaining > 0:
                    chunk = f.read(min(1024 * 1024, remaining))
                    if not chunk:
                        break
                    handler.wfile.write(chunk)
                    remaining -= len(chunk)
        except OSError as exc:
            if not client_closed_connection(exc):
                raise
        return

    handler.send_response(200)
    handler.send_header("Content-Type", content_type)
    handler.send_header("Accept-Ranges", "bytes")
    handler.send_header("Content-Length", str(file_size))
    handler.end_headers()
    if head_only:
        return

    try:
        with source.open("rb") as f:
            shutil.copyfileobj(f, handler.wfile)
    except OSError as exc:
        if not client_closed_connection(exc):
            raise


def send_cover_file(handler: SimpleHTTPRequestHandler, head_only: bool = False) -> None:
    parsed = urlparse(handler.path)
    params = parse_qs(parsed.query)
    requested = params.get("file", [""])[0]

    if not requested:
        handler.send_error(400, "Missing file")
        return

    if 'storage' in params:
        try:
            _, source, _, _ = storage_manager()._plan({'storage': params['storage'][0], 'file': requested, 'action': 'delete'})
        except (RuntimeError, OSError):
            handler.send_error(403, 'File is outside managed storage or unavailable')
            return
    else:
        source = resolve_audio_path(requested)
        if source is None:
            handler.send_error(404, "Audio file not found")
            return
        metadata = report_metadata()
        allowed_exact = norm_path(requested) in metadata["path_set"]  # type: ignore[operator]
        if not allowed_exact and not source_inside_library(source):
            handler.send_error(403, "File is not listed in the current report or library")
            return

    if source.suffix.lower() not in AUDIO_EXTENSIONS:
        handler.send_error(415, "Unsupported audio file type")
        return

    has_cover, data, mime = embedded_cover_bytes(source)
    if not has_cover or not data:
        handler.send_error(404, "Cover not found")
        return

    content_type = mime if mime and mime.startswith("image/") else "image/jpeg"
    handler.send_response(200)
    handler.send_header("Content-Type", content_type)
    handler.send_header("Cache-Control", "private, max-age=3600")
    handler.send_header("Content-Length", str(len(data)))
    handler.end_headers()
    if not head_only:
        handler.wfile.write(data)


def send_lyrics_json(handler: "ReportHandler") -> None:
    parsed = urlparse(handler.path)
    params = parse_qs(parsed.query)
    requested = params.get("file", [""])[0]

    if not requested:
        handler.send_json(400, {"ok": False, "error": "Не указан файл."})
        return

    source = resolve_audio_path(requested)
    if source is None:
        handler.send_json(404, {"ok": False, "error": "Аудиофайл не найден или недоступен."})
        return

    metadata = report_metadata()
    allowed_exact = norm_path(requested) in metadata["path_set"]  # type: ignore[operator]
    if not allowed_exact and not source_inside_library(source):
        handler.send_json(403, {"ok": False, "error": "Файл не входит в текущий отчёт или библиотеку."})
        return

    if source.suffix.lower() not in AUDIO_EXTENSIONS:
        handler.send_json(415, {"ok": False, "error": "Формат аудиофайла не поддерживается."})
        return

    lyrics, source_name = lyrics_for_track_with_source(source)
    if not lyrics:
        handler.send_json(404, {"ok": False, "error": "Текст песни не найден."})
        return

    handler.send_json(200, {"ok": True, "lyrics": lyrics, "source": source_name})


class ReportHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT), **kwargs)

    def send_json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def read_json(self) -> dict:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length <= 0:
            return {}
        return json.loads(self.rfile.read(length).decode("utf-8"))

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path == "/api/track-tags":
            try:
                with _MUTATION_LOCK:
                    result = read_track_editor(parse_qs(parsed.query).get("file", [""])[0])
                self.send_json(200, result)
            except (RuntimeError, ValueError, OSError) as error:
                self.send_json(400, {"ok": False, "error": str(error)})
            return
        if parsed.path == '/api/storage-metadata':
            try:
                query = parse_qs(parsed.query)
                self.send_json(200, storage_file_metadata(query.get('storage', [''])[0], query.get('file', [''])[0]))
            except (RuntimeError, OSError) as error:
                self.send_json(400, {'ok': False, 'error': str(error)})
            return
        if parsed.path == '/api/storage-files':
            try:
                self.send_json(200, list_storage_files(parse_qs(parsed.query).get('storage', [''])[0]))
            except (RuntimeError, OSError) as error:
                self.send_json(400, {'ok': False, 'error': str(error)})
            return
        if parsed.path == '/api/preferences':
            try:
                self.send_json(200, {'ok': True, 'preferences': ReportPreferences(REPORT_HTML.parent).read(report_library_path())})
            except (OSError, ValueError):
                self.send_json(500, {'ok': False, 'error': 'Не удалось прочитать настройки.'})
            return
        if parsed.path == '/api/identity-audit/progress':
            state = _IDENTITY_PROGRESS.snapshot(parse_qs(parsed.query).get('id',[''])[0])
            self.send_json(200 if state else 404, state or {'ok':False,'error':'Проверка ещё не началась.'})
            return
        if parsed.path == '/api/identity-audit':
            self.send_json(200, {'ok':True,'rows':identity_results()})
            return
        if parsed.path == "/api/player-state":
            try:
                self.send_json(200, {"ok": True, **ReportUserState(REPORT_HTML.parent).read()})
            except (OSError, ValueError):
                self.send_json(500, {"ok": False, "error": "Не удалось прочитать JSON с данными плеера."})
            return
        if parsed.path == "/api/listening-stats":
            query = parse_qs(parsed.query)
            try:
                start = int(query.get("start", [""])[0])
                end = int(query.get("end", [""])[0])
            except ValueError:
                self.send_json(400, {"ok": False, "error": "Неверный период статистики."})
                return
            try:
                summary = report_listening_summary(start, end)
                self.send_json(200, {"ok": True, **summary})
            except RuntimeError as exc:
                self.send_json(400, {"ok": False, "error": str(exc)})
            except (OSError, ValueError, SQLiteError):
                self.send_json(500, {"ok": False, "error": "Не удалось загрузить статистику прослушивания."})
            return
        if parsed.path == "/api/listening-weeks":
            try:
                boundaries = [int(value) for value in parse_qs(parsed.query).get("boundary", [])]
            except ValueError:
                self.send_json(400, {"ok": False, "error": "Неверные даты недельной статистики."})
                return
            try:
                weeks = ReportUserState(REPORT_HTML.parent).listening_weeks(boundaries, current_report_listening_tags())
                self.send_json(200, {"ok": True, **weeks})
            except RuntimeError as exc:
                self.send_json(400, {"ok": False, "error": str(exc)})
            except (OSError, ValueError, SQLiteError):
                self.send_json(500, {"ok": False, "error": "Не удалось загрузить недельную статистику."})
            return
        if parsed.path in {"/api/library-source/progress", "/api/rescan-library/progress"}:
            scan_id = parse_qs(parsed.query).get("id", [""])[0]
            state = _SOURCE_PROGRESS.snapshot(scan_id)
            self.send_json(200 if state else 404, state or {"ok": False, "error": "Сканирование ещё не началось."})
            return
        if parsed.path in {"/api/library-source", "/api/folders"}:
            try:
                if parsed.path == "/api/folders":
                    value = parse_qs(parsed.query).get("path", [""])[0]
                    self.send_json(200, list_folders(value))
                else:
                    configured = configured_library_paths()
                    self.send_json(200, {"ok": True, "path": str(configured[0]) if configured else report_library_path()})
            except RuntimeError as exc:
                self.send_json(400, {"ok": False, "error": str(exc)})
            return
        if self.path.startswith("/api/audio"):
            send_audio_file(self)
            return

        if self.path.startswith("/api/cover"):
            send_cover_file(self)
            return

        if self.path.startswith("/api/lyrics"):
            send_lyrics_json(self)
            return

        if self.path in {"/", ""}:
            self.send_response(302)
            self.send_header("Location", "/reports/library.html")
            self.end_headers()
            return

        super().do_GET()

    def do_HEAD(self) -> None:
        if self.path.startswith("/api/audio"):
            send_audio_file(self, head_only=True)
            return

        if self.path.startswith("/api/cover"):
            send_cover_file(self, head_only=True)
            return

        super().do_HEAD()

    def do_POST(self) -> None:
        if self.path == '/api/preferences':
            origin = self.headers.get('Origin')
            if origin and (urlparse(origin).scheme not in {'http', 'https'} or urlparse(origin).netloc != self.headers.get('Host')):
                self.send_json(403, {'ok': False, 'error': 'Настройки доступны только из отчёта.'})
                return
            try:
                length = int(self.headers.get('Content-Length', '0'))
                if not 0 < length <= 4096:
                    raise RuntimeError('Слишком большой запрос настроек.')
                saved = ReportPreferences(REPORT_HTML.parent).update(report_library_path(), self.read_json())
                self.send_json(200, {'ok': True, 'preferences': saved})
            except (RuntimeError, ValueError, UnicodeError, OSError) as error:
                self.send_json(400, {'ok': False, 'error': str(error)})
            return
        if self.path == '/api/identity-review':
            # Review decisions have their own lock and never write audio or the report.
            self.handle_post()
            return
        if self.path == '/api/identity-audit/cancel':
            origin = self.headers.get('Origin')
            if origin and urlparse(origin).netloc != self.headers.get('Host'):
                self.send_json(403, {'ok':False,'error':'Действие доступно только из отчёта.'})
                return
            try:
                event = _IDENTITY_CANCEL.get(self.read_json().get('progress_id'))
                if event:
                    event.set()
                self.send_json(200, {'ok':True,'cancelled':bool(event)})
            except (ValueError,TypeError):
                self.send_json(400, {'ok':False,'error':'Некорректный запрос.'})
            return
        if self.path == "/api/player-state":
            self.update_player_state()
            return
        with _MUTATION_LOCK:
            self.handle_post()

    def send_head(self):
        path = Path(self.translate_path(self.path))
        if (path.name.casefold() in {"player-library.json", "player-session.json"}
                or path.name.casefold() == LISTENING_DB
                or path.name.casefold().startswith(LISTENING_DB + "-")
                or any(part.casefold() == "tag_backups" for part in path.parts)):
            self.send_error(404)
            return None
        return super().send_head()

    def update_player_state(self) -> None:
        origin = self.headers.get("Origin")
        if origin and (urlparse(origin).scheme not in {"http", "https"} or urlparse(origin).netloc != self.headers.get("Host")):
            self.send_json(403, {"ok": False, "error": "Данные плеера доступны только из окна отчёта."})
            return
        if self.headers.get_content_type() != "application/json":
            self.send_json(415, {"ok": False, "error": "Ожидается файл JSON."})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= MAX_REQUEST_BYTES:
                self.send_json(413, {"ok": False, "error": "Слишком большой JSON или отсутствует тело запроса."})
                return
            body = self.read_json()
        except (ValueError, UnicodeError):
            self.send_json(400, {"ok": False, "error": "Не удалось прочитать JSON."})
            return
        try:
            self.send_json(200, {"ok": True, **ReportUserState(REPORT_HTML.parent).update(body)})
        except StateConflict as exc:
            self.send_json(409, {"ok": False, "error": str(exc)})
        except RuntimeError as exc:
            self.send_json(400, {"ok": False, "error": str(exc)})
        except (OSError, ValueError, SQLiteError):
            self.send_json(500, {"ok": False, "error": "Не удалось сохранить данные плеера."})

    def handle_post(self) -> None:
        try:
            if self.path == "/api/track-tags":
                origin = self.headers.get("Origin")
                if origin and (urlparse(origin).scheme not in {"http", "https"} or urlparse(origin).netloc != self.headers.get("Host")):
                    self.send_json(403, {"ok": False, "error": "Редактор доступен только из отчёта."})
                    return
                if self.headers.get_content_type() != "application/json":
                    self.send_json(415, {"ok": False, "error": "Ожидается запрос JSON."})
                    return
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    if not 0 < length <= track_tag_editor.REQUEST_LIMIT:
                        self.send_json(413, {"ok": False, "error": "Размер запроса превышает допустимый."})
                        return
                    body = self.read_json()
                except (ValueError, UnicodeError):
                    self.send_json(400, {"ok": False, "error": "Некорректный запрос."})
                    return
                self.send_json(200, edit_track_tags(body))
                return

            if self.path == '/api/storage-operation':
                origin = self.headers.get('Origin')
                if origin and (urlparse(origin).scheme not in {'http', 'https'} or urlparse(origin).netloc != self.headers.get('Host')):
                    self.send_json(403, {'ok': False, 'error': 'Действие доступно только из отчёта.'})
                    return
                if self.headers.get('Content-Type', '').split(';', 1)[0].strip().lower() != 'application/json':
                    self.send_json(415, {'ok': False, 'error': 'Ожидается запрос JSON.'})
                    return
                try:
                    length = int(self.headers.get('Content-Length', '0'))
                    if not 0 < length <= MAX_REQUEST_BYTES:
                        self.send_json(413, {'ok': False, 'error': 'Слишком большой JSON или отсутствует тело запроса.'})
                        return
                    body = self.read_json()
                except (ValueError, UnicodeError):
                    self.send_json(400, {'ok': False, 'error': 'Не удалось прочитать JSON.'})
                    return
                self.send_json(200, storage_operation(body))
                return
            if self.path == '/api/identity-review':
                origin=self.headers.get('Origin')
                if origin and (urlparse(origin).scheme not in {'http','https'} or urlparse(origin).netloc!=self.headers.get('Host')):
                    self.send_json(403,{'ok':False,'error':'Действие доступно только из отчёта.'})
                    return
                self.send_json(200,update_identity_review(self.read_json()))
                return
            if self.path in {'/api/identity-audit','/api/identity-copy','/api/identity-rename','/api/identity-apply'}:
                origin = self.headers.get('Origin')
                if origin and (urlparse(origin).scheme not in {'http','https'} or urlparse(origin).netloc != self.headers.get('Host')):
                    self.send_json(403, {'ok':False,'error':'Действие доступно только из отчёта.'})
                    return
                body = self.read_json()
                if self.path == '/api/identity-apply':
                    result=apply_recognized_identity(body)
                elif self.path == '/api/identity-rename':
                    result=rename_identity_file(body)
                else:
                    result = run_identity_audit(body) if self.path == '/api/identity-audit' else correction_copy(body, read_payload(), Path(library_path()), AUDIO_IDENTITY_JSON)
                self.send_json(200,result)
                return
            if self.path == "/api/library-source":
                origin = self.headers.get("Origin")
                if origin and urlparse(origin).netloc != self.headers.get("Host"):
                    self.send_json(403, {"ok": False, "error": "Источник можно изменить только из окна отчёта."})
                    return
                self.send_json(200, change_library_source(self.read_json()))
                return
            if self.path == "/api/quarantine-all":
                self.send_json(400, dict(ok=False, error='Массовый перенос недоступен. Выберите файл в разделе «Дубли».'))
                return

            if self.path == "/api/quarantine-one":
                body = self.read_json()
                require_move_confirmation(body, "MOVE_TO_QUARANTINE")
                duplicate_file = str(body.get("file") or body.get("moved_file") or "")
                duplicate_allowed = {norm_path(path) for path in current_duplicate_files()}
                review_allowed = {norm_path(path) for path in current_review_files()}
                allowed = duplicate_allowed | review_allowed
                if not duplicate_file or norm_path(duplicate_file) not in allowed:
                    self.send_json(
                        400,
                        {
                            "ok": False,
                            "error": "File is not listed in the current duplicate or review report.",
                        },
                    )
                    return
                if norm_path(duplicate_file) in review_allowed:
                    self.send_json(200, quarantine_review_file(duplicate_file))
                else:
                    self.send_json(200, quarantine_duplicates(duplicate_file))
                return

            if self.path == "/api/trash-file":
                body = self.read_json()
                require_move_confirmation(body, "MOVE_TO_TRASH")
                file_path = str(body.get("file", ""))
                if not file_path:
                    self.send_json(400, {"ok": False, "error": "File path is required."})
                    return
                self.send_json(200, trash_file(file_path))
                return

            if self.path == "/api/rescan-library":
                origin = self.headers.get('Origin')
                if origin and (urlparse(origin).scheme not in {'http', 'https'} or urlparse(origin).netloc != self.headers.get('Host')):
                    self.send_json(403, {'ok': False, 'error': 'Пересканирование доступно только из отчёта.'})
                    return
                self.send_json(200, rescan_current_library(self.read_json()))
                return

            if self.path == "/api/music-operation":
                self.send_json(200, run_music_operation(self.read_json()))
                return

            if self.path == "/api/enrichment/search":
                self.send_json(200, search_enrichment(self.read_json()))
                return

            if self.path == "/api/enrichment/save":
                self.send_json(200, save_enrichment(self.read_json()))
                return

            self.send_json(404, {"ok": False, "error": "Unknown API endpoint"})
        except RuntimeError as exc:
            self.send_json(400, {"ok": False, "error": str(exc)})
        except Exception as exc:
            self.send_json(500, {"ok": False, "error": str(exc)})


def main() -> int:
    global _SOURCE_OVERRIDE
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--open", action="store_true", help="Open report in browser")
    parser.add_argument("--library", help="Источник музыки; при смене папки пересобрать отчёт без изменения музыки")
    args = parser.parse_args()

    if args.library:
        selected = str(validate_folder(str(Path(args.library).expanduser().resolve())))
        if norm_path(selected) != norm_path(report_library_path()):
            change_library_source({"path": selected, "confirm": "CHANGE_LIBRARY_SOURCE"})
        else:
            _SOURCE_OVERRIDE = selected
    else:
        saved = saved_source(SOURCE_SETTINGS, report_library_path())
        _SOURCE_OVERRIDE = saved if saved and (path_is_dir(Path(saved)) or not configured_library_paths()) else ""

    server = ThreadingHTTPServer((args.host, args.port), ReportHandler)
    url = f"http://{args.host}:{args.port}/reports/library.html"
    print(f"Report server: {url}")
    if args.open:
        import webbrowser
        webbrowser.open(url)
    server.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
