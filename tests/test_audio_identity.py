import sys
import tempfile
import unittest
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from audio_identity import classify, local_issues, acoustid_candidate, IdentityStore, public_result


class AudioIdentityTests(unittest.TestCase):
    def test_wav_id3_tags_are_read_without_modifying_the_file(self):
        from beets.library import Item
        from audio_identity import metadata
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/'song.wav'
            with wave.open(str(path),'wb') as audio:
                audio.setnchannels(1);audio.setsampwidth(2);audio.setframerate(8000);audio.writeframes(b'\0\0'*8000)
            item=Item.from_path(str(path));item.artist='Artist';item.title='Song';item.album='Album';item.write()
            before=path.read_bytes()
            info=metadata(path)
            self.assertEqual((info['artist'],info['title'],info['album']),('Artist','Song','Album'))
            self.assertEqual(path.read_bytes(),before)

    def test_unchecked_not_found_and_errors_are_not_matches(self):
        meta = {'artist': 'Artist', 'title': 'Song', 'filename': 'Song - Artist.flac'}
        self.assertEqual(classify(meta, None)['status'], 'unchecked')
        self.assertEqual(classify(meta, {'status': 'not_found'})['status'], 'not_found')
        self.assertEqual(classify(meta, {'status': 'error', 'error': 'timeout'})['status'], 'uncertain')

    def test_high_score_different_recording_is_a_mismatch(self):
        result = classify({'artist': 'Wrong', 'title': 'Other'}, {'artist': 'Artist', 'title': 'Song', 'score': .97})
        self.assertEqual(result['status'], 'mismatch')
        self.assertTrue(result['checked'])

    def test_versions_covers_substrings_and_disagreeing_services_need_review(self):
        for meta, found in [
            ({'artist':'Artist','title':'Song (Live)'}, {'artist':'Artist','title':'Song','score':.99}),
            ({'artist':'Cover Band','title':'Song'}, {'artist':'Artist','title':'Song','score':.99}),
            ({'artist':'Art','title':'Song'}, {'artist':'Artist','title':'Song','score':.99}),
        ]:
            with self.subTest(meta=meta):
                self.assertEqual(classify(meta, found)['status'], 'uncertain')
        segments = [{'artist':'Artist','title':'Song'}, {'artist':'Else','title':'Different'}]
        self.assertEqual(classify({'artist':'Artist','title':'Song'}, {'artist':'Artist','title':'Song','score':.99}, segments)['status'], 'uncertain')

    def test_two_consistent_segments_can_confirm_a_result(self):
        found = [{'artist':'Artist','title':'Song'}] * 2
        result = classify({'artist':'Wrong','title':'Other'}, {'status':'not_found'}, found)
        self.assertEqual(result['status'], 'mismatch')
        self.assertEqual(result['source'], 'Shazam')
        self.assertEqual(classify({'artist':'Artist','title':'Song'}, {'status':'not_found'}, found)['status'], 'match')

    def test_near_equal_acoustid_candidates_are_ambiguous(self):
        def candidate(artist, score):
            return {'score':score,'recordings':[{'id':artist,'title':'Song','artists':[{'name':artist}]}]}
        result = acoustid_candidate({'results':[candidate('One',.99),candidate('Two',.98)]})
        self.assertEqual(result['status'], 'ambiguous')

    def test_candidate_uses_its_own_score_not_an_empty_higher_scoring_result(self):
        response={'results':[{'score':.92,'recordings':[]},{'score':.895,'recordings':[{'title':'Other Song','artists':[{'name':'Other'}]}]}]}
        found=acoustid_candidate(response)
        self.assertEqual(found['score'],.895)
        self.assertEqual(classify({'artist':'Artist','title':'Song'},found)['status'],'uncertain')

    def test_acoustid_error_response_is_not_reported_as_no_match(self):
        found=acoustid_candidate({'status':'error','error':{'message':'invalid key'}})
        result=classify({'artist':'Artist','title':'Song'},found)
        self.assertEqual(result['status'],'uncertain')
        self.assertFalse(result['checked'])
        self.assertIn('invalid key',result['reasons'][-1])

    def test_failed_provider_cache_is_retried_and_local_check_keeps_network_evidence(self):
        with tempfile.TemporaryDirectory() as temp:
            source=Path(temp)/'song.wav';source.write_bytes(b'audio')
            store=IdentityStore(Path(temp)/'identity.json')
            from audio_identity import signature
            common={'signature':signature(source),'version':2}
            store.put(str(source),{**common,'status':'uncertain','method':'combined','acoustid':{'error':'timeout'}})
            self.assertIsNone(store.cached(source,'combined'))
            store.put(str(source),{**common,'status':'match','method':'acoustid','checked':True})
            store.put(str(source),{**common,'status':'unchecked','method':'local','checked':False})
            self.assertTrue(store.get(source)['checked'])
            self.assertEqual(store.cached(source,'local')['method'],'local')
            self.assertEqual(store.cached(source,'acoustid')['method'],'acoustid')

    def test_matching_tags_with_wrong_filename_still_require_attention(self):
        result=classify({'artist':'Artist','title':'Song','filename':'Other - Person.flac'}, {'artist':'Artist','title':'Song','score':.99})
        self.assertEqual(result['status'],'uncertain')
        self.assertTrue(result['checked'])

    def test_cached_missing_shazam_dependency_is_retried(self):
        with tempfile.TemporaryDirectory() as temp:
            source=Path(temp)/'song.wav';source.write_bytes(b'audio')
            from audio_identity import signature
            store=IdentityStore(Path(temp)/'identity.json')
            store.put(str(source),{'method':'combined','version':2,'signature':signature(source),'checked':True,'segments':[{'error':"No module named 'mutagen'"}]})
            self.assertIsNone(store.cached(source,'combined'))

    def test_filename_local_checks_preserve_valid_layout_and_flag_conflicts(self):
        self.assertEqual(local_issues({'artist':'Artist','title':'Song','filename':'01 - Song - Artist.flac'}), [])
        self.assertTrue(local_issues({'artist':'Artist','title':'Song','filename':'Other - Someone.flac'}))
        self.assertEqual(local_issues({'artist':'Artist','title':'Song','filename':'Song.flac'}), [])
        self.assertEqual(local_issues({'artist':'Demo','title':'2000 лет','filename':'2000 лет - Demo.flac'}), [])

    def test_saved_results_are_invalidated_when_file_changes_and_csv_is_written(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            audio = root / 'song.wav'
            audio.write_bytes(b'original')
            store = IdentityStore(root / 'audio_identity.json')
            from audio_identity import signature
            evidence = {'status':'match','checked':True,'signature':signature(audio),'method':'acoustid','version':2}
            store.put(str(audio), evidence)
            self.assertEqual(IdentityStore(store.path).cached(audio, 'acoustid')['status'], 'match')
            self.assertIsNone(store.cached(audio, 'combined'))
            audio.write_bytes(b'changed audio')
            self.assertIsNone(store.cached(audio, 'acoustid'))
            self.assertEqual(public_result({'path':str(audio),'file_signature':signature(audio),'identity':evidence})['status'], 'unchecked')
            self.assertTrue(store.path.with_suffix('.csv').is_file())
