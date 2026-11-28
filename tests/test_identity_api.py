import json
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import report_server as server
from generate_html_report import build_payload, render_html
from scan_progress import ProgressStore
from audio_identity import signature


class IdentityApiTests(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.library=self.root/'Library'; self.library.mkdir()
        self.file=self.library/'Artist - Song.wav'
        with wave.open(str(self.file),'wb') as audio:
            audio.setnchannels(1);audio.setsampwidth(2);audio.setframerate(8000);audio.writeframes(b'\0\0'*8000)
        self.enterContext(patch.multiple(server, REPORT_HTML=self.root/'library.html', AUDIO_IDENTITY_JSON=self.root/'audio_identity.json',
            _IDENTITY_PROGRESS=ProgressStore(),_IDENTITY_CANCEL={},_REPORT_CACHE={},library_path=Mock(return_value=str(self.library))))
        track={'path':str(self.file),'name':self.file.name,'tags':[]}
        server.REPORT_HTML.write_text(render_html(build_payload([],{'path':str(self.library),'tracks':[track]})),encoding='utf-8')

    def post(self, path, body, origin=None):
        handler=Mock(path=path,headers={'Host':'localhost'})
        if origin:handler.headers['Origin']=origin
        handler.read_json.return_value=body
        server.ReportHandler.handle_post(handler)
        return handler.send_json.call_args.args

    def test_local_audit_is_saved_in_json_csv_and_html_without_modifying_audio(self):
        before=self.file.read_bytes()
        with patch('audio_identity.fingerprint',return_value=(1,b'fp','digest')):
            status,result=self.post('/api/identity-audit',{'scope':'single','files':[str(self.file)],'method':'local','progress_id':'test-identity-api-0001'})
        self.assertEqual(status,200,result)
        self.assertEqual(result['processed'],1)
        self.assertFalse(result['rows'][0]['checked'])
        self.assertEqual(self.file.read_bytes(),before)
        self.assertEqual(json.loads(server.AUDIO_IDENTITY_JSON.read_text(encoding='utf-8'))['files'][str(self.file.resolve())]['method'],'local')
        self.assertTrue(server.AUDIO_IDENTITY_JSON.with_suffix('.csv').exists())
        self.assertEqual(server.read_payload()['library']['tracks'][0]['identity']['version'],2)
        self.assertEqual(server._IDENTITY_PROGRESS.snapshot('test-identity-api-0001')['status'],'completed')

    def test_external_origin_network_without_consent_and_invalid_scope_do_not_run_recognition(self):
        body={'scope':'single','files':[str(self.file)],'method':'combined','progress_id':'test-identity-api-0002'}
        with patch('audio_identity.fingerprint') as recognize:
            status,_=self.post('/api/identity-audit',body,'https://unrelated.example')
            self.assertEqual(status,403)
            status,_=self.post('/api/identity-audit',body)
            self.assertEqual(status,400)
            status,_=self.post('/api/identity-audit',{**body,'method':'local','progress_id':'test-identity-api-0003','files':[str(self.file),str(self.file)]})
            self.assertEqual(status,400)
            recognize.assert_not_called()
        self.assertFalse(server.AUDIO_IDENTITY_JSON.exists())

    def test_rename_route_rejects_external_origin_and_files_outside_report(self):
        before=self.file.read_bytes()
        body={'scope':'single','files':[str(self.file)],'name':'New.wav','mode':'real','confirm':'RENAME_IDENTITY_FILE'}
        status,_=self.post('/api/identity-rename',body,'https://unrelated.example')
        self.assertEqual(status,403)
        outside=self.root/'outside.wav';outside.write_bytes(before)
        status,_=self.post('/api/identity-rename',{**body,'files':[str(outside)]})
        self.assertEqual(status,400);self.assertEqual(outside.read_bytes(),before)
        self.assertEqual(self.file.read_bytes(),before)

    def test_recognized_apply_route_requires_report_evidence_and_rejects_external_origin(self):
        before=self.file.read_bytes()
        body={'scope':'single','files':[str(self.file)],'mode':'real','confirm':'APPLY_RECOGNIZED_IDENTITY','plan_token':'invalid'}
        for origin in ['https://unrelated.example','file://localhost']:
            status,_=self.post('/api/identity-apply',body,origin);self.assertEqual(status,403)
        status,_=self.post('/api/identity-apply',body);self.assertEqual(status,400)
        self.assertEqual(self.file.read_bytes(),before)

    def test_trash_moves_a_mismatch_to_sibling_trash_and_updates_persistent_findings(self):
        original=self.file.read_bytes()
        with patch.multiple(server,REPORT_CSV=self.root/'duplicates.csv',REVIEW_CSV=self.root/'review.csv',FILE_ACTIONS_CSV=self.root/'file_actions.csv'):
            server.write_duplicate_rows([])
            payload=server.read_payload();track=payload['library']['tracks'][0];sig=signature(self.file)
            track.update(file_signature=sig,identity={'version':2,'signature':sig,'status':'mismatch','checked':True,'recognized_artist':'Other','recognized_title':'Other Song'})
            server.REPORT_HTML.write_text(server.render_html(payload),encoding='utf-8')
            server.identity_results()
            status,result=self.post('/api/trash-file',{'file':str(self.file),'mode':'real','confirm':'MOVE_TO_TRASH'})
            self.assertEqual(status,200,result)
            self.assertFalse(self.file.exists());self.assertEqual(Path(result['destination']).read_bytes(),original)
            self.assertEqual(Path(result['destination']).parent,self.root/'Trash')
            saved=json.loads((self.root/'identity_findings.json').read_text(encoding='utf-8'))
            self.assertEqual(next(iter(saved['libraries'].values()))['items'],{})

    def test_library_audit_needs_no_client_file_list_and_checks_the_entire_report(self):
        second = self.library/'Another Song.wav'
        second.write_bytes(self.file.read_bytes())
        payload = server.read_payload()
        payload['library']['tracks'].append({'path':str(second),'name':second.name,'tags':[]})
        server.REPORT_HTML.write_text(render_html(payload),encoding='utf-8')
        server._REPORT_CACHE.clear()
        with patch('audio_identity.fingerprint',return_value=(1,b'fp','digest')):
            status,result=self.post('/api/identity-audit',{'scope':'library','method':'local','progress_id':'test-identity-library-0001'})
        self.assertEqual(status,200,result)
        self.assertEqual(result['processed'],2)
        self.assertEqual({row['path'] for row in result['rows']},{str(self.file),str(second)})

    def test_hidden_file_stays_hidden_after_rebuilt_report_and_audit_until_restored(self):
        original=self.file.read_bytes()
        status,result=self.post('/api/identity-review',{'action':'hide','files':[str(self.file)]})
        self.assertEqual(status,200,result);self.assertTrue(result['rows'][0]['identity_dismissed'])
        fresh=build_payload([],{'path':str(self.library),'tracks':[{'path':str(self.file),'name':self.file.name,'tags':[]}]})
        server.REPORT_HTML.write_text(render_html(fresh),encoding='utf-8')
        self.assertTrue(server.identity_results()[0]['identity_dismissed'])
        with patch('audio_identity.fingerprint',return_value=(1,b'fp','digest')):
            status,result=self.post('/api/identity-audit',{'scope':'library','method':'local','progress_id':'test-hidden-audit-0001'})
        self.assertEqual(status,200,result);self.assertTrue(result['rows'][0]['identity_dismissed'])
        status,result=self.post('/api/identity-review',{'action':'restore','files':[str(self.file)]})
        self.assertEqual(status,200,result);self.assertFalse(result['rows'][0]['identity_dismissed'])
        self.assertEqual(self.file.read_bytes(),original)

    def test_artist_review_previews_and_hides_only_confirmed_matching_records(self):
        second=self.library/'Other.wav';second.write_bytes(self.file.read_bytes())
        third=self.library/'Different.wav';third.write_bytes(self.file.read_bytes())
        tracks=[]
        for path,title,recognized in [(self.file,'Song (Radio Edit)','Song'),(second,'Other - 2019 Remaster','Other'),(third,'Different','Wrong')]:
            sig=signature(path)
            tracks.append({'path':str(path),'file_signature':sig,'identity':{'version':2,'signature':sig,'status':'uncertain','checked':True,'metadata':{'artist':'Artist','title':title},'recognized_artist':'Artist','recognized_title':recognized}})
        server.REPORT_HTML.write_text(render_html(build_payload([],{'path':str(self.library),'tracks':tracks})),encoding='utf-8')
        body={'action':'artist','anchor':str(self.file),'preview':True}
        status,preview=self.post('/api/identity-review',body)
        self.assertEqual(status,200,preview);self.assertEqual(preview['files'],[str(self.file),str(second)])
        status,_=self.post('/api/identity-review',{**body,'preview':False,'files':preview['files']})
        self.assertEqual(status,400)
        status,result=self.post('/api/identity-review',{**body,'preview':False,'files':preview['files'],'confirm':'HIDE_IDENTITY_ARTIST'})
        self.assertEqual(status,200,result);self.assertEqual(result['changed'],preview['files'])
        self.assertEqual([row['identity_dismissed'] for row in result['rows']],[True,True,False])

    def test_review_rejects_external_origins_unknown_paths_and_multiple_single_files(self):
        body={'action':'hide','files':[str(self.file)]}
        status,_=self.post('/api/identity-review',body,'https://unrelated.example');self.assertEqual(status,403)
        for files in [[str(self.file),'outside'],['outside']]:
            status,_=self.post('/api/identity-review',{**body,'files':files});self.assertEqual(status,400)
        self.assertFalse((self.root/'identity_review.json').exists())

    def test_restore_hidden_records_requires_confirmation_and_does_not_touch_audio(self):
        second=self.library/'Second.wav';second.write_bytes(self.file.read_bytes())
        before={path:path.read_bytes() for path in (self.file,second)}
        tracks=[{'path':str(path),'name':path.name,'tags':[]} for path in before]
        server.REPORT_HTML.write_text(render_html(build_payload([],{'path':str(self.library),'tracks':tracks})),encoding='utf-8')
        for path in before:
            status,_=self.post('/api/identity-review',{'action':'hide','files':[str(path)]});self.assertEqual(status,200)
        body={'action':'restore_all','files':[str(path) for path in before]}
        status,_=self.post('/api/identity-review',body);self.assertEqual(status,400)
        self.assertTrue(all(row['identity_dismissed'] for row in server.identity_results()))
        status,_=self.post('/api/identity-review',{**body,'files':['outside'],'confirm':'RESTORE_IDENTITY_EXCLUSIONS'});self.assertEqual(status,400)
        status,result=self.post('/api/identity-review',{**body,'confirm':'RESTORE_IDENTITY_EXCLUSIONS'})
        self.assertEqual(status,200,result);self.assertFalse(any(row['identity_dismissed'] for row in result['rows']))
        self.assertEqual({path:path.read_bytes() for path in before},before)
