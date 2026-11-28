import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
from report_preferences import ReportPreferences, PREFERENCES_JS


class PreferencesTests(unittest.TestCase):
    def test_server_recreation_library_scope_and_invalid_changes(self):
        with tempfile.TemporaryDirectory() as root:
            store=ReportPreferences(root)
            saved={'processing_mode':'real','identity_method':'combined','show_hidden':True}
            store.update('C:/Music/Library',saved)
            self.assertEqual(ReportPreferences(root).read('c:/music/library'),saved)
            self.assertEqual(store.read('D:/Music/Library'),{})
            before=store.path.read_bytes()
            for invalid in [{'processing_mode':'delete'},{'identity_method':False},{'show_hidden':'yes'},{'library':'outside'},[]]:
                with self.assertRaises(RuntimeError):store.update('C:/Music/Library',invalid)
                self.assertEqual(store.path.read_bytes(),before)

    def test_browser_restart_uses_server_and_slow_load_keeps_new_user_choice(self):
        script=PREFERENCES_JS+r'''
const assert=require('node:assert/strict');
globalThis.location={protocol:'http:'};const cache=new Map();
globalThis.localStorage={getItem:key=>cache.get(key),setItem:(key,value)=>cache.set(key,value)};
const notices=[];globalThis.ReportNotifications={show:message=>notices.push(message)};
let server={processing_mode:'real',identity_method:'combined',show_hidden:true};
globalThis.fetch=async(url,options)=>({ok:true,json:async()=>({ok:true,preferences:options?.method?Object.assign(server,JSON.parse(options.body)):server})});
(async()=>{
 const first=new ReportPreferences('a');await first.load();assert.deepEqual(first.values,server);
 cache.clear();const restarted=new ReportPreferences('a');await restarted.load();assert.equal(restarted.get('processing_mode'),'real');assert.equal(restarted.get('show_hidden'),true);
 let release;const before={...server};
 fetch=async(url,options)=> options?.method?{ok:true,json:async()=>({ok:true,preferences:Object.assign(server,JSON.parse(options.body))})}:new Promise(resolve=>release=()=>resolve({ok:true,json:async()=>({ok:true,preferences:before})}));
 const loading=restarted.load();restarted.set('processing_mode','dry-run');release();await loading;await restarted.queue;
 assert.equal(restarted.get('processing_mode'),'dry-run');assert.equal(server.processing_mode,'dry-run');assert.equal(notices.length,0);
})().catch(error=>{console.error(error);process.exitCode=1;});
'''
        result=subprocess.run(['node','-'],input=script,text=True,encoding='utf-8',capture_output=True)
        self.assertEqual(result.returncode,0,result.stderr)

    def test_api_uses_report_library_and_rejects_foreign_origin(self):
        import report_server as server
        with tempfile.TemporaryDirectory() as root, patch.object(server,'REPORT_HTML',Path(root)/'library.html'), patch.object(server,'report_library_path',return_value='Library'):
            handler=Mock(path='/api/preferences',headers={'Host':'localhost','Content-Length':'100'})
            handler.read_json.return_value={'processing_mode':'real'}
            server.ReportHandler.do_POST(handler)
            self.assertEqual(handler.send_json.call_args.args[0],200)
            self.assertEqual(ReportPreferences(root).read('Library'),{'processing_mode':'real'})
            handler.headers['Origin']='https://foreign.example'
            server.ReportHandler.do_POST(handler)
            self.assertEqual(handler.send_json.call_args.args[0],403)
            handler.headers.pop('Origin')
            server.ReportHandler.do_GET(handler)
            self.assertEqual(handler.send_json.call_args.args[1]['preferences'],{'processing_mode':'real'})

    def test_offline_choice_is_replayed_after_browser_and_server_restart(self):
        script=PREFERENCES_JS+r'''
const assert=require('node:assert/strict');globalThis.location={protocol:'http:'};
const cache=new Map();globalThis.localStorage={getItem:key=>cache.get(key),setItem:(key,value)=>cache.set(key,value)};
globalThis.ReportNotifications={show:()=>{}};globalThis.fetch=async()=>{throw Error('offline');};
(async()=>{
 const first=new ReportPreferences('a');first.set('processing_mode','real');await first.queue;
 let server={processing_mode:'dry-run',identity_method:'local',show_hidden:false};
 fetch=async(url,options)=>({ok:true,json:async()=>({ok:true,preferences:options?.method?Object.assign(server,JSON.parse(options.body)):server})});
 const restarted=new ReportPreferences('a');await restarted.load();await restarted.queue;
 assert.equal(restarted.get('processing_mode'),'real');assert.equal(server.processing_mode,'real');
 assert.deepEqual(JSON.parse(cache.get(restarted.key+':pending')),{});
 const fresh=new ReportPreferences('a');await fresh.load();assert.equal(fresh.get('processing_mode'),'real');
})().catch(error=>{console.error(error);process.exitCode=1;});
'''
        result=subprocess.run(['node','-'],input=script,text=True,encoding='utf-8',capture_output=True)
        self.assertEqual(result.returncode,0,result.stderr)
