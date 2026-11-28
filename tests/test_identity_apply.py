import json
import sys
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from beets.library import Item
import test_file_rename as rename_tests
from audio_identity import signature
import report_server as server


class IdentityApplyTests(unittest.TestCase):
    def setUp(self):
        rename_tests.FileRenameTests.setUp(self)
        self.enterContext(patch.object(server,'TAG_ACTIONS_CSV',self.root/'tag_actions.csv'))
        item=Item.from_path(str(self.source));item.artist='Old Artist';item.title='Old Title';item.album='Original Album';item.albumartist='Album Artist';item.write()
        self.original=self.source.read_bytes()
        payload=server.read_payload();track=payload['library']['tracks'][0]
        track['file_signature']=signature(self.source)
        track['identity'].update(signature=signature(self.source),recognized_artist='New Artist',recognized_title='New Title',metadata={'artist':'Old Artist','title':'Old Title','album':'Original Album'})
        server.REPORT_HTML.write_text(server.render_html(payload),encoding='utf-8')
        self.body={'scope':'single','files':[str(self.source)]}

    def test_plan_confirmation_stale_evidence_and_mode_do_not_change_audio(self):
        result=server.apply_recognized_identity(self.body)
        self.assertEqual(Path(result['destination']).resolve(),(self.library/'New Title - New Artist.wav').resolve())
        self.assertEqual(result['new_tags'],{'artist':'New Artist','title':'New Title'})
        self.assertEqual(self.source.read_bytes(),self.original)
        for body in [dict(self.body,mode='real'),dict(self.body,mode='real',confirm='APPLY_RECOGNIZED_IDENTITY',plan_token='stale'),dict(self.body,files=[str(self.source)]*2)]:
            with self.assertRaises(RuntimeError):server.apply_recognized_identity(body)
            self.assertEqual(self.source.read_bytes(),self.original)
        payload=server.read_payload();payload['library']['tracks'][0]['identity']['recognized_title']=''
        server.REPORT_HTML.write_text(server.render_html(payload),encoding='utf-8')
        with self.assertRaises(RuntimeError):server.apply_recognized_identity(self.body)

    def test_hard_linked_audio_cannot_be_tagged_through_a_single_file_action(self):
        alias=self.root/'alias-outside-library.wav'
        try:alias.hardlink_to(self.source)
        except OSError as error:self.skipTest('Hard links unavailable: '+str(error))
        with self.assertRaisesRegex(RuntimeError,'ссыл'):
            server.apply_recognized_identity(self.body)
        self.assertEqual(self.source.read_bytes(),self.original)
        self.assertEqual(alias.read_bytes(),self.original)

    def test_apply_updates_tags_filename_reports_and_preserves_audio_album_and_cover(self):
        from mutagen.wave import WAVE
        from mutagen.id3 import APIC
        art=b'cover bytes';audio=WAVE(self.source);audio.tags.add(APIC(mime='image/jpeg',type=3,data=art));audio.save()
        payload=server.read_payload();track=payload['library']['tracks'][0];track['file_signature']=signature(self.source);track['identity']['signature']=signature(self.source)
        server.REPORT_HTML.write_text(server.render_html(payload),encoding='utf-8')
        before=self.source.read_bytes()
        with wave.open(str(self.source),'rb') as sound:pcm=sound.readframes(sound.getnframes())
        collision=self.library/'New Title - New Artist.wav';collision.write_bytes(b'unrelated')
        plan=server.apply_recognized_identity(self.body)
        result=server.apply_recognized_identity(dict(self.body,mode='real',confirm='APPLY_RECOGNIZED_IDENTITY',plan_token=plan['plan_token']))
        destination=Path(result['destination']);self.assertNotEqual(destination,collision)
        self.assertEqual(collision.read_bytes(),b'unrelated');self.assertFalse(self.source.exists())
        item=Item.from_path(str(destination))
        self.assertEqual((item.artist,item.title,item.album,item.albumartist),('New Artist','New Title','Original Album','Album Artist'))
        self.assertEqual(WAVE(destination).tags.getall('APIC')[0].data,art)
        with wave.open(str(destination),'rb') as sound:self.assertEqual(sound.readframes(sound.getnframes()),pcm)
        self.assertEqual(Path(result['backup']).read_bytes(),before)
        rows=server.identity_results();self.assertEqual(rows[0]['status'],'match');self.assertEqual(rows[0]['artist'],'New Artist')
        self.assertEqual(rows[0]['path'],str(destination));self.assertTrue(rows[0]['content_hash'])
        self.assertTrue(rows[0]['identity_retained'])
        saved=json.loads((self.root/'identity_findings.json').read_text(encoding='utf-8'))
        self.assertTrue(next(iter(saved['libraries'].values()))['items'])
        import csv
        with server.AUDIO_IDENTITY_JSON.with_suffix('.csv').open(encoding='utf-8-sig') as output:
            exported=list(csv.DictReader(output))
        self.assertEqual((exported[0]['tagged_artist'],exported[0]['tagged_title']),('New Artist','New Title'))
        self.assertIn('applied_recognized',server.TAG_ACTIONS_CSV.read_text(encoding='utf-8-sig'))

    def test_failed_apply_restores_original_bytes_name_and_report(self):
        plan=server.apply_recognized_identity(self.body);before=server.REPORT_HTML.read_bytes()
        with patch.object(server,'render_html',side_effect=OSError('report unavailable')):
            with self.assertRaises(OSError):server.apply_recognized_identity(dict(self.body,mode='real',confirm='APPLY_RECOGNIZED_IDENTITY',plan_token=plan['plan_token']))
        self.assertEqual(self.source.read_bytes(),self.original)
        self.assertEqual(server.REPORT_HTML.read_bytes(),before)
        self.assertFalse((self.library/'New Title - New Artist.wav').exists())
        self.assertEqual(len(list((self.root/'identity_backups').glob('*/original.wav'))),1)

    def test_tags_only_application_supports_an_already_correct_filename_and_rejects_changed_source(self):
        plan=server.apply_recognized_identity(self.body)
        destination=Path(plan['destination']);self.source.rename(destination)
        payload=server.read_payload();payload['library']['tracks'][0].update(path=str(destination),name=destination.name)
        server.REPORT_HTML.write_text(server.render_html(payload),encoding='utf-8')
        body={**self.body,'files':[str(destination)]};plan=server.apply_recognized_identity(body)
        result=server.apply_recognized_identity(dict(body,mode='real',confirm='APPLY_RECOGNIZED_IDENTITY',plan_token=plan['plan_token']))
        self.assertEqual(Path(result['destination']),destination)
        self.assertEqual(Item.from_path(str(destination)).artist,'New Artist')
        # Even unchanged audio cannot be applied using evidence from before an external write.
        payload=server.read_payload();payload['library']['tracks'][0]['identity']['status']='mismatch'
        server.REPORT_HTML.write_text(server.render_html(payload),encoding='utf-8')
        plan=server.apply_recognized_identity(body)
        with destination.open('ab') as output:output.write(b'external change')
        changed=destination.read_bytes()
        with self.assertRaises(RuntimeError):server.apply_recognized_identity(dict(body,mode='real',confirm='APPLY_RECOGNIZED_IDENTITY',plan_token=plan['plan_token']))
        self.assertEqual(destination.read_bytes(),changed)
