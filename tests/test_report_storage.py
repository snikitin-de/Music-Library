"""Storage views exercise real controller code with an in-memory browser boundary."""
import subprocess
import sys
import unittest
from html.parser import HTMLParser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from report_pagination import REPORT_PAGINATION_JS
from report_source import SOURCE_DIALOG_JS
from report_player import REPORT_PLAYER_JS

try:
    from report_storage import STORAGE_JS, storage_page
except ModuleNotFoundError:
    STORAGE_JS, storage_page = None, None


DOM = r'''
const assert=require('node:assert/strict');
class Node extends EventTarget {
  constructor(tag='div'){super();this.tagName=tag.toUpperCase();this.children=[];this.dataset={};this.attributes={};this.value='';this.hidden=false;this.className='';this.parent=null;this.textContent='';}
  get classList(){return {toggle:(name,on)=>{const parts=new Set(this.className.split(' ').filter(Boolean));if(on)parts.add(name);else parts.delete(name);this.className=[...parts].join(' ');}};}
  append(...nodes){nodes.forEach(node=>{node.remove?.();node.parent=this;this.children.push(node);});}
  replaceChildren(...nodes){this.children.forEach(node=>node.parent=null);this.children=[];this.append(...nodes);}
  insertBefore(node,before){node.remove();node.parent=this;const i=before?this.children.indexOf(before):this.children.length;this.children.splice(i,0,node);}
  remove(){if(this.parent)this.parent.children.splice(this.parent.children.indexOf(this),1);this.parent=null;}
  setAttribute(name,value){this.attributes[name]=String(value);}
  removeAttribute(name){delete this.attributes[name];}
  querySelectorAll(selector){const nodes=this.children.flatMap(node=>[node,...node.querySelectorAll(selector)]);return nodes.filter(node=>selector==='audio'?node.tagName==='AUDIO':selector==='button'?node.tagName==='BUTTON':selector==='progress'?node.tagName==='PROGRESS':selector.startsWith('[data-')?node.attributes[selector.slice(1,-1)]!==undefined:false);}
  querySelector(selector){return this.querySelectorAll(selector)[0]||null;}
}
const elements=new Map();
globalThis.document=Object.assign(new EventTarget(),{getElementById:id=>elements.get(id),createElement:tag=>new Node(tag),createTextNode:text=>{const node=new Node('#text');node.textContent=text;return node;}});
globalThis.location={protocol:'http:'};
globalThis.window=new EventTarget();
globalThis.IntersectionObserver=window.IntersectionObserver=class{constructor(callback){this.callback=callback;}observe(){}};
function mount(storage){for(const suffix of ['','Metrics','Search','List','Empty','Pagination','Refresh','Actions','DeleteAll','TrashAll','Progress','ProgressPanel','Cancel'])elements.set(storage+suffix,new Node());
 const panel=elements.get(storage+'Pagination');panel.dataset.autoLoad='true';panel.append(new Node('button'));
 const progress=elements.get(storage+'ProgressPanel');progress.append(new Node('progress'));
 for(const attr of ['data-scan-stage','data-scan-details','data-scan-file']){const node=new Node();node.setAttribute(attr,'');progress.append(node);}}
const row={file:'Artist/Album/Track.flac',path:'C:/Quarantine/Artist/Album/Track.flac',name:'Track.flac',folder:'Artist/Album',format:'FLAC',size:1048576,mtime_ns:10};
function make(storage='quarantine',mode=()=> 'dry-run'){
 mount(storage);const notices=[],noticeOptions=[],events=[],changes=[];
 const view=new ReportStorage({storage,title:storage==='trash'?'Корзина':'Карантин',mode,metadata:async()=>null,notify:(text,options)=>{notices.push(text);noticeOptions.push(options);},release:async path=>events.push(['release',path]),onChanged:result=>changes.push(result)});
 view.pager.activate();
 return {view,notices,noticeOptions,events,changes};
}
const all=node=>[node,...node.children.flatMap(all)];
const finish=promise=>promise.catch(error=>{console.error(error);process.exitCode=1;});
'''


class ReportStorageTests(unittest.TestCase):
    def test_queue_change_callback_receives_current_view_on_render_and_metadata(self):
        self.run_js(r'''
const {view}=make();view.rows=[row];let updates=0;
view.onTracksChanged=current=>{assert.equal(current,view);assert.equal(current.playableTracks().length,1);updates++;};
view.render();assert.equal(updates,1);view.applyTrack(view.ui.list.children[0],{tags:[{kind:'title',value:'New title'}]});assert.equal(updates,2);
''')

    def test_storage_cover_controls_shared_player_queue_pause_and_filtered_source(self):
        self.run_js(REPORT_PLAYER_JS+r'''
finish((async()=>{
 const {view}=make();
 class Audio extends EventTarget{constructor(){super();this.paused=true;this.ended=false;}pause(){this.paused=true;this.dispatchEvent(new Event('pause'));}load(){}removeAttribute(){}}
 const audio=new Audio();const player=new ReportPlayer(audio,{normalizePath:p=>p.toLowerCase(),play:async()=>{audio.paused=false;audio.dispatchEvent(new Event('play'));},seek:async()=>{},onUpdate:()=>view.syncPlaying()});
 view.playbackState=()=>({path:player.track?.path||'',playing:!audio.paused&&!audio.ended});
 view.play=async(track,queue,scope)=>{player.setQueue(queue,scope);await player.toggle(track);};
 view.rows=[row,{...row,file:'other.opus',path:'C:/Quarantine/other.opus',name:'other.opus'},{...row,file:'cover.jpg',format:'JPG',path:'C:/Quarantine/cover.jpg'}];view.render();
 const first=view.ui.list.children[0],button=first._refs.playButton;assert.equal(button.tagName,'BUTTON');button.dispatchEvent(new Event('click'));await new Promise(resolve=>setImmediate(resolve));
 assert.equal(player.track.path,row.path);assert.equal(player.queueScope,'quarantine');assert.equal(player.queue.length,2);assert.equal(button.attributes['aria-pressed'],'true');assert.match(first.className,/is-playing-track/);
 button.dispatchEvent(new Event('click'));await new Promise(resolve=>setImmediate(resolve));assert.equal(audio.paused,true);assert.equal(button.attributes['aria-pressed'],'false');
 await player.step(1);assert.equal(player.track.path,'C:/Quarantine/other.opus');assert.equal(view.ui.list.children[1]._refs.playButton.attributes['aria-pressed'],'true');
 assert.equal(view.ui.list.children[2]._refs.playButton.disabled,true);
 view.ui.search.value='other';view.render();assert.equal(view.playableTracks().length,1);assert.equal(view.ui.list.children[0]._refs.playButton.attributes['aria-pressed'],'true');
})());
''')

    def test_table_hydrates_only_mounted_rows_with_bounded_requests_and_retains_details(self):
        self.run_js(r'''
finish((async()=>{
 const {view}=make();const pending=[],seen=[];
 view.getMetadata=item=>{seen.push(item.file);return new Promise(resolve=>pending.push(resolve));};
 view.rows=Array.from({length:25},(_,i)=>({...row,file:i+'.flac',path:'C:/Q/'+i+'.flac'}));view.render();
 assert.equal(seen.length,4);assert.equal(view.ui.list.children.length,10);
 const track={name:'file.flac',duration:215,tags:[{kind:'title',label:'название',value:'<Title>'},{kind:'artist',label:'исполнитель',value:'Artist'},{kind:'album',label:'альбом',value:'Album'}]};
 while(pending.length){pending.shift()(track);await new Promise(resolve=>setImmediate(resolve));}
 assert.equal(seen.length,10);const first=view.ui.list.children[0];assert.equal(first.tagName,'TBODY');assert.equal(first._refs.title.textContent,'<Title>');assert.equal(first._refs.artist.textContent,'Artist');assert.equal(first._refs.album.textContent,'Album');assert.equal(first._refs.duration.textContent,'3:35');
 const toggle=all(first).find(n=>n.className==='music-details-toggle');toggle.dispatchEvent(new Event('click'));assert.equal(first.children[1].hidden,false);
 view.render();assert.equal(view.ui.list.children[0].children[1].hidden,false);assert.equal(seen.length,10);
 view.pager.more();assert.equal(view.ui.list.children.length,20);assert.equal(seen.length,14);
})());
''')

    def test_bulk_retains_destination_reservations_in_preview_and_commit(self):
        self.run_js(r'''
finish((async()=>{
 const {view}=make('quarantine',()=> 'real');const first={...row,file:'a.flac'},second={...row,file:'a__trash_1.flac'};const commits=[];
 view.request=async(url,body)=>{
  if(!body)return {root:'C:/Quarantine',files:[first,second],skipped:0};
  if(body.mode==='real'){commits.push(body);return {status:'moved'};}
  assert.deepEqual(body.reserved_destinations,body.file==='a.flac'?[]:['a__trash_1.flac']);
  return {...body,source:row.path,plan_token:'p',destination_file:body.file==='a.flac'?'a__trash_1.flac':'a__trash_1__trash_1.flac'};
 };
 ReportDialog={confirm:async()=>true};await view.operateAll('trash');
 assert.equal(commits.length,2);assert.deepEqual(commits[0].reserved_destinations,[]);assert.deepEqual(commits[1].reserved_destinations,['a__trash_1.flac']);
})());
''')

    def test_bulk_failed_response_reports_uncertain_current_file_without_false_deleted_count(self):
        self.run_js(r'''
finish((async()=>{
 const {view,notices,noticeOptions}=make('trash',()=> 'real');let listed=0;
 view.request=async(url,body)=>{
  if(!body)return {root:'C:/Trash',files:++listed===1?[row]:[],skipped:0};
  if(body.mode==='dry-run')return {...body,source:row.path,plan_token:'p'};
  throw Error('Действие выполнено, но запись результата в журнал не удалась.');
 };
 ReportDialog={confirm:async()=>true};await view.operateAll('delete');
 assert.match(noticeOptions.at(-1).details,/Результат.*не подтверждён/);assert.match(noticeOptions.at(-1).details,/Track.flac/);
 assert.ok(notices.at(-1).length<100);assert.doesNotMatch(notices.at(-1),/Track.flac|журнал|\n/);
 assert.doesNotMatch(notices.at(-1),/Удалено: 0/);assert.deepEqual(view.rows,[]);
})());
''')

    def test_page_action_buttons_refresh_or_start_the_correct_bulk_action(self):
        self.run_js(r'''
const {view}=make();const actions=[];view.load=()=>actions.push('refresh');view.operateAll=action=>actions.push(action);
for(const suffix of ['Refresh','DeleteAll','TrashAll']){view.ui.actions.open=true;elements.get('quarantine'+suffix).dispatchEvent(new Event('click'));assert.equal(view.ui.actions.open,false);}
assert.deepEqual(actions,['refresh','delete','trash']);
''')

    def test_bulk_preparation_can_be_stopped_and_missing_plan_never_reaches_confirmation(self):
        self.run_js(r'''
finish((async()=>{
 for(const stop of [true,false]){
  const {view,events,notices}=make('trash',()=> 'real');let asked=0,commits=0;
  view.request=async(url,body)=>{
   if(!body)return {files:[row],root:'C:/Trash',skipped:0};
   if(body.mode==='real')commits++;
   if(stop)view.ui.cancel.dispatchEvent(new Event('click'));
   return {...body,source:row.path,plan_token:stop?'p':null};
  };
  ReportDialog={confirm:async()=>{asked++;return true;}};await view.operateAll('delete');
  assert.equal(asked,0);assert.equal(commits,0);assert.deepEqual(events,[]);assert.equal(view.busy,false);assert.ok(notices.length);
 }
})());
''')

    def test_bulk_uses_fresh_entire_folder_and_only_confirmed_snapshot(self):
        self.run_js(r'''
finish((async()=>{
 const {view,events,notices}=make('quarantine',()=> 'real');view.rows=[row];view.ui.search.value='Track';
 const second={...row,file:'other.opus',path:'C:/Quarantine/other.opus',name:'other.opus',size:2};
 const calls=[],dialogs=[];let loads=0;
 view.request=async(url,body)=>{
   calls.push(body||'list');
   if(!body){loads++;return {ok:true,root:'C:/Quarantine',files:loads===1?[row,second]:[{...row,file:'new.flac'}],skipped:0};}
   if(body.mode==='dry-run')return {ok:true,...body,source:body.file===row.file?row.path:second.path,plan_token:'plan:'+body.file};
   assert.equal(body.plan_token,'plan:'+body.file);assert.equal(body.confirm,'MOVE_STORAGE_TO_TRASH');
   const bar=view.ui.progresspanel.querySelector('progress');assert.equal(bar.max,2);assert.equal(bar.value,body.file===row.file?0:1);
   assert.equal(view.ui.refresh.disabled,true);assert.equal(view.ui.deleteall.disabled,true);
   return {ok:true,status:'moved'};
 };
 ReportDialog={confirm:async(text,options)=>{dialogs.push({text,options});assert.equal(calls.filter(x=>x?.mode==='real').length,0);return true;}};
 await view.operateAll('trash');
 assert.equal(dialogs.length,1);assert.match(dialogs[0].text,/2/);assert.match(dialogs[0].text,/C:\/Quarantine/);assert.match(dialogs[0].text,/поиск|поиска/);
 assert.deepEqual(calls.filter(x=>x?.mode==='real').map(x=>x.file),[row.file,'other.opus']);
 assert.deepEqual(events,[['release',row.path],['release',second.path]]);assert.equal(view.rows[0].file,'new.flac');
 assert.match(notices.at(-1),/2 из 2/);assert.equal(view.busy,false);assert.equal(view.ui.progress.hidden,true);
})());
''')

    def test_bulk_cancel_dry_run_and_incomplete_listing_never_commit(self):
        self.run_js(r'''
finish((async()=>{
 for(const mode of ['dry-run','real']){
  const {view,events}=make('trash',()=>mode);const calls=[];
  view.request=async(url,body)=>{calls.push(body);return body?{source:row.path,plan_token:'p',...body}:{files:[row],root:'C:/Trash',skipped:0};};
  ReportDialog={confirm:async(text,options)=>{assert.match(text,/необратим/i);assert.equal(options.danger,mode==='real');return mode==='dry-run';}};
  await view.operateAll('delete');assert.equal(calls.filter(x=>x?.mode==='real').length,0);assert.deepEqual(events,[]);assert.equal(view.busy,false);
 }
 const {view,notices,noticeOptions}=make('trash',()=> 'real');let asked=0;
 view.request=async()=>({files:[row],root:'C:/Trash',skipped:1});ReportDialog.confirm=async()=>{asked++;return true;};
 await view.operateAll('delete');assert.equal(asked,0);assert.match(noticeOptions.at(-1).details,/прочитать|пропущ/i);
})());
''')

    def test_bulk_stops_after_current_file_on_cancel_error_or_mode_change(self):
        self.run_js(r'''
finish((async()=>{
 for(const reason of ['cancel','error','mode']){
  const {view,notices,noticeOptions}=make('trash',()=> 'real');let commits=0,loads=0;
  view.request=async(url,body)=>{
   if(!body){loads++;return {files:[row,{...row,file:'second.flac',path:'C:/Trash/second.flac'}],root:'C:/Trash',skipped:0};}
   if(body.mode==='dry-run')return {...body,source:body.file,plan_token:'p'};
   commits++;if(reason==='error')throw Error('Файл изменился');
   if(reason==='cancel')view.ui.cancel.dispatchEvent(new Event('click'));else view.mode=()=> 'dry-run';
   return {status:'deleted'};
  };
  ReportDialog={confirm:async()=>true};await view.operateAll('delete');
  assert.equal(commits,1);assert.equal(loads,2);assert.equal(view.busy,false);assert.match(notices.at(-1),/из 2/);
  if(reason==='error')assert.match(noticeOptions.at(-1).details,/Файл изменился/);
 }
 const {view}=make('quarantine',()=> 'real');let commits=0;
 view.request=async(url,body)=>body?(body.mode==='real'?(commits++,{}):{...body,source:row.path,plan_token:'p'}):{files:[row],root:'C:/Quarantine',skipped:0};
 view.release=async()=>{view.mode=()=> 'dry-run';};ReportDialog={confirm:async()=>true};await view.operateAll('delete');assert.equal(commits,0);
})());
''')

    def test_failed_empty_listing_does_not_claim_the_folder_is_empty(self):
        self.run_js(r'''
finish((async()=>{
 const {view,notices,noticeOptions}=make();view.request=async()=>{throw Error('Нет доступа');};
 await view.load();assert.equal(view.ui.empty.hidden,false);assert.match(view.ui.empty.textContent,/Не удалось загрузить/);assert.match(notices.at(-1),/Не удалось загрузить/);assert.equal(noticeOptions.at(-1).details,'Нет доступа');
 view.request=async()=>({files:[],root:'Quarantine'});await view.load();assert.equal(view.loadError,false);assert.equal(view.ui.empty.textContent,'Файлов пока нет.');
})());
''')

    def test_failed_commit_refreshes_actual_list_and_preserves_operation_error_notice(self):
        self.run_js(r'''
finish((async()=>{
 const {view,notices,noticeOptions}=make('trash',()=> 'real');view.rows=[row];view.render();
 globalThis.ReportDialog={confirm:async()=>true};
 let previews=0,commits=0,loads=0;
 view.request=async(url,body)=>{
   if(!body){loads++;return {files:[],root:'Trash'};}
   if(body.mode==='dry-run'){previews++;return {source:row.path,plan_token:'plan'};}
   commits++;throw Error('Действие выполнено, но запись результата в журнал не удалась.');
 };
 await view.operate(row,'delete');
 assert.equal(previews,1);assert.equal(commits,1);assert.equal(loads,1);
 assert.deepEqual(view.rows,[]);assert.equal(view.busy,false);assert.match(noticeOptions.at(-1).details,/журнал/);
})());
''')

    def run_js(self, body):
        self.assertIsNotNone(STORAGE_JS, 'The storage controller must be implemented')
        result = subprocess.run(['node', '-'], input=DOM + SOURCE_DIALOG_JS.split('(() => {')[0] + REPORT_PAGINATION_JS + STORAGE_JS + body,
                                text=True, encoding='utf-8', capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_load_searches_all_records_before_incremental_mount_and_refreshes_on_activation(self):
        self.run_js(r'''
finish((async()=>{
 const {view}=make();let calls=0;
 globalThis.fetch=async(url,options)=>{assert.equal(url,'/api/storage-files?storage=quarantine');assert.equal(options?.method,undefined);calls++;return {ok:true,json:async()=>({ok:true,storage:'quarantine',root:'C:/Quarantine',files:Array.from({length:25},(_,i)=>({...row,name:'Track '+i+'.flac',file:'Artist/Album/Track '+i+'.flac',path:'C:/Quarantine/Artist/Album/Track '+i+'.flac'})),skipped:0})};};
 await view.activate();assert.equal(calls,1);assert.equal(view.rows.length,25);assert.equal(elements.get('quarantineList').children.length,10);
 assert.equal(elements.get('quarantinePagination').querySelector('button').hidden,true);
 assert.match(elements.get('quarantineMetrics').textContent,/25/);assert.equal(view.root,'C:/Quarantine');
 const search=elements.get('quarantineSearch');search.value='track 24';search.dispatchEvent(new Event('input'));
 assert.equal(elements.get('quarantineList').children.length,1);assert.ok(all(elements.get('quarantineList')).some(n=>n.textContent==='Track 24.flac'));
 search.value='album';search.dispatchEvent(new Event('input'));assert.equal(view.filtered().length,25);assert.equal(view.pager.limit,10);
 search.value='flac';assert.equal(view.filtered().length,25);search.value='c:/quarantine';assert.equal(view.filtered().length,25);
 await view.activate();assert.equal(calls,2,'Every activation reloads storage');
 view.request=async()=>({ok:true,storage:'quarantine',root:'C:/Quarantine',files:[],skipped:0});await view.load();assert.equal(view.rows.length,0);assert.equal(elements.get('quarantineEmpty').hidden,false);
})());
''')

    def test_stale_loads_and_errors_do_not_replace_latest_rows(self):
        self.run_js(r'''
finish((async()=>{
 const {view,notices}=make();const pending=[];view.request=()=>new Promise((resolve,reject)=>pending.push({resolve,reject}));
 const old=view.load(),latest=view.load();pending[1].resolve({storage:'quarantine',root:'new',files:[row]});await latest;
 pending[0].resolve({storage:'quarantine',root:'old',files:[]});await old;assert.equal(view.rows.length,1);assert.equal(view.root,'new');
 const stale=view.load(),fresh=view.load();pending[3].resolve({root:'newer',files:[row]});await fresh;pending[2].reject(Error('stale error'));await stale;assert.equal(notices.length,0);
 view.request=async()=>{throw Error('Нет доступа');};await view.load();assert.equal(view.rows.length,1);assert.deepEqual(notices,['Не удалось загрузить файлы.']);assert.equal(view.loading,false);
})());
''')

    def test_dry_run_and_cancel_never_commit_and_show_file_path_and_irreversibility(self):
        self.run_js(r'''
finish((async()=>{
 const {view,events}=make();const calls=[],dialogs=[];view.rows=[row];view.render();
 view.request=async(url,body)=>{calls.push({url,body});return {ok:true,status:'planned',source:row.path,destination:null,size:row.size,plan_token:'plan',action:body.action};};
 globalThis.ReportDialog={confirm:async(text,options)=>{dialogs.push({text,options});return true;}};
 await view.operate(row,'delete');assert.deepEqual(calls,[{url:'/api/storage-operation',body:{storage:'quarantine',file:'Artist/Album/Track.flac',action:'delete',mode:'dry-run'}}]);
 assert.equal(dialogs[0].options.confirmText,'Понятно');assert.ok(dialogs[0].text.includes(row.name));assert.ok(dialogs[0].text.includes(row.path));assert.match(dialogs[0].text,/необратим|восстановить нельзя/i);assert.match(dialogs[0].text,/Применить изменения/);assert.deepEqual(events,[]);
 view.mode=()=> 'real';ReportDialog.confirm=async()=>false;await view.operate(row,'delete');assert.equal(calls.length,2);assert.equal(view.busy,false);assert.equal(view.pendingPath,'');assert.deepEqual(events,[]);
})());
''')

    def test_real_actions_use_preview_token_then_release_commit_reload_and_callback(self):
        self.run_js(r'''
finish((async()=>{
 for(const [storage,action,confirmation,label] of [['quarantine','trash','MOVE_STORAGE_TO_TRASH','В корзину'],['quarantine','delete','DELETE_STORAGE_FILE','Удалить навсегда'],['trash','delete','DELETE_STORAGE_FILE','Удалить навсегда']]){
  const {view,events,notices,changes}=make(storage,()=> 'real');view.rows=[row];view.render();const calls=[];
  view.request=async(url,body)=>{calls.push({url,body});events.push([body?.mode||'load']);return body?{ok:true,status:body.mode==='real'?'done':'planned',source:row.path,destination:'C:/Trash/Track.flac',size:row.size,plan_token:'token-1',action}:{ok:true,storage,root:'C:/Storage',files:[],skipped:0};};
  ReportDialog={confirm:async(text,options)=>{assert.equal(options.confirmText,label);assert.equal(!!options.danger,action==='delete');assert.ok(text.includes(row.path));return true;}};
  await view.operate(row,action);
  assert.deepEqual(calls[1].body,{storage,file:'Artist/Album/Track.flac',action,mode:'real',confirm:confirmation,plan_token:'token-1'});
  assert.deepEqual(events,[['dry-run'],['release',row.path],['real'],['load']]);assert.equal(changes.length,1);assert.equal(notices.length,1);assert.equal(view.rows.length,0);assert.equal(view.busy,false);
 }
})());
''')

    def test_mode_changes_missing_tokens_and_overlap_cannot_commit(self):
        self.run_js(r'''
finish((async()=>{
 const {view,events,notices}=make('quarantine',()=> 'real');view.rows=[row];let calls=[],resolvePreview;
 view.request=async(url,body)=>{calls.push(body);return await new Promise(resolve=>resolvePreview=resolve);};
 const operation=view.operate(row,'delete');await view.operate(row,'trash');assert.equal(calls.length,1);assert.equal(view.busy,true);
 const buttons=all(elements.get('quarantineList')).filter(n=>n.tagName==='BUTTON');assert.equal(buttons.length,4);assert.ok(buttons.every(n=>n.disabled));
 ReportDialog={confirm:async()=>{view.mode=()=> 'dry-run';return true;}};
 resolvePreview({ok:true,status:'planned',source:row.path,plan_token:'token',action:'delete'});await operation;assert.equal(calls.length,1);assert.deepEqual(events,[]);
 view.mode=()=> 'real';ReportDialog.confirm=async()=>true;view.request=async(url,body)=>{calls.push(body);return {ok:true,status:'planned',source:row.path,action:'delete'};};await view.operate(row,'delete');assert.equal(calls.length,2);assert.deepEqual(events,[]);assert.ok(notices.length);
 view.request=async()=>{throw Error('Файл изменился');};await view.operate(row,'delete');assert.equal(notices.at(-1),'Не удалось удалить файл.');assert.equal(view.busy,false);
 const trash=make('trash',()=> 'real').view;trash.request=()=>{throw Error('Invalid action reached API');};await trash.operate(row,'trash');assert.equal(trash.busy,false);
})());
''')

    def test_mode_is_rechecked_after_release_and_pending_controls_stay_visible(self):
        self.run_js(r'''
finish((async()=>{
 const {view}=make('quarantine',()=> 'real');view.rows=[row];let calls=[];view.request=async(url,body)=>{calls.push(body);return {ok:true,source:row.path,destination:null,size:row.size,plan_token:'p',action:'delete'};};
 ReportDialog={confirm:async()=>true};let released;view.release=()=>new Promise(resolve=>released=resolve);
 const pending=view.operate(row,'delete');await new Promise(resolve=>setImmediate(resolve));
 const nodes=all(elements.get('quarantineList'));assert.ok(nodes.some(n=>n.textContent==='Удаляю…'));assert.ok(nodes.filter(n=>n.tagName==='BUTTON').every(n=>n.disabled));assert.ok(nodes.some(n=>n.attributes['aria-busy']==='true'));
 view.mode=()=> 'dry-run';released();await pending;assert.equal(calls.length,1);
})());
''')

    def test_escaped_row_text_and_context_actions_match_storage(self):
        self.run_js(r'''
for(const storage of ['quarantine','trash']){
 const {view}=make(storage);view.rows=[{...row,name:'<img onerror=evil>',folder:'<script>bad</script>'}];view.pager.activate();view.render();
 const nodes=all(elements.get(storage+'List')),labels=nodes.filter(n=>n.tagName==='BUTTON').map(n=>n.textContent);
 assert.equal(nodes.filter(n=>n.tagName==='IMG'||n.tagName==='SCRIPT'||n.tagName==='AUDIO').length,0);assert.ok(nodes.some(n=>n.textContent==='<img onerror=evil>'));
 assert.ok(labels.includes('Удалить навсегда'));assert.equal(labels.includes('В корзину'),storage==='quarantine');assert.ok(nodes.some(n=>(n.className||'').split(' ').includes('menu-danger')));
}
''')

    def test_requests_reject_server_errors_and_standalone_file_mode(self):
        self.run_js(r'''
finish((async()=>{
 const {view}=make();let seen;
 globalThis.fetch=async(url,options)=>{seen={url,options};return {ok:false,json:async()=>({ok:false,error:'Нет доступа'})};};
 await assert.rejects(()=>view.request('/api/storage-operation',{storage:'trash',file:'one.flac',action:'delete',mode:'dry-run'}),/Нет доступа/);
 assert.equal(seen.options.method,'POST');assert.equal(JSON.parse(seen.options.body).file,'one.flac');assert.equal(seen.options.headers['Content-Type'],'application/json');
 location.protocol='file:';await assert.rejects(()=>view.request('/api/storage-files?storage=trash'),/локальный сервер/);
})());
''')

    def test_menu_stays_inside_viewport_and_closes_before_rows_are_replaced(self):
        self.run_js(r'''
const {view}=make();view.rows=[row];view.render();
const menu={style:{},offsetWidth:246,offsetHeight:98};const button={getBoundingClientRect:()=>({right:1100,bottom:790})};
window.innerWidth=1000;window.innerHeight=800;view.positionMenu(button,menu);
assert.equal(menu.style.left,'746px');assert.equal(menu.style.top,'694px');
button.getBoundingClientRect=()=>({right:120,bottom:90});view.positionMenu(button,menu);
assert.equal(menu.style.left,'8px');assert.equal(menu.style.top,'94px');
const details={open:true};view.openMenu={details,button};view.render();assert.equal(details.open,false);assert.equal(view.openMenu,null);
let focused=0;button.focus=()=>focused++;view.openMenu={details:{open:true},button};const escape=new Event('keydown');escape.key='Escape';document.dispatchEvent(escape);assert.equal(focused,1);assert.equal(view.openMenu,null);
const outsideDetails={open:true,contains:()=>false};view.openMenu={details:outsideDetails,button};document.dispatchEvent(new Event('click'));assert.equal(outsideDetails.open,false);
''')

    def test_row_menu_binds_exact_single_file_action_and_mode_is_captured_after_preview(self):
        self.run_js(r'''
finish((async()=>{
 const {view,events}=make('quarantine',()=> 'real');view.rows=[row];view.render();const calls=[],dialogs=[];let preview;
 view.request=(url,body)=>{calls.push(body);return new Promise(resolve=>preview=resolve);};
 ReportDialog={confirm:async(text,options)=>{dialogs.push(options);return true;}};
 const buttons=all(elements.get('quarantineList')).filter(n=>n.tagName==='BUTTON');
 buttons.find(n=>n.textContent==='В корзину').dispatchEvent(new Event('click'));
 assert.deepEqual(calls[0],{storage:'quarantine',file:'Artist/Album/Track.flac',action:'trash',mode:'dry-run'});
 view.mode=()=> 'dry-run';preview({ok:true,status:'planned',source:row.path,destination:'C:/Trash/Track.flac',size:row.size,plan_token:'token',action:'trash'});
 await new Promise(resolve=>setImmediate(resolve));assert.equal(dialogs[0].confirmText,'Понятно');assert.equal(calls.length,1);assert.deepEqual(events,[]);
 const next=all(elements.get('quarantineList')).filter(n=>n.tagName==='BUTTON');next.find(n=>n.textContent==='Удалить навсегда').dispatchEvent(new Event('click'));
 assert.deepEqual(calls[1],{storage:'quarantine',file:'Artist/Album/Track.flac',action:'delete',mode:'dry-run'});
 preview({ok:true,status:'planned',source:row.path,destination:null,size:row.size,plan_token:'token',action:'delete'});await new Promise(resolve=>setImmediate(resolve));
 assert.equal(calls.length,2);assert.equal(view.busy,false);
})());
''')

    def test_template_scopes_ids_and_retains_accessible_fallback_paging(self):
        self.assertIsNotNone(storage_page)
        class Tags(HTMLParser):
            def __init__(self): super().__init__(); self.nodes=[]
            def handle_starttag(self, tag, attrs): self.nodes.append((tag, dict(attrs)))
        for kind, title in [('quarantine','Карантин'),('trash','Корзина')]:
            page=storage_page(kind,title);parsed=Tags();parsed.feed(page)
            ids={attrs['id']:(tag,attrs) for tag,attrs in parsed.nodes if 'id' in attrs}
            for suffix in ['', 'Metrics','Search','List','Empty','Pagination','Refresh']:self.assertIn(kind+suffix,ids)
            self.assertEqual(ids[kind+'Search'][1]['placeholder'],'Исполнитель, альбом или трек')
            self.assertEqual(ids[kind+'Pagination'][1]['data-auto-load'],'true')
            self.assertEqual(ids[kind][1]['data-page'],kind)
        with self.assertRaises(ValueError):storage_page('library','Музыка')


if __name__ == '__main__':
    unittest.main()
