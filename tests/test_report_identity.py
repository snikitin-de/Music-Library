import json
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
from report_identity import IDENTITY_JS, identity_page
from report_source import SOURCE_DIALOG_JS
from audio_identity import public_result


class ReportIdentityTests(unittest.TestCase):
    def test_hidden_toggle_search_and_retained_renames(self):
        script=IDENTITY_JS+r'''
const assert=require('node:assert/strict');const view=Object.create(ReportIdentity.prototype);
view.ui={identitySearch:{value:''}};
view.rows=[{path:'visible',status:'mismatch'},{path:'renamed',status:'match',identity_retained:true},
 {path:'hidden',status:'match',identity_dismissed:true},{path:'copy',status:'mismatch',identity_dismissed:true,identity_duplicate:true},
 {path:'unchecked',status:'unchecked'},{path:'same',status:'match'}];
assert.deepEqual(view.filtered().map(row=>row.path),['visible','renamed']);
view.showHidden=true;assert.deepEqual(view.filtered().map(row=>row.path),['visible','renamed','hidden']);
view.ui.identitySearch.value='hidden';assert.deepEqual(view.filtered().map(row=>row.path),['hidden']);
let note;view.notify=text=>note=text;view.render=()=>{};view.message=()=>{};
view.request=async(url,body)=>{assert.equal(body.action,'restore');return {rows:[]};};
(async()=>{await view.review({path:'hidden'},'restore');assert.match(note,/возвращён/);})().catch(error=>{console.error(error);process.exitCode=1;});
'''
        result=subprocess.run(['node','-'],input=script,text=True,encoding='utf-8',capture_output=True)
        self.assertEqual(result.returncode,0,result.stderr)

    def test_identity_passive_messages_use_shared_notifications(self):
        script=IDENTITY_JS+r'''
const assert=require('node:assert/strict');const view=Object.create(ReportIdentity.prototype);
view.ui={identityMessage:{textContent:'legacy'}};let notice='';view.notify=text=>notice=text;
view.message('Ошибка операции');assert.equal(notice,'Ошибка операции');assert.equal(view.ui.identityMessage.textContent,'');
view.message('');assert.equal(notice,'Ошибка операции');
'''
        result=subprocess.run(['node','-'],input=script,text=True,encoding='utf-8',capture_output=True)
        self.assertEqual(result.returncode,0,result.stderr)
    def test_method_selection_survives_recreation_and_is_scoped_to_library(self):
        script=IDENTITY_JS+r'''
const assert=require('node:assert/strict');
const saved=new Map();globalThis.localStorage={getItem:key=>saved.get(key),setItem:(key,value)=>saved.set(key,value)};
const create=library=>{const view=Object.create(ReportIdentity.prototype);const select=new EventTarget();select.value='local';view.ui={identityMethod:select};view.bindMethod(library);return select;};
const first=create('library-a');first.value='combined';first.dispatchEvent(new Event('change'));
assert.equal(create('library-a').value,'combined');assert.equal(create('library-b').value,'local');
first.value='invalid';first.dispatchEvent(new Event('change'));assert.equal(create('library-a').value,'local');
localStorage.getItem=()=>{throw Error('storage disabled');};assert.equal(create('library-a').value,'local');
'''
        result=subprocess.run(['node','-'],input=script,text=True,encoding='utf-8',capture_output=True)
        self.assertEqual(result.returncode,0,result.stderr)

    def test_hiding_shows_pending_state_and_toast_without_persistent_success_text(self):
        script=IDENTITY_JS+r'''
const assert=require('node:assert/strict');const view=Object.create(ReportIdentity.prototype);
let message='previous message';view.message=text=>message=text;view.render=()=>{};
let finish;view.request=()=>new Promise(resolve=>finish=resolve);
const notices=[];view.notify=text=>notices.push(text);
(async()=>{const pending=view.review({path:'a'},'hide');
 assert.equal(view.reviewBusy,true);assert.equal(view.reviewPath,'a');assert.equal(notices.length,0);
 finish({rows:[],changed:['a']});await pending;assert.equal(message,'');assert.equal(notices.length,1);
 assert.equal(view.reviewBusy,false);assert.equal(view.reviewPath,'');
 view.request=async()=>{throw Error('Не удалось сохранить');};await view.review({path:'a'},'hide');assert.equal(message,'Не удалось сохранить');
 assert.equal(notices.length,1,'Failures must not show a success toast');
})().catch(error=>{console.error(error);process.exitCode=1;});
'''
        result=subprocess.run(['node','-'],input=script,text=True,encoding='utf-8',capture_output=True)
        self.assertEqual(result.returncode,0,result.stderr)

    def test_restore_hidden_records_waits_for_confirmation_and_keeps_mismatch_only_view(self):
        script=IDENTITY_JS+r'''
const assert=require('node:assert/strict');
const view=Object.create(ReportIdentity.prototype);view.ui={identitySearch:{value:''}};
view.rows=[{path:'m',status:'mismatch',identity_dismissed:true},{path:'same',status:'match',identity_dismissed:true},{path:'visible',status:'mismatch'}];
view.render=()=>{};view.message=()=>{};
let calls=[];view.request=async(url,body)=>{calls.push({url,body});return {rows:view.rows.map(row=>({...row,identity_dismissed:false}))};};
globalThis.ReportDialog={confirm:async()=>false};
(async()=>{
 await view.restoreHidden();assert.equal(calls.length,0);
 ReportDialog.confirm=async()=>true;await view.restoreHidden();
 assert.deepEqual(calls[0].body,{action:'restore_all',files:['m','same'],confirm:'RESTORE_IDENTITY_EXCLUSIONS'});
 assert.deepEqual(view.filtered().map(row=>row.path),['m','visible']);
})().catch(error=>{console.error(error);process.exitCode=1;});
'''
        result=subprocess.run(['node','-'],input=script,text=True,encoding='utf-8',capture_output=True)
        self.assertEqual(result.returncode,0,result.stderr)

    def test_embedded_cover_takes_priority_over_the_server_url_for_standalone_reports(self):
        row=public_result({'path':'track.flac','cover_url':'/api/cover?file=track.flac','cover_data_uri':'data:image/png;base64,AA=='})
        self.assertEqual(row['cover_url'],'data:image/png;base64,AA==')

    def test_cards_expose_play_rename_and_hide_without_removed_actions(self):
        script = IDENTITY_JS + r'''
const assert=require('node:assert/strict');
class Node extends EventTarget {
  constructor(tag){super();this.tagName=tag.toUpperCase();this.children=[];this.dataset={};this.attributes={};this.className='';}
  append(...nodes){this.children.push(...nodes);}
  setAttribute(name,value){this.attributes[name]=value;}
  removeAttribute(name){delete this.attributes[name];}
}
globalThis.document={createElement:tag=>new Node(tag),createElementNS:(_,tag)=>new Node(tag)};
const view=Object.create(ReportIdentity.prototype);view.openPaths=new Set();view.busy=false;
const calls=[];view.play=path=>calls.push(['play',path]);view.rename=row=>calls.push(['rename',row.path]);
const row={path:'track.flac',title:'<img src=x>',cover_url:'/api/cover?file=track.flac',tagged_artist:'Artist',tagged_title:'Song',status:'uncertain',checked:false,reasons:['Проверьте название']};
const card=view.card(row,'Спорный результат');
const all=node=>[node,...node.children.flatMap(all)];
const nodes=all(card),find=cls=>nodes.find(n=>(n.className||'').split(' ').includes(cls));
assert.equal(card.tagName,'DETAILS');assert.equal(card.children[0].tagName,'SUMMARY');
const play=find('identity-listen'),rename=find('identity-rename');
assert.equal(all(card.children[0]).includes(play),false);
assert.equal(all(card.children[0]).includes(rename),false);
const footer=card.children[1].children.at(-1);
assert.ok(footer.children.includes(play));assert.ok(footer.children.includes(rename));
assert.deepEqual(footer.children.map(n=>n.textContent),['','Переименовать файл','Убрать из несоответствий','В корзину']);
assert.equal(nodes.some(n=>(n.className||'').includes('page-actions')),false);
play.dispatchEvent(new Event('click',{cancelable:true}));rename.dispatchEvent(new Event('click',{cancelable:true}));
assert.deepEqual(calls,[['play','track.flac'],['rename','track.flac']]);
assert.equal(find('group-title').textContent,'<img src=x>');
const cover=find('music-cover');assert.equal(cover.children[0].attributes.hidden,'');
cover.children[1].dispatchEvent(new Event('error'));assert.equal(cover.children[0].attributes.hidden,undefined);assert.equal(cover.children[1].hidden,true);
view.busy=true;const busy=all(view.card(row,'Спорный результат'));
assert.equal(busy.find(n=>(n.className||'').includes('identity-rename')).disabled,true);
view.busy=false;view.applyRecognized=record=>calls.push(['recognized',record.path]);
const recognizedCard=view.card({...row,checked:true,recognized_artist:'New Artist',recognized_title:'New Title'},'Вероятное несоответствие');
const recognizedFooter=recognizedCard.children[1].children.at(-1);
assert.deepEqual(recognizedFooter.children.map(n=>n.textContent),['','Переименовать файл','Переименовать по распознанному','Убрать из несоответствий','В корзину']);
recognizedFooter.children[2].dispatchEvent(new Event('click',{cancelable:true}));assert.deepEqual(calls.at(-1),['recognized','track.flac']);
'''
        result=subprocess.run(['node','-'],input=script,text=True,encoding='utf-8',capture_output=True)
        self.assertEqual(result.returncode,0,result.stderr)

    def test_trash_requires_real_mode_and_confirmation_then_releases_audio_and_moves_one_file(self):
        script=IDENTITY_JS+r'''
const assert=require('node:assert/strict');const view=Object.create(ReportIdentity.prototype);
view.render=()=>{};view.message=()=>{};view.notify=()=>{};view.notifyAfterReload=()=>{};
let calls=[],moves=[];view.release=async path=>calls.push(['release',path]);
view.afterMove=(result,paths)=>moves.push(paths);
view.request=async(url,body)=>{calls.push([url,body]);return {ok:true,reload:true};};
globalThis.ReportDialog={confirm:async()=>false};
(async()=>{
 view.mode=()=> 'dry-run';await view.trash({path:'one.flac'});assert.equal(calls.length,0);
 view.mode=()=> 'real';await view.trash({path:'one.flac'});assert.equal(calls.length,0);
 ReportDialog.confirm=async()=>true;await view.trash({path:'one.flac'});
 assert.deepEqual(calls,[['release','one.flac'],['/api/trash-file',{file:'one.flac',mode:'real',confirm:'MOVE_TO_TRASH'}]]);
 assert.deepEqual(moves,[['one.flac']]);assert.equal(view.trashBusy,false);
})().catch(error=>{console.error(error);process.exitCode=1;});
'''
        result=subprocess.run(['node','-'],input=script,text=True,encoding='utf-8',capture_output=True)
        self.assertEqual(result.returncode,0,result.stderr)

    def test_rename_previews_before_confirmation_and_cancel_does_not_move_file(self):
        script=IDENTITY_JS+r'''
const assert=require('node:assert/strict');
const view=Object.create(ReportIdentity.prototype);view.render=()=>{};view.message=()=>{};view.notifyAfterReload=()=>{};view.mode=()=> 'real';
const calls=[];view.request=async(url,body)=>{calls.push(body);return {source:'old.flac',destination:'new.flac',status:body.mode==='real'?'renamed':'planned',message:'Done'};};
let reloads=0;globalThis.location={reload:()=>reloads++};
globalThis.ReportDialog={prompt:async()=>null,confirm:async()=>false};
(async()=>{
 const row={path:'old.flac',name:'old.flac'};
 await view.rename(row);assert.equal(calls.length,0);
 ReportDialog.prompt=async()=> 'new.flac';await view.rename(row);
 assert.equal(calls.length,1);assert.equal(calls[0].mode,'dry-run');assert.equal(reloads,0);
 ReportDialog.confirm=async()=>true;await view.rename(row);
 assert.equal(calls.length,3);assert.deepEqual(calls[2],{scope:'single',files:['old.flac'],name:'new.flac',mode:'real',confirm:'RENAME_IDENTITY_FILE'});assert.equal(reloads,1);
 calls.length=0;view.mode=()=> 'dry-run';await view.rename(row);assert.equal(calls.length,1);assert.equal(calls[0].mode,'dry-run');
})().catch(error=>{console.error(error);process.exitCode=1;});
'''
        result=subprocess.run(['node','-'],input=script,text=True,encoding='utf-8',capture_output=True)
        self.assertEqual(result.returncode,0,result.stderr)

    def test_recognized_rename_previews_and_requires_confirmation_and_real_mode(self):
        script=IDENTITY_JS+r'''
const assert=require('node:assert/strict');const view=Object.create(ReportIdentity.prototype);
view.render=()=>{};view.message=()=>{};view.notifyAfterReload=()=>{};view.mode=()=> 'real';let reloads=0;
globalThis.location={reload:()=>reloads++};globalThis.ReportDialog={confirm:async()=>false};
const calls=[];view.request=async(url,body)=>{calls.push({url,body});return {old_tags:{artist:'Old',title:'Old Song'},new_tags:{artist:'New',title:'New Song'},destination:'New Song - New.flac',plan_token:'validated-plan'};};
(async()=>{
 await view.applyRecognized({path:'old.flac'});assert.equal(calls.length,1);assert.equal(calls[0].body.mode,'dry-run');assert.equal(reloads,0);
 ReportDialog.confirm=async()=>true;await view.applyRecognized({path:'old.flac'});
 assert.deepEqual(calls[2],{url:'/api/identity-apply',body:{scope:'single',files:['old.flac'],mode:'real',confirm:'APPLY_RECOGNIZED_IDENTITY',plan_token:'validated-plan'}});assert.equal(reloads,1);
 calls.length=0;view.mode=()=> 'dry-run';await view.applyRecognized({path:'old.flac'});assert.equal(calls.length,1);assert.equal(reloads,1);
})().catch(error=>{console.error(error);process.exitCode=1;});
'''
        result=subprocess.run(['node','-'],input=script,text=True,encoding='utf-8',capture_output=True)
        self.assertEqual(result.returncode,0,result.stderr)

    def test_existing_file_operations_refresh_identity_rows_from_current_report(self):
        script = IDENTITY_JS + r'''
const assert=require('node:assert/strict');
const view=Object.create(ReportIdentity.prototype);view.rows=[{path:'old.flac',checked:true}];
view.request=async()=>({rows:[{path:'new.flac',checked:false}]});
let rendered=0;view.render=()=>rendered++;view.message=()=>{};
view.scheduleRefresh();
setTimeout(()=>{assert.deepEqual(view.rows,[{path:'new.flac',checked:false}]);assert.equal(rendered,1);},150);
'''
        result=subprocess.run(['node','-'],input=script,text=True,encoding='utf-8',capture_output=True)
        self.assertEqual(result.returncode,0,result.stderr)

    def test_embedded_data_is_safe_and_keeps_unchecked_files_available_for_audit(self):
        page = identity_page([{'path':'/music/<script>.flac','name':'</script><img src=x onerror=alert(1)>','tags':[]}])
        data = page.split('<script id="identityData" type="application/json">')[1].split('</script>')[0]
        rows = json.loads(data)
        self.assertEqual(rows[0]['status'], 'unchecked')
        self.assertNotIn('<', data)
        self.assertFalse(rows[0]['checked'])

    def test_result_search_does_not_limit_library_audit(self):
        script = SOURCE_DIALOG_JS.split('(() => {',1)[0] + IDENTITY_JS + r'''
const assert=require('node:assert/strict');
const controller=Object.create(ReportIdentity.prototype);
controller.rows=[{path:'a',status:'unchecked',checked:false,title:'Ёлка',album:'Rare Album'},
 {path:'b',status:'uncertain',checked:false,title:'Local'},
 {path:'c',status:'match',checked:true,title:'Song'},
 {path:'d',status:'not_found',checked:true,title:'Unknown'},
 {path:'e',status:'mismatch',checked:true,title:'Ёлка',album:'Rare Album'},
 {path:'f',status:'mismatch',checked:true,title:'Other'},
 {path:'copy',status:'mismatch',checked:true,title:'Other',identity_duplicate:true},
 {path:'hidden',status:'mismatch',checked:true,title:'Hidden',identity_dismissed:true}];
controller.ui={identitySearch:{value:''}};
assert.deepEqual(controller.filtered().map(r=>r.path),['e','f']);
controller.ui.identitySearch.value='Rare Album';assert.deepEqual(controller.filtered().map(r=>r.path),['e']);
controller.ui.identitySearch.value='елка';assert.deepEqual(controller.filtered().map(r=>r.path),['e']);
controller.ui.identitySearch.value='Нет таких результатов';assert.deepEqual(controller.filtered().map(r=>r.path),[]);
Object.assign(controller.ui,{identityMethod:{value:'acoustid'},identityProgress:{},identityProgressPanel:{hidden:true}});
const fields={'progress':{removeAttribute(name){delete this[name];}},'[data-scan-stage]':{},'[data-scan-details]':{},'[data-scan-file]':{}};
controller.progress=ReportScanProgress.create({querySelector:selector=>fields[selector]});
controller.ui.identityCancel={disabled:false};
controller.rows=Array.from({length:25},(_,i)=>({path:'file-'+i,status:'unchecked'}));
controller.render=()=>{};controller.message=()=>{};
globalThis.location={protocol:'http:'};globalThis.ReportDialog={confirm:async()=>false};
let calls=[];controller.request=async(url,body)=>{calls.push({url,body});if(body){controller.polling=false;return {ok:true,rows:controller.rows,processed:body.scope==='library'?controller.rows.length:body.files.length};}return {ok:true,processed:7,total:25,current:'sample.flac'};};
(async()=>{
 await controller.audit();assert.equal(calls.length,0,'Cancel must not transmit an audio fingerprint');
 Object.defineProperty(globalThis,'crypto',{value:undefined,configurable:true});
 let release;ReportDialog.confirm=()=>new Promise(resolve=>release=resolve);
 const pending=controller.audit();assert.equal(calls.length,0,'Confirmation must be awaited before sending the request');release(false);await pending;assert.equal(calls.length,0);
 ReportDialog.confirm=async()=>true;await controller.audit();
 const call=calls.find(c=>c.body);assert.equal(call.body.scope,'library');assert.equal(call.body.files,undefined);assert.equal(call.body.confirm,'ALLOW_IDENTITY_LOOKUP');assert.equal(call.body.force,false);
 assert.equal(fields['[data-scan-stage]'].textContent,'Проверка соответствия');assert.equal(fields['progress'].max,25);assert.equal(fields['progress'].value,7);assert.match(fields['[data-scan-details]'].textContent,/7.*25.*28%/);assert.equal(fields['[data-scan-file]'].textContent,'sample.flac');
 assert.equal(controller.ui.identityProgressPanel.hidden,false);assert.equal(controller.ui.identityProgress.hidden,true);
 calls=[];await controller.audit(controller.rows[24]);const single=calls.find(c=>c.body);assert.deepEqual(single.body.files,['file-24']);assert.equal(single.body.scope,'single');assert.equal(single.body.force,true);
})().catch(error=>{console.error(error);process.exitCode=1;});
'''
        result=subprocess.run(['node','-'],input=script,text=True,encoding='utf-8',capture_output=True)
        self.assertEqual(result.returncode,0,result.stderr)
