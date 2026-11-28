import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import report_server as server
from generate_html_report import build_payload, render_html
from test_report_interface import Elements


class StorageApiTests(unittest.TestCase):
    def test_audio_streams_exact_storage_file_and_range_without_library_fallback(self):
        import io
        from urllib.parse import quote
        with tempfile.TemporaryDirectory() as temporary:
            base=Path(temporary);library=base/'Library';library.mkdir();(library/'song.flac').write_bytes(b'wrong library track')
            with patch.object(server,'library_path',return_value=str(library)),patch.object(server,'resolve_audio_path',return_value=library/'song.flac') as fallback:
                for folder in ['Quarantine','Trash']:
                    source=base/folder/'Artist'/'song.flac';source.parent.mkdir(parents=True);source.write_bytes(b'0123456789')
                    handler=Mock(path='/api/audio?file='+quote(str(source)),headers={'Range':'bytes=2-5'},wfile=io.BytesIO())
                    server.send_audio_file(handler)
                    handler.send_response.assert_called_once_with(206);self.assertEqual(handler.wfile.getvalue(),b'2345');fallback.assert_not_called()
                    handler=Mock(path='/api/audio?file='+quote(str(source)),headers={},wfile=io.BytesIO());server.send_audio_file(handler,head_only=True)
                    handler.send_response.assert_called_once_with(200);self.assertEqual(handler.wfile.getvalue(),b'')
                missing=base/'Trash'/'missing.flac'
                handler=Mock(path='/api/audio?file='+quote(str(missing)),headers={},wfile=io.BytesIO());server.send_audio_file(handler)
                handler.send_error.assert_called_once();fallback.assert_not_called()
                escaping=base/'Trash'/'..'/'Library'/'song.flac'
                handler=Mock(path='/api/audio?file='+quote(str(escaping)),headers={},wfile=io.BytesIO());server.send_audio_file(handler)
                handler.send_error.assert_called_once();fallback.assert_not_called()

    def test_storage_cover_reads_exact_managed_file_and_rejects_traversal(self):
        with tempfile.TemporaryDirectory() as temporary:
            base=Path(temporary);library=base/'Library';library.mkdir();q=base/'Quarantine';q.mkdir()
            song=q/'song.flac';song.write_bytes(b'audio')
            with patch.object(server,'library_path',return_value=str(library)),patch.object(server,'embedded_cover_bytes',return_value=(True,b'image','image/jpeg')) as cover,patch.object(server,'resolve_audio_path') as fallback:
                handler=Mock(path='/api/cover?storage=quarantine&file=song.flac');server.send_cover_file(handler)
                handler.send_response.assert_called_once_with(200);handler.wfile.write.assert_called_once_with(b'image');cover.assert_called_once_with(song);fallback.assert_not_called()
                cover.reset_mock();handler=Mock(path='/api/cover?storage=quarantine&file=../Library/outside.flac');server.send_cover_file(handler)
                self.assertEqual(handler.send_error.call_args.args[0],403);cover.assert_not_called();fallback.assert_not_called()

    def test_storage_metadata_reads_tags_without_changes_and_invalidates_cache(self):
        import wave
        from mutagen.wave import WAVE
        from mutagen.id3 import TIT2,TPE1,TALB
        with tempfile.TemporaryDirectory() as temporary:
            base=Path(temporary);library=base/'Library';library.mkdir();q=base/'Quarantine';q.mkdir()
            song=q/'song.wav'
            with wave.open(str(song),'wb') as audio:
                audio.setnchannels(1);audio.setsampwidth(2);audio.setframerate(8000);audio.writeframes(b'\0\0'*8000)
            audio=WAVE(song);audio.add_tags();audio.tags.add(TIT2(encoding=3,text=['Название']));audio.tags.add(TPE1(encoding=3,text=['Исполнитель']));audio.tags.add(TALB(encoding=3,text=['Альбом']));audio.save()
            before=song.read_bytes()
            with patch.object(server,'library_path',return_value=str(library)):
                first=server.storage_file_metadata('quarantine','song.wav')['track']
                self.assertEqual(song.read_bytes(),before);self.assertEqual(first['duration'],1)
                self.assertIn({'label':'исполнитель','value':'Исполнитель','kind':'artist'},first['tags'])
                with patch.object(server,'track_payload_from_file',side_effect=AssertionError('cached metadata was parsed twice')):
                    self.assertEqual(server.storage_file_metadata('quarantine','song.wav')['track'],first)
                audio=WAVE(song);audio.tags.add(TIT2(encoding=3,text=['Новое название']));audio.save()
                second=server.storage_file_metadata('quarantine','song.wav')['track']
                self.assertTrue(any(tag.get('value')=='Новое название' for tag in second['tags']))
                with self.assertRaises(RuntimeError):server.storage_file_metadata('quarantine','../Library/song.wav')

    def test_real_move_and_delete_are_limited_to_managed_sibling_folders(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);library=root/'Library';library.mkdir()
            source=root/'Quarantine'/'Artist'/'song.flac';source.parent.mkdir(parents=True);source.write_bytes(b'test audio')
            with patch.object(server,'library_path',return_value=str(library)), patch.object(server,'FILE_ACTIONS_CSV',root/'actions.csv'):
                rows=server.list_storage_files('quarantine')['files']
                self.assertEqual(len(rows),1)
                body={'storage':'quarantine','file':rows[0]['file'],'action':'trash'}
                plan=server.storage_operation(body)
                with self.assertRaises(RuntimeError):server.storage_operation({**body,'mode':'real','plan_token':plan['plan_token']})
                result=server.storage_operation({**body,'mode':'real','plan_token':plan['plan_token'],'confirm':'MOVE_STORAGE_TO_TRASH'})
                destination=Path(result['destination'])
                self.assertEqual(destination.read_bytes(),b'test audio');self.assertFalse(source.exists())
                self.assertEqual(server.list_storage_files('quarantine')['files'],[])
                row=server.list_storage_files('trash')['files'][0]
                body={'storage':'trash','file':row['file'],'action':'delete'}
                plan=server.storage_operation(body)
                result=server.storage_operation({**body,'mode':'real','plan_token':plan['plan_token'],'confirm':'DELETE_STORAGE_FILE'})
                self.assertEqual(result['status'],'deleted');self.assertFalse(destination.exists())
                self.assertTrue(library.is_dir());self.assertIn('deleted',(root/'actions.csv').read_text(encoding='utf-8-sig'))

    def test_storage_alias_cannot_be_the_library_itself(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);library=root/'Library';library.mkdir()
            with patch.object(server,'library_path',return_value=str(library)),patch.object(server,'quarantine_path',return_value=str(library)):
                with self.assertRaises(RuntimeError):server.storage_manager()

    def test_pages_and_sidebar_links_use_separate_storage_lists(self):
        document=render_html(build_payload([],{'path':'D:/Music/Library','tracks':[]}))
        parsed=Elements(document)
        self.assertTrue({'quarantine','trash'}.issubset(parsed.pages))
        for storage in ['quarantine','trash']:
            self.assertTrue(any(a.get('href')=='#'+storage for _,a in parsed.elements))
            ids={a.get('id') for _,a in parsed.pages[storage]}
            self.assertTrue({storage+'List',storage+'Search',storage+'Pagination'}.issubset(ids))

    def handler(self,path,body=None,origin=None):
        headers={'Host':'localhost','Content-Type':'application/json','Content-Length':str(len(json.dumps(body or {}).encode('utf-8')))}
        if origin:headers['Origin']=origin
        handler=Mock(path=path,headers=headers)
        handler.read_json.return_value=body or {}
        return handler

    def test_list_endpoint_selects_only_configured_storage(self):
        handler=self.handler('/api/storage-files?storage=trash')
        listing={'ok':True,'storage':'trash','root':'Trash','files':[],'skipped':0}
        with patch.object(server,'list_storage_files',return_value=listing,create=True) as listing_call:
            server.ReportHandler.do_GET(handler)
        listing_call.assert_called_once_with('trash')
        self.assertEqual(handler.send_json.call_args.args,(200,listing))

    def test_operation_endpoint_passes_confirmed_body_and_rejects_foreign_origin(self):
        body={'storage':'quarantine','file':'Artist/song.flac','action':'trash','mode':'real','confirm':'MOVE_STORAGE_TO_TRASH','plan_token':'plan'}
        with patch.object(server,'storage_operation',return_value={'ok':True,'status':'moved'},create=True) as operation:
            handler=self.handler('/api/storage-operation',body)
            server.ReportHandler.handle_post(handler)
            operation.assert_called_once_with(body)
            self.assertEqual(handler.send_json.call_args.args[0],200)
            operation.reset_mock()
            foreign=self.handler('/api/storage-operation',body,'https://foreign.example')
            server.ReportHandler.handle_post(foreign)
            self.assertEqual(foreign.send_json.call_args.args[0],403)
            operation.assert_not_called()

    def test_operation_rejects_non_json_and_oversized_body_before_any_file_access(self):
        with patch.object(server,'storage_operation',create=True) as operation:
            handler=self.handler('/api/storage-operation')
            handler.headers['Content-Type']='text/plain'
            server.ReportHandler.handle_post(handler)
            self.assertEqual(handler.send_json.call_args.args[0],415)
            handler=self.handler('/api/storage-operation')
            handler.headers['Content-Length']=str(server.MAX_REQUEST_BYTES+1)
            server.ReportHandler.handle_post(handler)
            self.assertEqual(handler.send_json.call_args.args[0],413)
            operation.assert_not_called()
