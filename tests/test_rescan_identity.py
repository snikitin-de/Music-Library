"""A rescan prepares identity findings before publishing its new report."""
import csv
import json
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import report_server as server
from audio_identity import VERSION, signature, public_result
from generate_html_report import build_payload, render_html
from identity_service import run_audit
from report_preferences import ReportPreferences
from scan_progress import ProgressStore


class RescanIdentityTests(unittest.TestCase):
    def test_browser_confirmation_covers_method_and_cancel_does_not_start_scan(self):
        document=render_html(build_payload([],{'path':'D:/Test','tracks':[]}))
        start=document.index('    async function rescanCurrentLibrary(')
        function=document[start:document.index('    function formatAudioTime(',start)]
        script=r'''
const assert=require('node:assert/strict');let method='combined',accepted=false,question='',calls=[],stages=[];
const reportPreferences={get:()=>method};const ReportDialog={confirm:async text=>{question=text;return accepted;}};
const node=()=>({textContent:'',hidden:true,classList:{add(){},remove(){}}});
const scanPanel=node(),duplicateScanPanel=node(),scanStatus=node(),duplicateScanStatus=node(),scanCopyStatus=node(),duplicateScanCopyStatus=node(),scanProgress=node(),duplicateScanProgress=node();
let reloads=0;const window={location:{hash:'#musicSection',reload:()=>reloads++}};
const ReportScanProgress={newId:()=> 'scan-identity-client',create:()=>({show:state=>stages.push(state),watch:()=>()=>{}})};
const setDuplicateActionsDisabled=()=>{};const ReportNotifications={showOnNextLoad:()=>{}};
const playlists={notify:message=>{throw Error(message);}};const setTimeout=callback=>callback();
const fetch=async(url,options)=>{calls.push(JSON.parse(options.body));return {ok:true,json:async()=>({ok:true})};};
'''+function+r'''
(async()=>{
 await rescanCurrentLibrary();assert.equal(calls.length,0);assert.match(question,/дубли.*несоответствия/);assert.match(question,/AcoustID/);assert.match(question,/Shazam/);assert.ok(question.includes(String.fromCharCode(10)));
 accepted=true;await rescanCurrentLibrary();assert.equal(calls[0].identity_method,'combined');assert.equal(calls[0].identity_confirm,'ALLOW_IDENTITY_LOOKUP');assert.equal(reloads,1);
 method='local';await rescanCurrentLibrary();assert.equal(calls[1].identity_method,'local');assert.equal(calls[1].identity_confirm,'');assert.ok(!question.includes('Отпечатки отправятся'));
})().catch(error=>{console.error(error);process.exitCode=1;});
'''
        result=subprocess.run(['node','-'],input=script,text=True,encoding='utf-8',capture_output=True)
        self.assertEqual(result.returncode,0,result.stderr)

    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.library=self.root/'Library';self.library.mkdir()
        self.files=[]
        for index in range(2):
            path=self.library/f'{index}.wav'
            with wave.open(str(path),'wb') as sound:
                sound.setnchannels(1);sound.setsampwidth(2);sound.setframerate(8000);sound.writeframes(b'\0\0'*(800+index*100))
            self.files.append(path)
        self.enterContext(patch.multiple(server,REPORT_HTML=self.root/'library.html',REPORT_CSV=self.root/'duplicates.csv',
            REVIEW_CSV=self.root/'duplicates_needs_review.csv',AUDIO_IDENTITY_JSON=self.root/'audio_identity.json',
            SOURCE_SETTINGS=self.root/'source.json',SOURCE_ACTIONS_CSV=self.root/'source_actions.csv',SOURCE_BACKUPS=self.root/'backups',
            _SOURCE_PROGRESS=ProgressStore(),_REPORT_CACHE={},_AUDIO_PATH_CACHE={},_ENRICHMENT_CANDIDATES={},
            library_path=Mock(return_value=str(self.library))))
        server.REPORT_HTML.write_text(render_html(self.payload(self.files[:1])),encoding='utf-8')
        server.REPORT_CSV.write_text('previous csv',encoding='utf-8')
        self.commands=[];self.checks=[]
        self.enterContext(patch.object(server,'run_command',side_effect=self.command))
        self.body={'confirm':'RESCAN_LIBRARY','progress_id':'rescan-identity-first'}

    def payload(self,paths):
        return build_payload([],{'path':str(self.library),'tracks':[{'path':str(p),'name':p.name,'file_signature':signature(p),
            'tags':[{'kind':'artist','value':'Tagged Artist'},{'kind':'title','value':p.stem}]} for p in paths]})

    def command(self,args,progress=None):
        self.commands.append(args)
        if '--report' in args:
            Path(args[args.index('--report')+1]).write_text('duplicate_group,kept_file,moved_file,reason,kept_quality,moved_quality\n',encoding='utf-8')
            Path(args[args.index('--review-report')+1]).write_text('review_group,file,reason,quality\n',encoding='utf-8')
        else:
            Path(args[args.index('--out')+1]).write_text(render_html(self.payload(self.files)),encoding='utf-8')
        if progress:progress({'stage':'render','processed':1,'total':1})
        return subprocess.CompletedProcess(args,0,'')

    def checker(self,path,method,**kwargs):
        self.checks.append((path,method))
        state=server._SOURCE_PROGRESS.snapshot(self.active_id)
        self.assertEqual(state['stage'],'identity');self.assertEqual(state['status'],'running')
        self.assertEqual(len(server.read_payload()['library']['tracks']),self.published_count)
        return {'version':VERSION,'signature':signature(path),'method':method,'status':'mismatch','mismatch':True,'checked':True,
            'metadata':{'artist':'Tagged Artist','title':path.stem},'recognized_artist':'Different Artist','recognized_title':'Different Song'}

    def audit(self,body,payload,library,store,**kwargs):
        return run_audit(body,payload,library,store,checker=self.checker,**kwargs)

    def test_rescan_audits_fresh_tracks_keeps_exclusions_reuses_cache_and_preserves_audio(self):
        before=[p.read_bytes() for p in self.files]
        server.IdentityReviewStore(self.root/'identity_review.json').change(str(self.library),[{'path':str(self.files[0])}],[str(self.files[0])],True,'single')
        ReportPreferences(self.root).update(str(self.library),{'identity_method':'combined'})
        self.active_id=self.body['progress_id'];self.published_count=1
        with patch.object(server,'audit_identity_files',side_effect=self.audit):
            result=server.rescan_current_library({**self.body,'identity_confirm':'ALLOW_IDENTITY_LOOKUP'})
        self.assertEqual(self.checks,[(p.resolve(),'combined') for p in self.files])
        self.assertEqual(result['identity']['method'],'combined');self.assertEqual(result['identity']['processed'],2)
        rows=[public_result(t) for t in server.read_payload()['library']['tracks']]
        self.assertEqual([r['identity_dismissed'] for r in rows],[True,False])
        self.assertTrue((self.root/'identity_findings.json').exists())
        self.assertEqual(server._SOURCE_PROGRESS.snapshot(self.active_id)['status'],'completed')
        self.active_id='rescan-identity-second';self.published_count=2
        with patch.object(server,'audit_identity_files',side_effect=self.audit):
            server.rescan_current_library({**self.body,'progress_id':self.active_id,'identity_confirm':'ALLOW_IDENTITY_LOOKUP'})
        self.assertEqual(len(self.checks),2,'Unchanged files must reuse the saved method-specific audit')
        self.assertEqual([p.read_bytes() for p in self.files],before)
        with self.files[1].open('ab') as output:output.write(b'changed tags')
        self.active_id='rescan-identity-third'
        with patch.object(server,'audit_identity_files',side_effect=self.audit):
            server.rescan_current_library({**self.body,'progress_id':self.active_id,'identity_confirm':'ALLOW_IDENTITY_LOOKUP'})
        self.assertEqual(len(self.checks),3)
        self.assertEqual(self.checks[-1],(self.files[1].resolve(),'combined'))

    def test_network_method_requires_specific_consent_before_scanning(self):
        ReportPreferences(self.root).update(str(self.library),{'identity_method':'combined'})
        for changes in [{},{'identity_confirm':'invalid'},{'identity_method':'invalid'}]:
            with self.assertRaises(RuntimeError):server.rescan_current_library({**self.body,**changes})
        self.assertEqual(self.commands,[])
        self.assertFalse(server.AUDIO_IDENTITY_JSON.exists())

    def test_fatal_identity_failure_does_not_publish_partial_scan(self):
        before=server.REPORT_HTML.read_bytes();csv_before=server.REPORT_CSV.read_bytes()
        with patch.object(server,'audit_identity_files',side_effect=RuntimeError('audit failed')):
            with self.assertRaisesRegex(RuntimeError,'audit failed'):server.rescan_current_library(self.body)
        self.assertEqual(server.REPORT_HTML.read_bytes(),before)
        self.assertEqual(server.REPORT_CSV.read_bytes(),csv_before)
        self.assertEqual(server._SOURCE_PROGRESS.snapshot(self.body['progress_id'])['status'],'failed')

    def test_empty_library_has_no_identity_scope_error(self):
        self.files=[]
        with patch.object(server,'audit_identity_files') as audit:
            result=server.rescan_current_library(self.body)
        audit.assert_not_called()
        self.assertEqual(result['identity']['processed'],0)
        self.assertEqual(server.read_payload()['library']['tracks'],[])

    def test_nested_album_named_trash_is_audited_and_hashed(self):
        nested=self.library/'Alice Cooper'/'Trash'/'Poison.wav'
        nested.parent.mkdir(parents=True);nested.write_bytes(self.files[1].read_bytes())
        self.files=[nested];self.active_id=self.body['progress_id'];self.published_count=1
        with patch.object(server,'audit_identity_files',side_effect=self.audit):
            server.rescan_current_library(self.body)
        self.assertEqual(self.checks,[(nested.resolve(),'local')])
        row=server.identity_results()[0]
        self.assertEqual(row['status'],'mismatch');self.assertTrue(row['content_hash'])

    def test_rescan_endpoint_rejects_requests_from_another_origin(self):
        handler=Mock(path='/api/rescan-library',headers={'Host':'localhost','Origin':'https://other.example'})
        handler.read_json.return_value=self.body
        with patch.object(server,'rescan_current_library') as scan:
            server.ReportHandler.handle_post(handler)
        scan.assert_not_called()
        self.assertEqual(handler.send_json.call_args.args[0],403)
