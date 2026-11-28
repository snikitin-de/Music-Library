"""Duplicates count cards; uncertain file comparisons belong to mismatches."""
import re
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from generate_html_report import ReportRow, build_payload, render_html
from report_identity import IDENTITY_JS
from test_report_interface import Elements


class DuplicateGroupRoutingTests(unittest.TestCase):
    def test_review_comparison_playback_uses_only_matching_page_and_search_results(self):
        document=render_html(build_payload([],{'path':'D:/Music','tracks':[]}))
        start=document.index('    function updatePlaybackQueue()')
        functions=document[start:document.index('    function syncOpenLyricsPlayer()',start)]
        script=r'''
const assert=require('node:assert/strict');let playbackContext='music';
const track=(path,review=false)=>({dataset:{filePath:path},matches:()=>true,closest:()=>review?{}:null});
const a=track('duplicate-a'),b=track('review-b',true),c=track('filtered-out',true);
const cards=[{hidden:false,dataset:{reviewOnly:'no'},querySelectorAll:()=>[a]},
 {hidden:false,dataset:{reviewOnly:'yes'},querySelectorAll:()=>[b]},
 {hidden:true,dataset:{reviewOnly:'yes'},querySelectorAll:()=>[c]}];
const musicCards=[];let queue,scope,playing;
const playback={setQueue:(tracks,context)=>{queue=tracks;scope=context;},toggle:t=>playing=t,start:t=>playing=t};
function trackForPath(path){return {path};}
'''+functions+r'''
playReportTrack(b);assert.equal(scope,'mismatches');assert.deepEqual(queue,[{path:'review-b'}]);assert.equal(playing.path,'review-b');
playReportTrack(a);assert.equal(scope,'duplicates');assert.deepEqual(queue,[{path:'duplicate-a'}]);
cards[0].hidden=true;updatePlaybackQueue();assert.deepEqual(queue,[]);
'''
        result=subprocess.run(['node','-'],input=script,text=True,encoding='utf-8',capture_output=True)
        self.assertEqual(result.returncode,0,result.stderr)

    def test_one_group_with_two_extra_files_counts_as_one_and_review_moves_pages(self):
        duplicates=[ReportRow('confirmed','a.flac',name,'lower quality score','','') for name in ['b.flac','c.flac']]
        review=[ReportRow('uncertain','d.flac','e.flac','needs_review: same artist/title, tag key is not identical','','')]
        payload=build_payload(duplicates,{'path':'D:/Music','tracks':[]},review)
        document=render_html(payload);parsed=Elements(document)
        header=document.split('id="duplicates" hidden>',1)[1].split('</header>',1)[0]
        summary=re.search(r'<p class="music-summary">(.*?)</p>',header,re.S).group(1)
        self.assertEqual(' '.join(''.join(Elements(summary).texts).split()),'Дублей: 1')
        self.assertIn('<strong id="duplicateMetric">1</strong>',document)
        actual=[attrs for _,attrs in parsed.pages['duplicates'] if 'data-review-only' in attrs]
        uncertain=[attrs for _,attrs in parsed.pages['mismatches'] if 'data-review-only' in attrs]
        self.assertEqual([a['data-review-only'] for a in actual],['no'])
        self.assertEqual([a['data-review-only'] for a in uncertain],['yes'])
        self.assertFalse(any(a.get('id')=='duplicateFilter' for _,a in parsed.pages['duplicates']))
        self.assertEqual(payload['summary']['duplicates'],2,'The CSV/file-action count must remain independent of card counts')

    def test_uncertain_comparisons_share_identity_search_without_polluting_track_audit(self):
        script=IDENTITY_JS+r'''
const assert=require('node:assert/strict');const view=Object.create(ReportIdentity.prototype);
view.ui={identitySearch:{value:'елка'}};
const groups=[{dataset:{search:'Ёлка Редкий альбом'},hidden:false},{dataset:{search:'Other album'},hidden:false}];
view.groups=()=>groups;
view.rows=[{path:'song',title:'Ёлка',status:'mismatch'},{path:'not-checked',status:'unchecked'}];
assert.deepEqual(view.filteredGroups(),[groups[0]]);
assert.deepEqual(view.filtered().map(row=>row.path),['song']);
view.ui.identitySearch.value='OTHER';assert.deepEqual(view.filteredGroups(),[groups[1]]);
view.ui.identitySearch.value='absent';assert.deepEqual(view.filteredGroups(),[]);
assert.equal(view.rows.length,2,'Review groups are not synthetic audio files');
'''
        result=subprocess.run(['node','-'],input=script,text=True,encoding='utf-8',capture_output=True)
        self.assertEqual(result.returncode,0,result.stderr)

    def test_uncertain_group_is_rendered_even_when_there_are_no_audio_mismatches(self):
        script=IDENTITY_JS+r'''
const assert=require('node:assert/strict');const view=Object.create(ReportIdentity.prototype);
view.rows=[{status:'match',checked:true}];const group={dataset:{search:'Ghost'}};view.groups=()=>[group];
view.ui={identitySearch:{value:''},identityMetrics:{replaceChildren(){}},identityEmpty:{},identityStart:{},identityRestore:{},identityShowHidden:{setAttribute(){}}};
view.node=()=>({append(){}});globalThis.document={createTextNode:text=>text};
let mounted=[];view.pager={setItems:items=>mounted=items};view.syncPlayback=()=>{};
view.render();assert.deepEqual(mounted,[group]);assert.equal(view.ui.identitySearch.disabled,false);assert.equal(view.ui.identityEmpty.hidden,true);
view.ui.identitySearch.value='absent';view.render();assert.deepEqual(mounted,[]);assert.equal(view.ui.identityEmpty.hidden,false);
view.ui.identitySearch.value='';view.groups=()=>[];view.render();assert.deepEqual(mounted,[]);assert.equal(view.ui.identitySearch.disabled,true);
'''
        result=subprocess.run(['node','-'],input=script,text=True,encoding='utf-8',capture_output=True)
        self.assertEqual(result.returncode,0,result.stderr)
