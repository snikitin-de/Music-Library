"""Container startup creates reports and upgrades cached UI without losing state."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
try:
    from docker_entrypoint import prepare_report, migrate_mount
except ImportError:
    prepare_report = migrate_mount = None


class DockerStartupTests(unittest.TestCase):
    def test_conflicting_old_and_new_state_is_preserved_without_publication(self):
        self.assertIsNotNone(migrate_mount, 'Legacy mount migration is missing')
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            library = root / 'music' / 'Library'
            library.mkdir(parents=True)
            report = root / 'library.html'
            payload = {'summary': {'groups': 0}, 'groups': [], 'library': {'path': str(library.parent), 'tracks': []}}
            original = '<script id="payload" type="application/json">' + json.dumps(payload) + '</script>'
            report.write_text(original, encoding='utf-8')
            preferences = root / 'preferences.json'
            state = json.dumps({'libraries': {str(library.parent): {'show_hidden': True}, str(library): {'identity_method': 'combined'}}})
            preferences.write_text(state, encoding='utf-8')
            with self.assertRaises(RuntimeError):
                migrate_mount(root, library, library.parent)
            self.assertEqual(preferences.read_text(encoding='utf-8'), state)
            self.assertEqual(report.read_text(encoding='utf-8'), original)

    def test_parent_root_report_keeps_tracks_already_inside_library(self):
        self.assertIsNotNone(migrate_mount, 'Legacy mount migration is missing')
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            library = root / 'music' / 'Library'
            library.mkdir(parents=True)
            target = library / 'Song.mp3'
            target.write_bytes(b'audio')
            payload = {'summary': {'groups': 0}, 'groups': [], 'library': {
                'path': str(library.parent), 'tracks': [{'path': str(target), 'name': 'Song.mp3'}]}}
            report = root / 'library.html'
            report.write_text('<script id="payload" type="application/json">' + json.dumps(payload) + '</script>', encoding='utf-8')
            migrate_mount(root, library, library.parent)
            text = report.read_text(encoding='utf-8')
            self.assertNotIn('Library/Library', text.replace('\\\\', '/'))
            self.assertEqual(target.read_bytes(), b'audio')

    def test_old_mount_paths_migrate_together_and_audio_is_untouched(self):
        self.assertIsNotNone(migrate_mount, 'Legacy mount migration is missing')
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            old = root / 'music'
            library = old / 'Library'
            library.mkdir(parents=True)
            target = library / 'Artist' / 'Song.mp3'
            target.parent.mkdir()
            target.write_bytes(b'original audio')
            previous = old / 'Artist' / 'Song.mp3'
            reports = root / 'reports'
            reports.mkdir()
            payload = {'summary': {'groups': 0}, 'groups': [], 'library': {
                'path': str(old), 'tracks': [{'path': str(previous), 'name': 'Song.mp3'}]}}
            report = reports / 'library.html'
            report.write_text('<script id="payload" type="application/json">' + json.dumps(payload) + '</script>', encoding='utf-8')
            settings = reports / 'preferences.json'
            settings.write_text(json.dumps({'libraries': {str(old): {'identity_method': 'combined'}}}), encoding='utf-8')
            (reports / 'source.json').write_text(json.dumps({'path': str(old)}), encoding='utf-8')
            (reports / 'audio_identity.json').write_text(json.dumps({'files': {str(previous): {'mismatch': True}}}), encoding='utf-8')
            migrate_mount(reports, library, old)
            self.assertIn(str(library), json.loads(settings.read_text(encoding='utf-8'))['libraries'])
            self.assertEqual(json.loads((reports / 'source.json').read_text(encoding='utf-8'))['path'], str(library))
            self.assertIn(str(target), json.loads((reports / 'audio_identity.json').read_text(encoding='utf-8'))['files'])
            self.assertIn('Карантин', report.read_text(encoding='utf-8'))
            self.assertEqual(target.read_bytes(), b'original audio')
            self.assertTrue(list((reports / 'source_backups').glob('mount-*/library.html')))
            before = {p: p.read_bytes() for p in reports.glob('*') if p.is_file()}
            migrate_mount(reports, library, old)
            self.assertEqual({p: p.read_bytes() for p in before}, before)

    def test_legacy_migration_refuses_missing_targets_without_writing_state(self):
        self.assertIsNotNone(migrate_mount, 'Legacy mount migration is missing')
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            library = root / 'music' / 'Library'
            library.mkdir(parents=True)
            payload = {'library': {'path': str(library.parent), 'tracks': [{'path': str(library.parent / 'missing.mp3')}]}}
            report = root / 'library.html'
            original = '<script id="payload" type="application/json">' + json.dumps(payload) + '</script>'
            report.write_text(original, encoding='utf-8')
            with self.assertRaises(RuntimeError):
                migrate_mount(root, library, library.parent)
            self.assertEqual(report.read_text(encoding='utf-8'), original)

    def test_first_start_scans_library_without_changing_audio(self):
        self.assertIsNotNone(prepare_report, 'Container report initialization is missing')
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            library = root / 'music' / 'Library'
            library.mkdir(parents=True)
            track = library / 'Artist - Song.wav'
            with wave.open(str(track), 'wb') as audio:
                audio.setparams((1, 2, 8000, 0, 'NONE', 'not compressed'))
                audio.writeframes(b'\0\0' * 8000)
            original = track.read_bytes()
            reports = root / 'reports'
            prepare_report(reports, str(library))
            self.assertIn('Artist - Song.wav', (reports / 'library.html').read_text(encoding='utf-8'))
            self.assertTrue((reports / 'duplicates.csv').is_file())
            self.assertEqual(track.read_bytes(), original)
            self.assertEqual(list(library.iterdir()), [track])

    def test_restart_updates_ui_and_keeps_preferences_and_findings(self):
        self.assertIsNotNone(prepare_report, 'Container report initialization is missing')
        with tempfile.TemporaryDirectory() as temp:
            reports = Path(temp)
            payload = {'summary': {'groups': 0}, 'groups': [], 'library': {'path': '/music/Library', 'tracks': []}}
            (reports / 'library.html').write_text(
                '<html>OLD_UI<script id="payload" type="application/json">' + json.dumps(payload) + '</script></html>',
                encoding='utf-8')
            state = {'preferences.json': '{"processing_mode":"apply"}', 'identity_findings.json': '{"files":{}}'}
            for name, value in state.items():
                (reports / name).write_text(value, encoding='utf-8')
            prepare_report(reports, '/not-mounted/offline')
            updated = (reports / 'library.html').read_text(encoding='utf-8')
            self.assertNotIn('OLD_UI', updated)
            self.assertIn('Карантин', updated)
            for name, value in state.items():
                self.assertEqual((reports / name).read_text(encoding='utf-8'), value)

    def test_bad_cached_report_is_preserved_if_upgrade_fails(self):
        self.assertIsNotNone(prepare_report, 'Container report initialization is missing')
        with tempfile.TemporaryDirectory() as temp:
            reports = Path(temp)
            original = '<html>invalid cached report</html>'
            (reports / 'library.html').write_text(original, encoding='utf-8')
            with self.assertRaises(Exception):
                prepare_report(reports, '/music/Library')
            self.assertEqual((reports / 'library.html').read_text(encoding='utf-8'), original)


if __name__ == '__main__':
    unittest.main()
