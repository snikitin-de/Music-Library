import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from identity_review import IdentityReviewStore, apply_review, artist_candidates


class IdentityReviewTests(unittest.TestCase):
    def test_dismissal_survives_a_fresh_scan_and_can_be_restored_without_touching_music(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);source=root/'song.flac';source.write_bytes(b'original audio')
            library=str(root);rows=[{'path':str(source),'artist':'Artist','title':'Song'}]
            store=IdentityReviewStore(root/'reports'/'identity_review.json')
            store.change(library,rows,[str(source)],True,'single')
            fresh={'library':{'path':library,'tracks':[{'path':str(source),'identity':{'status':'mismatch'}}]}}
            apply_review(fresh,store.path)
            self.assertTrue(fresh['library']['tracks'][0]['identity_dismissed'])
            self.assertEqual(source.read_bytes(),b'original audio')
            self.assertTrue(store.path.with_name('identity_review_actions.csv').exists())
            # Another library with an identical file entry must not inherit this decision.
            other={'library':{'path':str(root/'other'),'tracks':[{'path':str(source)}]}}
            apply_review(other,store.path);self.assertFalse(other['library']['tracks'][0]['identity_dismissed'])
            store.change(library,rows,[str(source)],False,'single')
            apply_review(fresh,store.path);self.assertFalse(fresh['library']['tracks'][0]['identity_dismissed'])

    def test_artist_action_requires_matching_artist_and_base_title(self):
        rows=[
            {'path':'a','artist':'Komodo','tagged_artist':'Komodo','tagged_title':'Song (Original Radio Edit)','recognized_artist':'komodo','recognized_title':'Song'},
            {'path':'b','artist':'Komodo','tagged_artist':'Komodo','tagged_title':'Other - 2019 Remaster','recognized_artist':'Komodo','recognized_title':'Other'},
            {'path':'c','artist':'Komodo','tagged_artist':'Komodo','tagged_title':'Song','recognized_artist':'Other artist','recognized_title':'Song'},
            {'path':'d','artist':'Komodo','tagged_artist':'Komodo','tagged_title':'Song','recognized_artist':'Komodo','recognized_title':'Different song'},
            {'path':'e','artist':'Other','tagged_artist':'Other','tagged_title':'Song','recognized_artist':'Other','recognized_title':'Song'},
            {'path':'f','artist':'Komodo','tagged_artist':'Komodo','tagged_title':'Song'},
        ]
        self.assertEqual([row['path'] for row in artist_candidates(rows,rows[0])],['a','b'])
        rows[1]['identity_dismissed']=True
        self.assertEqual([row['path'] for row in artist_candidates(rows,rows[0])],['a'])

    def test_unknown_files_are_rejected_before_any_review_state_is_written(self):
        with tempfile.TemporaryDirectory() as temp:
            store=IdentityReviewStore(Path(temp)/'identity_review.json')
            with self.assertRaises(RuntimeError):
                store.change('library',[{'path':'known'}],['known','outside'],True,'single')
            self.assertFalse(store.path.exists())

    def test_version_stripping_preserves_distinct_title_parts_before_the_last_dash(self):
        row={'path':'a','artist':'Artist','tagged_artist':'Artist','tagged_title':'Song - Part 1 - Live','recognized_artist':'Artist','recognized_title':'Song - Part 2 - Live'}
        self.assertEqual(artist_candidates([row],row),[])
        row['recognized_title']='Song - Part 1'
        self.assertEqual(artist_candidates([row],row),[row])
