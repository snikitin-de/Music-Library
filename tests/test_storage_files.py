"""Storage safety checks use temporary fixtures, never the user's music."""
import os
import contextlib
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path, PureWindowsPath
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import storage_files
from storage_files import ManagedStorage


class ManagedStorageTests(unittest.TestCase):
    def test_cleanup_failure_keeps_successful_file_result_and_returns_warning(self):
        source=self.fixture('Artist/Album/Track.flac')
        real_log=self.store.log
        def denied_cleanup(action,*args):
            if action=='storage_remove_empty_dir':raise PermissionError('cleanup log denied')
            real_log(action,*args)
        self.store.log=denied_cleanup
        result=self.execute(self.body(file='Artist/Album/Track.flac',action='delete'))
        self.assertEqual(result['status'],'deleted');self.assertFalse(source.exists())
        self.assertTrue(source.parent.is_dir());self.assertIn('denied',result['cleanup_warning'])

    @unittest.skipUnless(os.name=='nt','Windows directory disposition')
    def test_file_created_during_cleanup_prevents_directory_deletion(self):
        source=self.fixture('Artist/Album/Track.flac')
        sidecar=source.parent/'new.txt'
        real_delete=storage_files._WindowsFileLease.delete
        def race(lease):
            if lease.directory and lease.path==source.parent:sidecar.write_bytes(b'keep')
            return real_delete(lease)
        with patch.object(storage_files._WindowsFileLease,'delete',race):
            result=self.execute(self.body(file='Artist/Album/Track.flac',action='delete'))
        self.assertEqual(result['status'],'deleted');self.assertEqual(sidecar.read_bytes(),b'keep')
        self.assertTrue(source.parent.is_dir());self.assertTrue(self.quarantine.is_dir())

    def test_success_removes_only_empty_source_ancestors_and_keeps_storage_roots(self):
        for action in ['delete','trash']:
            source=self.fixture('Artist/Album/Track.flac')
            self.execute(self.body(file='Artist/Album/Track.flac',action=action))
            self.assertFalse(source.parent.exists())
            self.assertFalse((self.quarantine/'Artist').exists())
            self.assertTrue(self.quarantine.is_dir())
        source=self.fixture('Artist/Album/Track.flac')
        sidecar=self.fixture('Artist/Album/cover.jpg',b'cover')
        self.execute(self.body(file='Artist/Album/Track.flac',action='delete'))
        self.assertEqual(sidecar.read_bytes(),b'cover')
        self.assertTrue(source.parent.is_dir())

    def test_preview_or_failed_operation_does_not_remove_empty_directories(self):
        source=self.fixture('Artist/Album/Track.flac')
        empty=self.quarantine/'Unrelated';empty.mkdir()
        body=self.body(file='Artist/Album/Track.flac',action='delete')
        plan=self.store.operation(body)
        self.assertTrue(source.parent.exists())
        with self.assertRaises(RuntimeError):self.execute(dict(body,confirm='wrong'),dict(plan,plan_token='wrong'))
        self.assertTrue(source.parent.exists());self.assertTrue(empty.exists())

    def test_windows_handle_path_accepts_unc_root_separator_but_rejects_different_paths(self):
        import ctypes
        lease=storage_files._WindowsFileLease(Path('unused'),Path('unused'))
        lease._ctypes=ctypes
        actual=r'\\?\UNC\TRUENAS\vault_storage'
        def final_path(handle,buffer,size,flags):
            if buffer is None:return len(actual)+1
            buffer.value=actual
            return len(actual)
        lease._api=types.SimpleNamespace(GetFinalPathNameByHandleW=final_path)
        lease._verify_handle_path(1,PureWindowsPath('\\\\TRUENAS\\vault_storage\\'))
        for other in [r'\\TRUENAS\vault_storage_other',r'\\other\vault_storage',r'\\TRUENAS\vault_storage\music']:
            with self.assertRaises(RuntimeError):lease._verify_handle_path(1,PureWindowsPath(other))
        actual=r'\\?\UNC\truenas\vault_storage\music\Trash\song.flac'
        lease._verify_handle_path(1,PureWindowsPath(r'\\TRUENAS\vault_storage\music\Trash\song.flac'))
        with self.assertRaises(RuntimeError):lease._verify_handle_path(1,PureWindowsPath(r'\\TRUENAS\vault_storage\music\Trash\other.flac'))

    def test_batch_reservations_keep_aliasing_destinations_distinct(self):
        self.fixture('a.flac',b'first');self.fixture('a__trash_1.flac',b'second')
        self.trash.mkdir();(self.trash/'a.flac').write_bytes(b'original')
        first_body=self.body(file='a.flac');first=self.store.operation(first_body)
        second_body=self.body(file='a__trash_1.flac',reserved_destinations=['a__trash_1.flac'])
        second=self.store.operation(second_body)
        self.assertEqual(Path(first['destination']).name,'a__trash_1.flac')
        self.assertEqual(Path(second['destination']).name,'a__trash_1__trash_1.flac')
        self.execute(first_body,first);self.execute(second_body,second)
        self.assertEqual((self.trash/'a.flac').read_bytes(),b'original')
        self.assertEqual((self.trash/'a__trash_1.flac').read_bytes(),b'first')
        self.assertEqual((self.trash/'a__trash_1__trash_1.flac').read_bytes(),b'second')

    def test_unreadable_root_is_not_reported_as_an_empty_folder(self):
        with patch('storage_files.os.scandir',side_effect=PermissionError('denied')):
            with self.assertRaisesRegex(RuntimeError,'прочитать'):self.store.list('quarantine')

    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.quarantine = self.base / 'Quarantine'
        self.trash = self.base / 'Trash'
        self.quarantine.mkdir()
        self.events = []
        self.store = ManagedStorage({'quarantine': self.quarantine, 'trash': self.trash},
                                    lambda *event: self.events.append(event))

    def fixture(self, name='Исполнитель/Трек.flac', data=b'audio bytes'):
        path = self.quarantine / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def body(self, file='Исполнитель/Трек.flac', action='trash', **extra):
        return {'storage': 'quarantine', 'file': file, 'action': action, **extra}

    def execute(self, body, plan=None):
        plan = plan or self.store.operation(body)
        confirm = 'DELETE_STORAGE_FILE' if body['action'] == 'delete' else 'MOVE_STORAGE_TO_TRASH'
        return self.store.operation(dict(body, mode='real', confirm=confirm,
                                         plan_token=plan['plan_token']))

    def test_listing_includes_unicode_sidecars_and_missing_root_is_read_only(self):
        track = self.fixture()
        self.fixture('Исполнитель/Трек.lrc', b'lyrics')
        self.fixture('cover.jpg', b'image')
        listing = self.store.list('quarantine')
        self.assertTrue(listing['ok'])
        self.assertEqual(listing['root'], str(self.quarantine))
        self.assertEqual({row['file'] for row in listing['files']},
                         {'Исполнитель/Трек.flac', 'Исполнитель/Трек.lrc', 'cover.jpg'})
        row = next(row for row in listing['files'] if row['format'] == 'FLAC')
        self.assertEqual(row['folder'], 'Исполнитель')
        self.assertEqual(row['name'], 'Трек.flac')
        self.assertEqual(row['path'], str(track))
        self.assertEqual(row['size'], 11)
        self.assertEqual(row['mtime_ns'], track.stat().st_mtime_ns)
        self.assertEqual(self.store.list('trash')['files'], [])
        self.assertFalse(self.trash.exists())

    def test_preview_never_mutates_and_execution_requires_confirmation_and_token(self):
        source = self.fixture()
        body = self.body()
        plan = self.store.operation(body)
        self.assertEqual(plan['status'], 'planned')
        self.assertEqual(plan['destination'], str(self.trash / 'Исполнитель/Трек.flac'))
        self.assertTrue(source.exists())
        self.assertFalse(self.trash.exists())
        for extra in ({}, {'confirm': 'MOVE_STORAGE_TO_TRASH'},
                      {'plan_token': plan['plan_token']},
                      {'confirm': 'DELETE_STORAGE_FILE', 'plan_token': plan['plan_token']},
                      {'confirm': 'MOVE_STORAGE_TO_TRASH', 'plan_token': 'fake'}):
            with self.subTest(extra=extra), self.assertRaises(RuntimeError):
                self.store.operation(dict(body, mode='real', **extra))
        self.assertEqual(source.read_bytes(), b'audio bytes')

    def test_rejects_invalid_paths_types_actions_and_modes(self):
        source = self.fixture()
        invalid = [self.body(file=value) for value in
                   ['../outside.flac', 'a/../../outside', '/outside', 'C:\\outside',
                    'C:outside', '\\\\server\\share\\x', 'a\\..\\outside', '.', '',
                    'Исполнитель', 'Исполнитель/Трек.flac:stream', 'x\x00.flac',
                    'Исполнитель//Трек.flac', 'Исполнитель/./Трек.flac']]
        invalid += [self.body(storage='other'), self.body(mode='REAL'),
                    self.body(mode=None), self.body(action='move'),
                    self.body(storage='trash'), self.body(file=['x']), {}, None]
        for body in invalid:
            with self.subTest(body=body), self.assertRaises(RuntimeError):
                self.store.operation(body)
        self.assertEqual(source.read_bytes(), b'audio bytes')

    def test_private_claim_paths_cannot_be_submitted_as_user_files(self):
        source = self.fixture('.music-storage-private/payload.flac', b'private')
        with self.assertRaises(RuntimeError):
            self.store.operation(self.body(file='.music-storage-private/payload.flac', action='delete'))
        self.assertEqual(source.read_bytes(), b'private')

    def test_retained_recovery_path_is_logged_with_original_source(self):
        source = self.fixture()
        body = self.body(action='delete')
        plan = self.store.operation(body)
        recovery = self.quarantine / '.music-storage-recovery' / 'payload'
        error = RuntimeError('Source name occupied; retained recovery file')
        error.recovery_path = str(recovery)
        with patch.object(self.store, '_delete_verified', side_effect=error), self.assertRaises(RuntimeError):
            self.execute(body, plan)
        self.assertIn(('storage_recovery', str(source), str(recovery), 'preserved'), self.events)
        self.assertTrue(source.exists())

    def test_move_preserves_relative_path_bytes_and_existing_collision(self):
        source = self.fixture()
        existing = self.trash / 'Исполнитель/Трек.flac'
        existing.parent.mkdir(parents=True)
        existing.write_bytes(b'existing')
        result = self.execute(self.body())
        self.assertEqual(result['status'], 'moved')
        destination = Path(result['destination'])
        self.assertNotEqual(destination, existing)
        self.assertEqual(destination.parent, existing.parent)
        self.assertEqual(destination.read_bytes(), b'audio bytes')
        self.assertEqual(existing.read_bytes(), b'existing')
        self.assertFalse(source.exists())
        self.assertFalse(source.parent.exists())
        self.assertEqual([event[3] for event in self.events if event[0]=='storage_trash'], ['planned', 'confirmed', 'moved'])

    def test_delete_only_selected_file_keeps_neighbors_and_removes_empty_directory(self):
        source = self.fixture()
        neighbor = self.fixture('neighbor.txt', b'keep')
        result = self.execute(self.body(action='delete'))
        self.assertEqual(result['status'], 'deleted')
        self.assertEqual(result['destination'], '')
        self.assertFalse(source.exists())
        self.assertFalse(source.parent.exists())
        self.assertEqual(neighbor.read_bytes(), b'keep')
        self.assertFalse(self.trash.exists())
        self.assertEqual([event[3] for event in self.events if event[0]=='storage_delete'], ['planned', 'confirmed', 'deleted'])

    def test_trash_can_delete_but_cannot_move_to_itself(self):
        self.trash.mkdir()
        source = self.trash / 'old.txt'
        source.write_bytes(b'old')
        with self.assertRaises(RuntimeError):
            self.store.operation(self.body(storage='trash', file='old.txt'))
        result = self.execute(self.body(storage='trash', file='old.txt', action='delete'))
        self.assertEqual(result['status'], 'deleted')
        self.assertFalse(source.exists())

    def test_changed_source_and_destination_invalidate_preview(self):
        source = self.fixture()
        body = self.body()
        plan = self.store.operation(body)
        source.write_bytes(b'changed audio')
        with self.assertRaises(RuntimeError):
            self.execute(body, plan)
        plan = self.store.operation(body)
        collision = Path(plan['destination'])
        collision.parent.mkdir(parents=True)
        collision.write_bytes(b'new collision')
        with self.assertRaises(RuntimeError):
            self.execute(body, plan)
        self.assertEqual(source.read_bytes(), b'changed audio')
        self.assertEqual(collision.read_bytes(), b'new collision')

    def test_tokens_do_not_authorize_another_action_file_or_root(self):
        self.fixture()
        other = self.fixture('other.flac', b'other')
        plan = self.store.operation(self.body())
        for body in (self.body(action='delete'), self.body(file='other.flac')):
            with self.assertRaises(RuntimeError):
                self.execute(body, plan)
        self.assertEqual(other.read_bytes(), b'other')
        alternate = self.base / 'OtherTrash'
        changed = ManagedStorage({'quarantine': self.quarantine, 'trash': alternate}, lambda *a: None)
        with self.assertRaises(RuntimeError):
            changed.operation(dict(self.body(), mode='real', confirm='MOVE_STORAGE_TO_TRASH',
                                   plan_token=plan['plan_token']))

    def test_log_failure_prevents_destructive_action(self):
        source = self.fixture()
        plan = self.store.operation(self.body(action='delete'))
        def broken_log(*event):
            raise OSError('log unavailable')
        failing = ManagedStorage({'quarantine': self.quarantine, 'trash': self.trash}, broken_log)
        with self.assertRaises(RuntimeError):
            failing.operation(dict(self.body(action='delete'), mode='real',
                                   confirm='DELETE_STORAGE_FILE', plan_token=plan['plan_token']))
        self.assertTrue(source.exists())

    @unittest.skipUnless(os.name == 'nt', 'Windows handle failure test')
    def test_delete_failure_is_logged_without_changing_file(self):
        source = self.fixture()
        body = self.body(action='delete')
        plan = self.store.operation(body)
        real_delete = storage_files._WindowsFileLease.delete
        def deny_selected(lease):
            if lease.path == source:
                raise PermissionError('file locked')
            return real_delete(lease)
        with patch.object(storage_files._WindowsFileLease, 'delete', deny_selected), self.assertRaises(RuntimeError):
            self.execute(body, plan)
        self.assertEqual(source.read_bytes(), b'audio bytes')
        self.assertEqual([event[3] for event in self.events], ['planned', 'confirmed', 'failed'])

    def test_collision_after_validation_is_never_overwritten(self):
        source = self.fixture()
        body = self.body()
        plan = self.store.operation(body)
        destination = Path(plan['destination'])
        def create_racing_file(*event):
            self.events.append(event)
            if event[3] == 'confirmed':
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(b'concurrent writer')
        racing = ManagedStorage({'quarantine': self.quarantine, 'trash': self.trash}, create_racing_file)
        with self.assertRaises(RuntimeError):
            racing.operation(dict(body, mode='real', confirm='MOVE_STORAGE_TO_TRASH',
                                  plan_token=plan['plan_token']))
        self.assertEqual(destination.read_bytes(), b'concurrent writer')
        self.assertEqual(source.read_bytes(), b'audio bytes')
        self.assertEqual(self.events[-1][3], 'failed')

    @unittest.skipUnless(os.name == 'nt', 'Windows copy failure test')
    def test_failed_cross_volume_copy_removes_only_its_partial_file(self):
        source = self.fixture()
        body = self.body()
        plan = self.store.operation(body)
        destination = Path(plan['destination'])
        def fail_copy(incoming, outgoing):
            outgoing.write(b'partial')
            raise OSError('disk full')
        with patch('storage_files.shutil.copyfileobj', fail_copy), self.assertRaises(RuntimeError):
            self.execute(body, plan)
        self.assertEqual(source.read_bytes(), b'audio bytes')
        self.assertFalse(destination.exists())
        self.assertEqual(self.events[-1][3], 'failed')

    @unittest.skipUnless(os.name == 'nt', 'Windows handle failure test')
    def test_source_unlink_failure_removes_new_copy_and_keeps_source(self):
        source = self.fixture()
        body = self.body()
        plan = self.store.operation(body)
        destination = Path(plan['destination'])
        real_delete = storage_files._WindowsFileLease.delete
        def deny_source(lease):
            if lease.path == source:
                raise PermissionError('source locked')
            return real_delete(lease)
        with patch.object(storage_files._WindowsFileLease, 'delete', deny_source), self.assertRaises(RuntimeError):
            self.execute(body, plan)
        self.assertEqual(source.read_bytes(), b'audio bytes')
        self.assertFalse(destination.exists())
        self.assertEqual(self.events[-1][3], 'failed')

    @unittest.skipUnless(os.name == 'nt', 'Windows copy handle test')
    def test_source_is_protected_from_concurrent_writer_during_copy(self):
        source = self.fixture()
        body = self.body()
        plan = self.store.operation(body)
        destination = Path(plan['destination'])
        def changing_copy(incoming, outgoing):
            outgoing.write(incoming.read())
            source.write_bytes(b'new source content')
        with patch('storage_files.shutil.copyfileobj', changing_copy), self.assertRaises(RuntimeError):
            self.execute(body, plan)
        self.assertEqual(source.read_bytes(), b'audio bytes')
        self.assertFalse(destination.exists())

    def test_root_junctions_and_linked_subdirectories_are_rejected_on_windows(self):
        if os.name != 'nt':
            self.skipTest('Windows junction test')
        outside = self.base / 'outside'
        outside.mkdir()
        target = outside / 'outside.flac'
        target.write_bytes(b'outside')
        linked = self.quarantine / 'junction'
        result = subprocess.run(['cmd', '/c', 'mklink', '/J', str(linked), str(outside)],
                                capture_output=True)
        if result.returncode:
            self.skipTest('Junction creation unavailable')
        listing = self.store.list('quarantine')
        self.assertEqual(listing['files'], [])
        self.assertEqual(listing['skipped'], 1)
        with self.assertRaises(RuntimeError):
            self.store.operation(self.body(file='junction/outside.flac'))
        with self.assertRaises(RuntimeError):
            ManagedStorage({'quarantine': linked, 'trash': self.trash}, lambda *a: None)
        self.assertEqual(target.read_bytes(), b'outside')

    def test_windows_reparse_attribute_is_rejected_without_link_privileges(self):
        source = self.fixture('linked.flac')
        real_lstat = Path.lstat
        def reparse_lstat(path, *args, **kwargs):
            info = real_lstat(path, *args, **kwargs)
            if path == source:
                return types.SimpleNamespace(st_mode=info.st_mode, st_file_attributes=0x400)
            return info
        real_scandir = os.scandir
        @contextlib.contextmanager
        def reparse_scandir(path):
            with real_scandir(path) as entries:
                yield [types.SimpleNamespace(name=entry.name, path=entry.path,
                           stat=lambda *, follow_symlinks=False, original=entry:
                               reparse_lstat(Path(original.path))) for entry in entries]
        with patch.object(Path, 'lstat', reparse_lstat), patch('storage_files.os.scandir', reparse_scandir):
            result = self.store.list('quarantine')
            self.assertEqual(result['files'], [])
            self.assertEqual(result['skipped'], 1)
            with self.assertRaises(RuntimeError):
                self.store.operation(self.body(file='linked.flac'))
        self.assertEqual(source.read_bytes(), b'audio bytes')

    def test_source_change_after_confirmation_is_still_rejected(self):
        source = self.fixture()
        body = self.body(action='delete')
        plan = self.store.operation(body)
        def racing_log(*event):
            self.events.append(event)
            if event[3] == 'confirmed':
                source.write_bytes(b'changed after confirmation')
        racing = ManagedStorage({'quarantine': self.quarantine, 'trash': self.trash}, racing_log)
        with self.assertRaises(RuntimeError):
            racing.operation(dict(body, mode='real', confirm='DELETE_STORAGE_FILE',
                                  plan_token=plan['plan_token']))
        self.assertEqual(source.read_bytes(), b'changed after confirmation')
        self.assertEqual(self.events[-1][3], 'failed')

    @unittest.skipUnless(os.name == 'nt', 'Windows handle sharing test')
    def test_delete_holds_file_and_ancestor_handles_through_final_validation(self):
        source = self.fixture()
        body = self.body(action='delete')
        plan = self.store.operation(body)
        real_verify = storage_files._WindowsFileLease._verify
        attempts = []
        def racing_verify(lease):
            real_verify(lease)
            if lease.path == source:
                for original, replacement in ((source, source.with_name('replaced.flac')),
                                               (source.parent, self.quarantine / 'replaced-folder'),
                                               (self.quarantine, self.base / 'ReplacedRoot')):
                    with self.assertRaises(OSError):
                        original.rename(replacement)
                    attempts.append(original)
                with self.assertRaises(OSError):
                    source.write_bytes(b'unpreviewed replacement')
        with patch.object(storage_files._WindowsFileLease, '_verify', racing_verify):
            result = self.execute(body, plan)
        self.assertEqual(result['status'], 'deleted')
        self.assertFalse(source.exists())
        self.assertGreaterEqual(len(attempts), 3)

    @unittest.skipUnless(os.name == 'nt', 'Windows handle sharing test')
    def test_move_final_source_deletion_uses_locked_handle(self):
        source = self.fixture()
        body = self.body()
        plan = self.store.operation(body)
        real_verify = storage_files._WindowsFileLease._verify
        attempted = []
        def racing_verify(lease):
            real_verify(lease)
            if lease.path == source:
                with self.assertRaises(OSError):
                    source.rename(source.with_name('replacement.flac'))
                attempted.append(True)
        with patch.object(storage_files._WindowsFileLease, '_verify', racing_verify):
            result = self.execute(body, plan)
        self.assertTrue(attempted)
        self.assertEqual(Path(result['destination']).read_bytes(), b'audio bytes')

    @unittest.skipUnless(os.name == 'nt', 'Windows copy handle test')
    def test_cleanup_protects_owned_destination_from_replacement_and_keeps_outside_file(self):
        source = self.fixture()
        body = self.body()
        plan = self.store.operation(body)
        destination = Path(plan['destination'])
        outside = self.base / 'unrelated.flac'
        outside.write_bytes(b'unrelated replacement')
        def replace_copy_before_failure(incoming, outgoing):
            outgoing.write(incoming.read())
            with self.assertRaises(OSError):
                outside.replace(destination)
            with self.assertRaises(OSError):
                destination.parent.rename(self.trash / 'swapped-parent')
            raise OSError('copy failed after attempted replacement')
        with patch('storage_files.shutil.copyfileobj', replace_copy_before_failure):
            with self.assertRaises(RuntimeError):
                self.execute(body, plan)
        self.assertFalse(destination.exists())
        self.assertEqual(outside.read_bytes(), b'unrelated replacement')
        self.assertEqual(source.read_bytes(), b'audio bytes')

    @unittest.skipUnless(os.name == 'nt', 'Windows copy handle test')
    def test_destination_is_protected_until_source_delete_completes(self):
        source = self.fixture()
        body = self.body()
        plan = self.store.operation(body)
        destination = Path(plan['destination'])
        real_delete = storage_files._WindowsFileLease.delete
        attempts = []
        def racing_delete(lease):
            if lease.path == source:
                with self.assertRaises(OSError):
                    destination.write_bytes(b'changed copy')
                with self.assertRaises(OSError):
                    destination.rename(destination.with_name('removed-copy.flac'))
                attempts.append(True)
            return real_delete(lease)
        with patch.object(storage_files._WindowsFileLease, 'delete', racing_delete):
            self.execute(body, plan)
        self.assertEqual(attempts, [True])
        self.assertEqual(destination.read_bytes(), b'audio bytes')
        self.assertFalse(source.exists())

    def test_unsupported_native_deletion_fails_closed_before_any_mutation(self):
        source = self.fixture()
        body = self.body()
        plan = self.store.operation(body)
        with patch('storage_files.WINDOWS_DELETION_SUPPORTED', False):
            with patch('storage_files.storage_posix', None), self.assertRaises(RuntimeError):
                self.execute(body, plan)
        self.assertEqual(source.read_bytes(), b'audio bytes')
        self.assertFalse(self.trash.exists())

    def test_unsafe_roots_are_rejected(self):
        for roots in ({'quarantine': self.quarantine, 'trash': self.quarantine},
                      {'quarantine': self.quarantine, 'trash': self.quarantine / 'Trash'},
                      {'quarantine': Path(self.base.anchor), 'trash': self.trash}):
            with self.subTest(roots=roots), self.assertRaises(RuntimeError):
                ManagedStorage(roots, lambda *a: None)

    def test_links_are_not_listed_followed_or_accepted_as_roots(self):
        outside = self.base / 'outside'
        outside.mkdir()
        target = outside / 'outside.flac'
        target.write_bytes(b'outside')
        linked = self.quarantine / 'linked'
        try:
            linked.symlink_to(outside, target_is_directory=True)
        except OSError as error:
            self.skipTest(f'Symlinks not available: {error}')
        (self.quarantine / 'linked.flac').symlink_to(target)
        listing = self.store.list('quarantine')
        self.assertEqual(listing['files'], [])
        self.assertEqual(listing['skipped'], 2)
        for relative in ('linked/outside.flac', 'linked.flac'):
            with self.assertRaises(RuntimeError):
                self.store.operation(self.body(file=relative))
        with self.assertRaises(RuntimeError):
            ManagedStorage({'quarantine': linked, 'trash': self.trash}, lambda *a: None)
        self.assertEqual(target.read_bytes(), b'outside')


if __name__ == '__main__':
    unittest.main()
