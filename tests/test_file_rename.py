import csv
import json
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import report_server as server
from audio_identity import VERSION, signature
from generate_html_report import build_payload
from report_user_state import ReportUserState


class FileRenameTests(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.library=self.root/'Library';self.library.mkdir()
        self.source=self.library/'Old.wav'
        with wave.open(str(self.source),'wb') as audio:
            audio.setnchannels(1);audio.setsampwidth(2);audio.setframerate(8000);audio.writeframes(b'\0\0'*800)
        self.original=self.source.read_bytes()
        self.enterContext(patch.multiple(server,REPORT_HTML=self.root/'library.html',REPORT_CSV=self.root/'duplicates.csv',
            REVIEW_CSV=self.root/'duplicates_needs_review.csv',FILE_ACTIONS_CSV=self.root/'file_actions.csv',
            AUDIO_IDENTITY_JSON=self.root/'audio_identity.json',_REPORT_CACHE={},_AUDIO_PATH_CACHE={}))
        self.evidence={'version':VERSION,'signature':signature(self.source),'status':'mismatch','checked':True,'recognized_artist':'Other','metadata':{'artist':'Artist','title':'Song'}}
        track={'path':str(self.source),'name':self.source.name,'file_signature':signature(self.source),'identity':self.evidence,'tags':[]}
        server.REPORT_HTML.write_text(server.render_html(build_payload([],{'path':str(self.library),'tracks':[track]})),encoding='utf-8')
        server.AUDIO_IDENTITY_JSON.write_text(json.dumps({'files':{str(self.source):self.evidence}}),encoding='utf-8')
        self.body={'scope':'single','files':[str(self.source)],'name':'Новое имя.wav'}

    def test_preview_confirmation_validation_and_no_overwrite(self):
        result=server.rename_identity_file(self.body)
        self.assertEqual(result['status'],'planned');self.assertTrue(self.source.exists())
        for body in [dict(self.body,mode='real'),dict(self.body,scope='filtered'),dict(self.body,files=[str(self.source)]*2),
                     *[dict(self.body,name=name) for name in ['../outside.wav','a/b.wav','C:\\bad.wav','bad.mp3','CON.wav','bad?.wav','bad.wav ']]]:
            with self.assertRaises(RuntimeError):server.rename_identity_file(body)
            self.assertEqual(self.source.read_bytes(),self.original)
        destination=self.library/self.body['name'];destination.write_bytes(b'existing')
        with self.assertRaises(RuntimeError):server.rename_identity_file(dict(self.body,mode='real',confirm='RENAME_IDENTITY_FILE'))
        self.assertEqual(destination.read_bytes(),b'existing')

    def test_rename_preserves_audio_and_evidence_updates_reports_and_can_be_reversed(self):
        with server.REPORT_CSV.open('w',newline='',encoding='utf-8') as output:
            writer=csv.DictWriter(output,fieldnames=['duplicate_group','kept_file','moved_file','reason','kept_quality','moved_quality'])
            writer.writeheader();writer.writerow({'duplicate_group':'1','kept_file':str(self.source),'moved_file':str(self.source)})
        review=self.root/'identity_review.json'
        server.IdentityReviewStore(review).change(str(self.library),[{'path':str(self.source)}],[str(self.source)],True,'single')
        player=self.root/'player-library.json'
        player.write_text(json.dumps({'version':1,'playlistsRevision':1,'playlists':[{'tracks':[{'path':str(self.source),'name':'Old.wav'}]}],'history':[{'path':str(self.source)}]}),encoding='utf-8')
        result=server.rename_identity_file(dict(self.body,mode='real',confirm='RENAME_IDENTITY_FILE'))
        destination=Path(result['destination'])
        self.assertFalse(self.source.exists());self.assertEqual(destination.read_bytes(),self.original)
        row=server.identity_results()[0]
        self.assertEqual(row['path'],str(destination));self.assertEqual(row['status'],'mismatch');self.assertTrue(row['identity_dismissed'])
        self.assertEqual(json.loads(server.AUDIO_IDENTITY_JSON.read_text(encoding='utf-8'))['files'][str(destination)],{**self.evidence,'identity_retained':True})
        self.assertTrue(row['identity_retained'])
        self.assertNotIn(str(self.source),server.REPORT_CSV.read_text(encoding='utf-8'))
        saved=json.loads(player.read_text(encoding='utf-8'));self.assertEqual(saved['playlists'][0]['tracks'][0]['path'],str(destination));self.assertEqual(saved['playlistsRevision'],2)
        self.assertEqual(saved['history'][0]['path'],str(destination))
        server.rename_identity_file(dict(self.body,files=[str(destination)],name='Old.wav',mode='real',confirm='RENAME_IDENTITY_FILE'))
        self.assertEqual(self.source.read_bytes(),self.original)
        self.assertIn('renamed',server.FILE_ACTIONS_CSV.read_text(encoding='utf-8-sig'))

    def test_new_matching_audit_does_not_remove_manually_renamed_review_item(self):
        from audio_identity import public_result
        from identity_service import run_audit
        result=server.rename_identity_file(dict(self.body,mode='real',confirm='RENAME_IDENTITY_FILE'))
        destination=Path(result['destination']);payload=server.read_payload()
        def matching(path,method,**kwargs):
            return {'version':VERSION,'signature':signature(path),'method':method,'checked':True,'status':'match','metadata':{'artist':'Artist','title':'Song'}}
        run_audit({'scope':'single','files':[str(destination)],'method':'local','force':True},payload,self.library,server.AUDIO_IDENTITY_JSON,checker=matching)
        row=public_result(payload['library']['tracks'][0])
        self.assertEqual(row['status'],'match');self.assertTrue(row['identity_retained'])

    def test_failed_report_update_restores_source_and_report_files(self):
        before=server.REPORT_HTML.read_bytes();cache=server.AUDIO_IDENTITY_JSON.read_bytes()
        with patch.object(server,'render_html',side_effect=OSError('report unavailable')):
            with self.assertRaises(OSError):server.rename_identity_file(dict(self.body,mode='real',confirm='RENAME_IDENTITY_FILE'))
        self.assertEqual(self.source.read_bytes(),self.original)
        self.assertFalse((self.library/self.body['name']).exists())
        self.assertEqual(server.REPORT_HTML.read_bytes(),before);self.assertEqual(server.AUDIO_IDENTITY_JSON.read_bytes(),cache)

    def test_rename_preserves_the_recorded_play_when_reimporting_history(self):
        state = ReportUserState(self.root)
        state.update({"action": "listen", "entry": {
            "path": str(self.source), "title": "Song", "artist": "Artist", "playedAt": 100,
        }})
        with patch.object(server, "render_html", side_effect=OSError("report unavailable")):
            with self.assertRaises(OSError):
                server.rename_identity_file(dict(self.body, mode="real", confirm="RENAME_IDENTITY_FILE"))
        self.assertEqual(state.listening_summary(0, 200)["tracks"][0]["path"], str(self.source))

        result = server.rename_identity_file(dict(self.body, mode="real", confirm="RENAME_IDENTITY_FILE"))
        state.update({"action": "import", "backup": {
            "version": 1, "playlists": [], "history": state.read()["history"],
        }})
        summary = state.listening_summary(0, 200)
        self.assertEqual(summary["plays"], 1)
        self.assertEqual(summary["tracks"][0]["path"], result["destination"])
