import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from audio_identity import VERSION, signature
from identity_review import IdentityReviewStore, apply_review
from identity_findings import IdentityFindingsStore, apply_findings


class IdentityFindingsTests(unittest.TestCase):
    def test_completed_rename_migration_hidden_dedup_and_new_audit_keep_review_item(self):
        from audio_identity import IdentityStore, public_result
        payload=self.payload([self.a,self.b]);self.store.sync(payload,self.review)
        tracks=payload['library']['tracks'];track=tracks[0]
        backup=self.store.path.parent/'identity_backups'/'previous';backup.mkdir(parents=True)
        (backup/'action.json').write_text(json.dumps({'status':'applied','destination':str(self.a),'destination_hash':track['content_hash']}),encoding='utf-8')
        for row in tracks:row['identity'].update(status='match',mismatch=False)
        self.store.sync(payload,self.review)
        self.assertTrue(public_result(track)['identity_retained'])
        store=IdentityStore(self.root/'audio_identity.json');store.put(self.a,track['identity'])
        store.put(self.a,dict(track['identity'],identity_retained=False,method='local'))
        self.assertTrue(store.get(self.a)['identity_retained'])
        review=IdentityReviewStore(self.review)
        review.change(str(self.library),[public_result(t) for t in tracks],[str(self.a)],True,'single')
        self.store.sync(payload,self.review)
        self.assertTrue(all(t['identity_dismissed'] for t in tracks))
        self.assertEqual(sum(not t['identity_duplicate'] for t in tracks),1)
        self.assertEqual(len(next(iter(self.store.read()['libraries'].values()))['items']),1)
        fresh=self.payload([self.a]);fresh['library']['tracks'][0].pop('identity')
        apply_findings(fresh,self.store.path)
        self.assertTrue(public_result(fresh['library']['tracks'][0])['identity_retained'])

    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.library=self.root/'Library';self.library.mkdir()
        self.a=self.library/'a.flac';self.a.write_bytes(b'original music')
        self.b=self.library/'copy.flac';self.b.write_bytes(self.a.read_bytes())
        self.other=self.library/'different.flac';self.other.write_bytes(b'different music')
        self.store=IdentityFindingsStore(self.root/'reports'/'identity_findings.json')
        self.review=self.store.path.with_name('identity_review.json')

    def payload(self,paths):
        return {'library':{'path':str(self.library),'tracks':[{'path':str(p),'name':p.name,'file_signature':signature(p),
            'identity':{'version':VERSION,'signature':signature(p),'status':'mismatch','checked':True,'metadata':{'artist':'Artist','title':'Song'}}} for p in paths]}}

    def test_identical_copies_have_one_persistent_finding_but_distinct_content_stays_separate(self):
        payload=self.payload([self.a,self.b,self.other]);self.store.sync(payload,self.review)
        saved=json.loads(self.store.path.read_text(encoding='utf-8'))
        entry=next(iter(saved['libraries'].values()))
        self.assertEqual(len(entry['items']),2)
        item=entry['items'][hashlib.sha256(self.a.read_bytes()).hexdigest()]
        self.assertEqual(item['paths'],[str(self.a),str(self.b)])
        self.assertEqual(sum(not t['identity_duplicate'] for t in payload['library']['tracks']),2)
        with patch('identity_findings.file_sha256',side_effect=AssertionError('unchanged files should reuse hashes')):
            IdentityFindingsStore(self.store.path).sync(self.payload([self.a,self.b,self.other]),self.review)
        fresh=self.payload([self.a,self.b,self.other]);apply_findings(fresh,self.store.path)
        self.assertEqual(sum(not t['identity_duplicate'] for t in fresh['library']['tracks']),2)
        for track in fresh['library']['tracks']:track.pop('identity')
        apply_findings(fresh,self.store.path)
        from audio_identity import public_result
        self.assertEqual([public_result(t)['status'] for t in fresh['library']['tracks']],['mismatch']*3)
        self.store.sync(fresh,self.review)
        self.assertEqual(len(next(iter(self.store.read()['libraries'].values()))['items']),2)

    def test_legacy_exclusion_applies_to_renamed_copy_and_can_be_restored(self):
        review=IdentityReviewStore(self.review)
        review.change(str(self.library),[{'path':str(self.a)}],[str(self.a)],True,'single')
        payload=self.payload([self.a,self.b]);self.store.sync(payload,self.review)
        self.assertTrue(all(t['identity_dismissed'] for t in payload['library']['tracks']))
        renamed=self.a.with_name('renamed.flac');self.a.rename(renamed)
        fresh=self.payload([renamed,self.b]);self.store.sync(fresh,self.review)
        self.assertTrue(all(t['identity_dismissed'] for t in fresh['library']['tracks']))
        row={'path':str(renamed),'content_hash':fresh['library']['tracks'][0]['content_hash']}
        review.change(str(self.library),[row],[str(renamed)],False,'single')
        self.store.sync(fresh,self.review)
        self.assertFalse(any(t['identity_dismissed'] for t in fresh['library']['tracks']))
        self.assertEqual(len(next(iter(json.loads(self.store.path.read_text(encoding='utf-8'))['libraries'].values()))['items']),1)

    def test_changed_content_invalidates_hash_and_does_not_reuse_old_evidence(self):
        payload=self.payload([self.a]);self.store.sync(payload,self.review)
        old=payload['library']['tracks'][0]['content_hash']
        self.a.write_bytes(b'new longer content')
        self.store.sync(payload,self.review)
        self.assertNotEqual(payload['library']['tracks'][0]['content_hash'],old)
        entry=next(iter(json.loads(self.store.path.read_text(encoding='utf-8'))['libraries'].values()))
        self.assertEqual(entry['items'],{})

    def test_unreadable_files_are_not_combined_and_exclusions_stay_library_scoped(self):
        payload=self.payload([self.a,self.b])
        with patch('identity_findings.file_sha256',side_effect=OSError('unreadable')):
            self.store.sync(payload,self.review)
        self.assertFalse(any(t['identity_duplicate'] for t in payload['library']['tracks']))
        self.assertEqual(len(next(iter(json.loads(self.store.path.read_text(encoding='utf-8'))['libraries'].values()))['items']),2)
        review=IdentityReviewStore(self.review)
        row={'path':str(self.a),'content_hash':'abc'}
        review.change(str(self.library),[row],[str(self.a)],True,'single')
        other={'library':{'path':str(self.root/'Other'),'tracks':[{'path':str(self.b),'content_hash':'abc'}]}}
        apply_review(other,self.review);self.assertFalse(other['library']['tracks'][0]['identity_dismissed'])
