"""Refresh persisted report UI on container upgrades; scan safely on first start."""
from __future__ import annotations

import os
import csv
import html
import io
import json
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import uuid
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from library_source import SourceFiles, scan_library, validate_folder
from identity_review import path_key


def migrate_mount(reports: Path, library: Path, legacy_root: Path = Path('/music')) -> None:
    """Rebase metadata from the former Library-at-/music mount, never move audio."""
    report = reports / 'library.html'
    if library != legacy_root / 'Library' or not report.is_file():
        return
    match = re.search(r'<script id="payload" type="application/json">(.*?)</script>',
                      report.read_text(encoding='utf-8'), re.S)
    if not match:
        return
    payload = json.loads(html.unescape(match.group(1)))
    if path_key(payload.get('library', {}).get('path', '')) != path_key(legacy_root):
        return
    mapping = {path_key(legacy_root): str(library)}
    for track in payload.get('library', {}).get('tracks', []):
        source = Path(track['path'])
        try:
            if source.is_relative_to(library):
                if not source.resolve().is_relative_to(library.resolve()) or not source.is_file():
                    raise ValueError('missing current target')
                continue
            relative = source.relative_to(legacy_root)
            target = library / relative
            if not target.resolve().is_relative_to(library.resolve()) or not target.is_file():
                raise ValueError('missing target')
            if source.is_file():
                raise ValueError('both old and new paths exist')
        except ValueError as error:
            raise RuntimeError(f'Cannot migrate cached mount path: {source}. Check the /music mount.') from error
        mapping[path_key(source)] = str(target)

    def remap(value):
        if isinstance(value, str):
            if path_key(value) in mapping:
                return mapping[path_key(value)]
            if value.startswith(('/api/', 'http://', 'https://')):
                url = urlsplit(value)
                if url.query:
                    previous = parse_qsl(url.query, keep_blank_values=True)
                    query = [(key, mapping.get(path_key(item), item)) for key, item in previous]
                    if query != previous:
                        return urlunsplit((url.scheme, url.netloc, url.path, urlencode(query), url.fragment))
            return value
        if isinstance(value, list):
            return [remap(item) for item in value]
        if isinstance(value, dict):
            result = {}
            for key, item in value.items():
                updated_key, updated_item = remap(key), remap(item)
                if updated_key in result and result[updated_key] != updated_item:
                    raise RuntimeError(f'Conflicting saved mount settings for {updated_key}; reports were not changed.')
                result[updated_key] = updated_item
            return result
        return value

    originals = {report: report.read_bytes()}
    originals.update({path: path.read_bytes() for path in reports.glob('*.json')})
    originals.update({path: path.read_bytes() for path in reports.glob('*.csv')})
    originals.update({path: path.read_bytes() for path in (reports / 'identity_backups').glob('*/action.json')})
    backup = reports / 'source_backups' / ('mount-' + uuid.uuid4().hex)
    with tempfile.TemporaryDirectory(prefix='.mount-upgrade-', dir=reports) as temp:
        stage = Path(temp)
        for path, content in originals.items():
            target = stage / path.relative_to(reports)
            target.parent.mkdir(parents=True, exist_ok=True)
            if path == report:
                target.write_text('<script id="payload" type="application/json">' + json.dumps(remap(payload)) + '</script>', encoding='utf-8')
            elif path.suffix == '.json':
                target.write_text(json.dumps(remap(json.loads(content.decode('utf-8-sig'))), ensure_ascii=False, indent=2), encoding='utf-8')
            else:
                rows = list(csv.reader(io.StringIO(content.decode('utf-8-sig'))))
                with target.open('w', encoding='utf-8-sig', newline='') as output:
                    csv.writer(output).writerows(remap(rows))
        prepare_report(stage, str(library))
        for path, content in originals.items():
            saved = backup / path.relative_to(reports)
            saved.parent.mkdir(parents=True, exist_ok=True)
            saved.write_bytes(content)
        try:
            for path in originals:
                (stage / path.relative_to(reports)).replace(path)
        except Exception:
            for path, content in originals.items():
                path.write_bytes(content)
            raise
    print(f'Container mount paths migrated: {legacy_root} -> {library}; backup: {backup}', flush=True)


def prepare_report(reports: Path, library: str) -> None:
    reports.mkdir(parents=True, exist_ok=True)
    report = reports / 'library.html'
    if report.is_file():
        # Publish only a complete render; failed upgrades keep the previous report.
        with tempfile.TemporaryDirectory(prefix='.container-ui-', dir=reports) as temp:
            staged = Path(temp) / 'library.html'
            shutil.copyfile(report, staged)
            subprocess.run([
                sys.executable, str(Path(__file__).with_name('rerender_html_report.py')),
                '--html', str(staged), '--identity-report', str(reports / 'audio_identity.json'),
                '--state-dir', str(reports),
            ], check=True)
            staged.replace(report)
        return

    files = SourceFiles(report, reports / 'duplicates.csv', reports / 'duplicates_needs_review.csv',
                        reports / 'source.json', reports / 'source_actions.csv', reports / 'source_backups')
    scan_library(validate_folder(library), files,
                 lambda command: subprocess.run(command, capture_output=True, text=True, encoding='utf-8'),
                 '', save_source=True)


def main() -> None:
    command = sys.argv[1:]
    if not command:
        raise SystemExit('A container command is required')
    if len(command) > 1 and Path(command[1]).name == 'report_server.py':
        reports = Path('/app/reports')
        library = os.environ.get('MUSIC_LIBRARY_PATH', '/music/Library')
        migrate_mount(reports, Path(library))
        prepare_report(reports, library)
    os.execvp(command[0], command)


if __name__ == '__main__':
    main()
