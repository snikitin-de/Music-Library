import json
import sys
import tempfile
import unittest
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from audio_identity import IdentityStore, signature
from identity_service import run_audit, correction_copy


class IdentityServiceTests(unittest.TestCase):
    def test_only_top_level_storage_is_excluded_not_nested_album_names(self):
        from identity_service import validate_scope, STORAGE
        for name in STORAGE:
            nested=self.library/'Artist'/name/'song.wav';nested.parent.mkdir(parents=True);nested.write_bytes(self.source.read_bytes())
            payload={'library':{'tracks':[{'path':str(nested)}]}}
            self.assertEqual(validate_scope({'scope':'library'},payload,self.library)[0][1],nested.resolve())
            managed=self.library/name/'song.wav';managed.parent.mkdir();managed.write_bytes(self.source.read_bytes())
            payload['library']['tracks']=[{'path':str(managed)}]
            with self.assertRaises(RuntimeError):validate_scope({'scope':'library'},payload,self.library)

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.library = self.root / 'Library'
        self.library.mkdir()
        self.source = self.library / 'song.wav'
        with wave.open(str(self.source), 'wb') as audio:
            audio.setnchannels(1); audio.setsampwidth(2); audio.setframerate(8000); audio.writeframes(b'\0\0'*8000)
        self.payload = {'library':{'tracks':[{'path':str(self.source),'name':'song.wav','tags':[]}]}}
        self.store = self.root / 'reports' / 'audio_identity.json'

    def body(self, **extra):
        return {'scope':'single','files':[str(self.source)],'method':'local', **extra}

    def test_all_paths_and_scope_are_validated_before_recognition(self):
        called = []
        def checker(*args, **kwargs):
            called.append(args); return {}
        for body in [self.body(files=[str(self.source),str(self.root/'outside.wav')]), self.body(scope='all'),
                     self.body(method='combined'), self.body(files=[str(self.root/'outside.wav')])]:
            with self.subTest(body=body), self.assertRaises(RuntimeError):
                run_audit(body, self.payload, self.library, self.store, checker=checker)
        self.assertEqual(called, [])
        self.assertFalse(self.store.exists())

    def test_audit_keeps_audio_unchanged_and_saves_signature_and_local_conflicts(self):
        before = self.source.read_bytes()
        def checker(path, method, **kwargs):
            return {'status':'unchecked','checked':False,'reasons':[],'method':method,'version':2,
                    'signature':signature(path),'fingerprint':'same','metadata':{'artist':'One','title':'Song'}}
        result = run_audit(self.body(), self.payload, self.library, self.store, checker=checker)
        self.assertEqual(result['processed'], 1)
        self.assertEqual(self.source.read_bytes(), before)
        self.assertTrue(self.store.with_suffix('.csv').exists())
        self.assertIn('file_signature', self.payload['library']['tracks'][0])

    def test_library_audit_uses_every_current_report_file_instead_of_client_selection(self):
        second = self.library / 'two.wav'
        second.write_bytes(self.source.read_bytes())
        self.payload['library']['tracks'].append({'path':str(second)})
        checked = []
        def checker(path, method, **kwargs):
            checked.append(path)
            return {'status':'unchecked','method':method,'signature':signature(path),'version':2}
        result = run_audit({'scope':'library','method':'local','files':[str(self.source)]},
                           self.payload, self.library, self.store, checker=checker)
        self.assertEqual(checked, [self.source.resolve(), second.resolve()])
        self.assertEqual(result['processed'], 2)

    def test_cancel_preserves_completed_results_and_does_not_check_next_file(self):
        second = self.library / 'two.wav'; second.write_bytes(self.source.read_bytes())
        self.payload['library']['tracks'].append({'path':str(second)})
        count = []
        def checker(path, method, **kwargs):
            count.append(path)
            return {'status':'unchecked','method':method,'signature':signature(path),'version':2}
        result = run_audit(self.body(scope='filtered',files=[str(self.source),str(second)]), self.payload, self.library, self.store,
                           checker=checker, cancelled=lambda:bool(count))
        self.assertTrue(result['cancelled'])
        self.assertEqual(len(count), 1)
        self.assertEqual(len(json.loads(self.store.read_text(encoding='utf-8'))['files']), 1)

    def test_correction_requires_fresh_evidence_confirmation_and_creates_only_a_copy(self):
        evidence = {'status':'mismatch','checked':True,'version':2,'signature':signature(self.source),
                    'recognized_artist':'Artist','recognized_title':'Song','metadata':{'artist':'Wrong','title':'Other'}}
        IdentityStore(self.store).put(str(self.source), evidence)
        body = self.body(mode='dry-run', album='Album')
        before = self.source.read_bytes()
        preview = correction_copy(body, self.payload, self.library, self.store)
        self.assertFalse(Path(preview['destination']).exists())
        with self.assertRaises(RuntimeError):
            correction_copy({**body,'mode':'real'}, self.payload, self.library, self.store)
        copied = correction_copy({**body,'mode':'real','confirm':'CREATE_CORRECTED_COPY'}, self.payload, self.library, self.store)
        self.assertEqual(self.source.read_bytes(), before)
        self.assertTrue(Path(copied['destination']).is_file())
        from beets.library import Item
        item = Item.from_path(copied['destination'])
        self.assertEqual((item.artist,item.title,item.album), ('Artist','Song','Album'))
        self.assertTrue((self.store.parent/'identity_actions.csv').exists())
        second=correction_copy({**body,'mode':'real','confirm':'CREATE_CORRECTED_COPY'},self.payload,self.library,self.store)
        self.assertNotEqual(second['destination'],copied['destination'])
        self.assertTrue(Path(copied['destination']).is_file())
        self.source.write_bytes(b'changed')
        with self.assertRaises(RuntimeError):
            correction_copy(body, self.payload, self.library, self.store)
