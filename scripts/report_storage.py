"""Scoped Quarantine and Trash pages for the standalone music report."""
from html import escape
from report_controls import page_actions_html, scan_progress_panel


def storage_page(kind: str, title: str, heading=None, search=None) -> str:
    if kind not in {'quarantine', 'trash'}:
        raise ValueError('Unknown storage page')
    heading = heading or f'<h1>{escape(title)}</h1><p class="music-summary" id="{kind}Metrics" aria-live="polite"></p>'
    search = search or f'''<div class="search-control page-search track-search" role="search" aria-label="Поиск: {escape(title)}">
      <input id="{kind}Search" type="search" placeholder="Исполнитель, альбом или трек" aria-label="Поиск: {escape(title)}" aria-controls="{kind}List"></div>'''
    buttons = f'<button id="{kind}Refresh" type="button">Обновить</button>'
    if kind == 'quarantine':
        buttons += f'<button id="{kind}TrashAll" type="button">Переместить всё в корзину</button>'
    buttons += f'<button class="menu-danger" id="{kind}DeleteAll" type="button">Удалить всё</button>'
    actions = page_actions_html(kind+'Actions', 'Действия: '+title, buttons)
    return f'''<section class="report-view storage-page" data-page="{kind}" id="{kind}" hidden aria-label="{escape(title)}">
      <div class="header">{heading}</div>{search}
      {actions}
      <div class="quarantine-panel visible" id="{kind}Progress" hidden>
        {scan_progress_panel(kind+'ProgressPanel')}
        <button class="small" id="{kind}Cancel" type="button" title="Остановить после текущего файла">Остановить</button>
      </div>
      <table class="music-list storage-list" id="{kind}List" aria-label="{escape(title)}" hidden>
        <thead><tr>
          <th class="music-track-number" scope="col">#</th><th scope="col">Название</th>
          <th class="music-track-artist" scope="col">Исполнитель</th><th class="music-track-album" scope="col">Альбом</th>
          <th class="music-track-duration" scope="col" aria-label="Длительность"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/></svg></th>
          <th class="music-track-control" scope="col" aria-label="Действия с файлом"></th>
        </tr></thead>
      </table>
      <div class="empty" id="{kind}Empty" hidden>Файлов пока нет.</div>
      <div class="list-pagination" id="{kind}Pagination" data-auto-load="true" hidden><button class="small" type="button">Показать ещё</button></div>
    </section>'''


STORAGE_CSS = r'''
.storage-page .empty { display: block; }
.storage-item:has(> .music-track-details:not([hidden])) > .music-track-row > * { background: var(--panel); border-bottom-left-radius: 0; border-bottom-right-radius: 0; }
.storage-item .music-track-panel { padding: 12px 16px 16px; }
.storage-item .music-track-text { width: 100%; }
.storage-page .music-list .music-track-row .music-track-index { visibility: visible; }
.storage-item.is-current-track .music-title { color: var(--good); }
.storage-item.is-current-track > .music-track-row > * { background: #ffffff0b; }
.storage-actions { position: relative; flex-shrink: 0; }
.storage-actions > summary { list-style: none; cursor: pointer; }
.storage-actions > summary::-webkit-details-marker { display: none; }
.storage-actions > summary[aria-disabled="true"] { cursor: not-allowed; opacity: .4; }
.storage-actions .report-menu { position: fixed; z-index: 100; inset: auto; width: min(246px, calc(100vw - 48px)); max-height: calc(100dvh - 16px); overflow: auto; }
.storage-pending { color: var(--muted); font-size: 12px; }
'''


STORAGE_JS = r'''
class ReportStorage {
  constructor({storage,title,mode=()=> 'dry-run',notify=()=>{},release=async()=>{},onChanged=()=>{},metadata=null,play=async()=>{},playbackState=()=>({}),onTracksChanged=()=>{}}) {
    if(!['quarantine','trash'].includes(storage))throw new Error('Неизвестная папка.');
    this.storage=storage;this.title=title;this.mode=mode;this.notify=notify;this.release=release;this.onChanged=onChanged;
    this.play=play;this.playbackState=playbackState;this.onTracksChanged=onTracksChanged;
    this.rows=[];this.root='';this.skipped=0;this.busy=false;this.loading=false;this.pendingPath='';this.pendingAction='';this.loadVersion=0;
    this.openFiles=new Set();this.metadataCache=new Map();this.metadataTasks=[];this.metadataActive=0;
    this.getMetadata=metadata||((row)=>this.request('/api/storage-metadata?storage='+encodeURIComponent(this.storage)+'&file='+encodeURIComponent(row.file)).then(result=>result.track));
    this.ui=Object.fromEntries(['Metrics','Search','List','Empty','Pagination','Refresh','Actions','DeleteAll','TrashAll','Progress','ProgressPanel','Cancel'].map(suffix=>[suffix.toLowerCase(),document.getElementById(storage+suffix)]));
    this.page=document.getElementById(storage);
    this.progress=ReportScanProgress.create(this.ui.progresspanel);this.ui.progress.hidden=true;
    this.ui.progresspanel.querySelector('progress').setAttribute('aria-label','Прогресс обработки файлов');
    this.pager=new ReportPagedList(this.ui.list,this.ui.pagination,this.page,card=>{this.hydrate(card);this.syncCard(card);});
    this.ui.search.addEventListener('input',()=>{this.pager.limit=10;this.render();});
    this.ui.refresh.addEventListener('click',()=>{this.ui.actions.open=false;void this.load();});
    this.ui.deleteall.addEventListener('click',()=>{this.ui.actions.open=false;void this.operateAll('delete');});
    this.ui.trashall?.addEventListener('click',()=>{this.ui.actions.open=false;void this.operateAll('trash');});
    this.ui.cancel.addEventListener('click',()=>{this.cancelled=true;this.ui.cancel.disabled=true;this.ui.cancel.textContent='Останавливаю…';});
    document.addEventListener('click',event=>{if(this.openMenu&&!this.openMenu.details.contains(event.target))this.closeMenu();});
    document.addEventListener('keydown',event=>{if(event.key==='Escape')this.closeMenu(true);});
    document.addEventListener('scroll',()=>this.closeMenu(),true);
    window.addEventListener('resize',()=>this.closeMenu());
    this.render();
  }
  activate() {this.pager.activate();return this.load();}
  async request(url,body) {
    if(!['http:','https:'].includes(location.protocol))throw new Error('Чтобы открыть папку, запустите локальный сервер отчёта.');
    const response=await fetch(url,body?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}:{});
    const data=await response.json();
    if(!response.ok||!data.ok)throw new Error(data.error||'Не удалось выполнить запрос.');
    return data;
  }
  async load(afterOperation=false) {
    if(this.busy&&!afterOperation)return;
    const version=++this.loadVersion;this.loading=true;this.loadError=false;this.render();
    try {
      const result=await this.request('/api/storage-files?storage='+encodeURIComponent(this.storage));
      if(version!==this.loadVersion)return;
      this.rows=result.files||[];this.root=result.root||'';this.skipped=result.skipped||0;
    }catch(error){if(version===this.loadVersion){this.loadError=true;this.notify('Не удалось загрузить файлы.',{details:error.message});}}
    finally{if(version===this.loadVersion){this.loading=false;this.render();}}
  }
  filtered() {
    const normal=text=>String(text??'').toLocaleLowerCase('ru').replaceAll('ё','е');
    const query=normal(this.ui.search.value).trim();
    return this.rows.filter(row=>normal([row.name,row.path,row.file,row.folder,row.format].join(' ')).includes(query));
  }
  isAudio(row) {return /\.(flac|alac|wav|aiff|aif|mp3|m4a|aac|ogg|opus|wma)$/i.test(row.file);}
  findRow(path) {
    const key=text=>String(text||'').replaceAll('\\','/').toLowerCase();
    return this.rows.find(row=>key(row.path)===key(path));
  }
  track(row) {
    const data=row._metadata||{},tags=data.tags||[];
    const value=kind=>tags.filter(tag=>tag.kind===kind).map(tag=>tag.value).filter(Boolean).join(' · ');
    return {path:row.path,name:row.name,title:value('title')||row.name.replace(/\.[^.]+$/,''),artist:value('artist')||value('albumartist'),album:value('album'),cover:data.cover_url||''};
  }
  playableTracks() {return this.filtered().filter(row=>this.isAudio(row)).map(row=>this.track(row));}
  async playRow(row) {
    if(this.busy||!this.isAudio(row))return;
    try{await this.play(this.track(row),this.playableTracks(),this.storage);}catch(_){this.notify('Не удалось воспроизвести трек. Попробуйте ещё раз.');}
  }
  syncCard(card) {
    if(!card._row)return;
    const state=this.playbackState(),current=!!state.path&&String(state.path).replaceAll('\\','/').toLowerCase()===card._row.path.replaceAll('\\','/').toLowerCase(),playing=current&&!!state.playing;
    card.classList.toggle('is-current-track',current);card.classList.toggle('is-playing-track',playing);
    if(current)card.setAttribute('aria-current','true');else card.removeAttribute('aria-current');
    const button=card._refs.playButton;button.setAttribute('aria-pressed',String(playing));button.title=playing?'Пауза':'Слушать';
    button.setAttribute('aria-label',button.title+': '+card._refs.title.textContent);
  }
  syncPlaying() {Array.from(this.ui.list.tBodies??this.ui.list.children).forEach(card=>this.syncCard(card));}
  node(tag,text='',className='') {
    const node=document.createElement(tag);node.textContent=text;if(className)node.className=className;return node;
  }
  closeMenu(restoreFocus=false) {
    if(!this.openMenu)return;
    const {details,button}=this.openMenu;this.openMenu=null;details.open=false;
    if(restoreFocus)button.focus({preventScroll:true});
  }
  positionMenu(button,menu) {
    const anchor=button.getBoundingClientRect();
    menu.style.left=Math.max(8,Math.min(anchor.right-menu.offsetWidth,window.innerWidth-menu.offsetWidth-8))+'px';
    menu.style.top=Math.max(8,Math.min(anchor.bottom+4,window.innerHeight-menu.offsetHeight-8))+'px';
  }
  size(value) {
    let size=Number(value)||0;const units=['Б','КБ','МБ','ГБ','ТБ'];let index=0;
    while(size>=1024&&index<units.length-1){size/=1024;index++;}
    return size.toLocaleString('ru',{maximumFractionDigits:index?1:0})+' '+units[index];
  }
  icon(name) {
    const paths={play:'<path d="M5 5a2 2 0 0 1 3.008-1.728l11.997 6.998a2 2 0 0 1 .003 3.458l-12 7A2 2 0 0 1 5 19z"/>',pause:'<path d="M6 4h4v16H6zM14 4h4v16h-4z"/>',ellipsis:'<circle cx="5" cy="12" r="1"/><circle cx="12" cy="12" r="1"/><circle cx="19" cy="12" r="1"/>',chevron:'<path d="m6 9 6 6 6-6"/>',file:'<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8Z"/><path d="M14 2v6h6"/>'};
    const node=this.node('span');node.innerHTML='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true" class="'+(name==='chevron'?'group-chevron':name==='file'?'empty-cover-icon':name==='play'?'music-play-icon playback-icon':name==='pause'?'music-pause-icon playback-icon':'')+'">'+paths[name]+'</svg>';return node;
  }
  hydrate(card) {
    if(card._requested)return;card._requested=true;
    const row=card._row,key=[row.path,row.size,row.mtime_ns].join('|');
    if(!this.metadataCache.has(key)){
      const promise=new Promise(resolve=>this.metadataTasks.push(async()=>{try{resolve(await this.getMetadata(row));}catch(_){resolve(null);}}));
      if(this.metadataCache.size>=128)this.metadataCache.delete(this.metadataCache.keys().next().value);
      this.metadataCache.set(key,promise);this.drainMetadata();
    }
    this.metadataCache.get(key).then(track=>{if(track)this.applyTrack(card,track);});
  }
  drainMetadata() {
    while(this.metadataActive<4&&this.metadataTasks.length){
      const task=this.metadataTasks.shift();this.metadataActive++;
      task().finally(()=>{this.metadataActive--;this.drainMetadata();});
    }
  }
  applyTrack(card,track) {
    card._row._metadata=track;
    const ui=card._refs,tags=Array.isArray(track.tags)?track.tags:[];
    const value=kind=>tags.filter(tag=>tag.kind===kind).map(tag=>tag.value).filter(Boolean).join(' · ');
    ui.title.textContent=value('title')||track.name||card._row.name;ui.title.title=ui.title.textContent;
    ui.artist.textContent=value('artist')||value('albumartist')||'—';ui.artist.title=ui.artist.textContent;
    ui.album.textContent=value('album')||'—';ui.album.title=ui.album.textContent;
    ui.mobileArtist.textContent=ui.artist.textContent;ui.mobileAlbum.textContent=ui.album.textContent;
    const seconds=Math.round(Number(track.duration)||0);ui.duration.textContent=seconds?Math.floor(seconds/60)+':'+String(seconds%60).padStart(2,'0'):'—';
    if(track.cover_url?.startsWith('/api/cover?')){
      const image=this.node('img');image.src=track.cover_url;image.alt='';image.loading='lazy';
      image.addEventListener('error',()=>{ui.cover.replaceChildren(this.icon('file'));});ui.cover.replaceChildren(image);
    }
    if(tags.length)ui.pills.replaceChildren(...tags.filter(tag=>!['title','artist','album'].includes(tag.kind)).map(tag=>this.node('span',tag.label+': '+tag.value,'music-pill music-pill-'+String(tag.kind).replace(/[^a-z_]/g,''))));
    this.syncCard(card);this.onTracksChanged(this);
  }
  card(row,index) {
    const pending=this.pendingPath===row.path;
    const card=this.node('tbody','','storage-item');card.dataset.file=row.file;card._row=row;
    card.setAttribute('aria-busy',String(pending));
    const line=this.node('tr','','music-track-row');line.tabIndex=this.isAudio(row)?0:-1;
    line.addEventListener('click',event=>{if(!event.target.closest('button,summary,details,input,a'))void this.playRow(row);});
    line.addEventListener('keydown',event=>{if(event.target===line&&['Enter',' '].includes(event.key)){event.preventDefault();void this.playRow(row);}});
    const number=this.node('td','','music-track-number');number.append(this.node('span',String(index),'music-track-index'));
    const nameCell=this.node('th');nameCell.setAttribute('scope','row');
    const name=this.node('div','','music-track-name'),coverBox=this.node('button','','music-play'),cover=this.node('span','','music-cover music-cover-empty');cover.append(this.icon('file'));coverBox.append(cover);
    coverBox.type='button';coverBox.disabled=this.busy||!this.isAudio(row);coverBox.setAttribute('aria-label','Слушать: '+row.name);coverBox.setAttribute('aria-pressed','false');
    const playIcons=this.node('span','','music-play-icons');playIcons.innerHTML=this.icon('play').innerHTML+this.icon('pause').innerHTML;coverBox.append(playIcons);
    coverBox.addEventListener('click',event=>{event.preventDefault();event.stopPropagation();void this.playRow(row);});
    const text=this.node('div','','music-track-text'),title=this.node('div',row.name,'music-title'),mobileArtist=this.node('div','','music-track-artist-mobile'),mobileAlbum=this.node('div','','music-track-album-mobile');title.title=row.name;text.append(title,mobileArtist,mobileAlbum);name.append(coverBox,text);nameCell.append(name);
    const artist=this.node('td','—','music-track-artist'),album=this.node('td','—','music-track-album'),duration=this.node('td','—','music-track-duration'),control=this.node('td','','music-track-control'),controls=this.node('div','','music-track-actions');
    const detailsId=this.storage+'-details-'+index,details=this.node('tr','','music-track-details');details.id=detailsId;details.hidden=!this.openFiles.has(row.file);
    const detailsCell=this.node('td');detailsCell.colSpan=6;const panel=this.node('div','','music-track-panel');panel.append(this.node('div',row.path,'music-path'));
    const pills=this.node('div','','music-pills');pills.append(this.node('span','формат: '+(row.format||'—'),'music-pill music-pill-format'),this.node('span','размер: '+this.size(row.size),'music-pill music-pill-size'));panel.append(pills);
    if(pending){text.append(this.node('div',this.pendingAction==='delete'?'Удаляю…':'Перемещаю…','storage-pending'));}
    detailsCell.append(panel);details.append(detailsCell);card._refs={title,artist,album,duration,cover,pills,mobileArtist,mobileAlbum,playButton:coverBox};
    const menu=this.node('details','','storage-actions');
    const trigger=this.node('summary','','music-track-menu-button');
    trigger.setAttribute('aria-label','Действия: '+row.name);trigger.title='Действия с файлом';
    trigger.setAttribute('aria-disabled',String(this.busy));
    trigger.append(this.icon('ellipsis'));
    trigger.addEventListener('click',event=>{if(this.busy)event.preventDefault();});
    const actions=this.node('div','','report-menu');
    menu.addEventListener('toggle',()=>{
      if(menu.open){this.closeMenu();this.openMenu={details:menu,button:trigger};this.positionMenu(trigger,actions);}
      else if(this.openMenu?.details===menu)this.openMenu=null;
    });
    for(const action of this.storage==='quarantine'?['trash','delete']:['delete']) {
      const deleting=action==='delete';
      const text=pending&&action===this.pendingAction?(deleting?'Удаляю…':'Перемещаю…'):(deleting?'Удалить навсегда':'В корзину');
      const button=this.node('button',text,deleting?'menu-danger':'');button.type='button';button.disabled=this.busy;
      button.setAttribute('aria-busy',String(pending&&action===this.pendingAction));
      button.addEventListener('click',()=>{menu.open=false;void this.operate(row,action);});actions.append(button);
    }
    menu.append(trigger,actions);controls.append(menu);
    const toggle=this.node('button','','music-details-toggle');toggle.type='button';toggle.disabled=this.busy;toggle.setAttribute('aria-label','Подробности: '+row.name);toggle.setAttribute('aria-controls',detailsId);toggle.setAttribute('aria-expanded',String(!details.hidden));toggle.append(this.icon('chevron'));
    toggle.addEventListener('click',()=>{details.hidden=!details.hidden;toggle.setAttribute('aria-expanded',String(!details.hidden));if(details.hidden)this.openFiles.delete(row.file);else this.openFiles.add(row.file);});controls.append(toggle);control.append(controls);
    line.append(number,nameCell,artist,album,duration,control);card.append(line,details);
    return card;
  }
  render() {
    this.closeMenu();
    const rows=this.filtered();
    this.ui.metrics.textContent='Всего файлов: '+this.rows.length.toLocaleString('ru')+' · Размер: '+this.size(this.rows.reduce((sum,row)=>sum+(Number(row.size)||0),0))+(this.skipped?' · Пропущено: '+Number(this.skipped).toLocaleString('ru'):'');
    this.ui.refresh.disabled=this.busy||this.loading;this.ui.refresh.textContent=this.loading?'Обновляю…':'Обновить';
    this.ui.refresh.setAttribute('aria-busy',String(this.loading));
    for(const button of [this.ui.deleteall,this.ui.trashall])if(button)button.disabled=this.busy||this.loading||this.loadError||!this.rows.length;
    this.ui.empty.hidden=!!rows.length;
    this.ui.empty.textContent=this.loading&&!this.rows.length?'Загружаю файлы…':this.rows.length?'По текущему поиску ничего не найдено.':this.loadError?'Не удалось загрузить файлы. Нажмите «Обновить».':'Файлов пока нет.';
    this.ui.list.hidden=!rows.length;
    this.pager.setItems(rows.map((row,index)=>this.card(row,index+1)),false);
    this.onTracksChanged(this);
  }
  async operateAll(action) {
    if(this.busy||!['delete','trash'].includes(action)||(action==='trash'&&this.storage!=='quarantine'))return;
    this.busy=true;this.cancelled=false;++this.loadVersion;this.loading=false;this.render();
    this.ui.cancel.disabled=false;this.ui.cancel.textContent='Остановить';
    this.ui.progress.hidden=false;this.ui.progresspanel.hidden=false;
    const deleting=action==='delete',plans=[],reserved=[],warnings=[];let total=0,completed=0,attempted=false,uncertain='';
    const show=(stage,processed,current='')=>this.progress.show({stage,processed,total:total||null,current});
    try {
      show('storage_plan',0);
      const listing=await this.request('/api/storage-files?storage='+encodeURIComponent(this.storage));
      if(listing.skipped)throw new Error('Часть файлов не удалось прочитать. Массовое действие отменено.');
      const rows=listing.files||[];total=rows.length;
      if(!total){this.rows=[];this.root=listing.root||'';this.notify('Файлов пока нет.');return;}
      for(const row of rows){
        if(this.cancelled){this.notify('Подготовка остановлена.');return;}
        show('storage_plan',plans.length,row.name);
        const body={storage:this.storage,file:row.file,action,mode:'dry-run',...(deleting?{}:{reserved_destinations:[...reserved]})};
        const plan=await this.request('/api/storage-operation',body);
        if(!plan.plan_token)throw new Error('Не удалось подготовить план. Обновите список и повторите действие.');
        plans.push({row,plan,body});
        if(!deleting&&plan.destination_file)reserved.push(plan.destination_file);
        show('storage_plan',plans.length,row.name);
      }
      if(this.cancelled){this.notify('Подготовка остановлена.');return;}
      this.ui.progress.hidden=true;
      const real=this.mode()==='real';
      const text='Папка: '+listing.root+'\nФайлов: '+total.toLocaleString('ru')+' · Размер: '+this.size(rows.reduce((sum,row)=>sum+(Number(row.size)||0),0))+
        '\n\nДействие охватывает всю папку, независимо от поиска.'+
        (deleting?'\nУдаление необратимо. Восстановить файлы нельзя.':'\nВсе перечисленные файлы будут перемещены в Trash рядом с библиотекой.')+
        (real?'':'\n\nСейчас включён режим проверки. Для применения включите «Применить изменения» в настройках.');
      const accepted=await ReportDialog.confirm(text,{title:real?(deleting?'Удалить все файлы навсегда?':'Переместить всё в корзину?'):'План обработки файлов',confirmText:real?(deleting?'Удалить всё':'Переместить всё'):'Понятно',danger:real&&deleting});
      if(!real||!accepted)return;
      this.ui.progress.hidden=false;
      const stage=deleting?'storage_delete':'storage_trash';
      for(const {row,plan,body} of plans){
        if(this.cancelled||this.mode()!=='real')break;
        this.pendingPath=row.path;this.pendingAction=action;this.render();show(stage,completed,row.name);
        await this.release(row.path);
        if(this.cancelled||this.mode()!=='real')break;
        attempted=true;
        uncertain=row.name;
        const result=await this.request('/api/storage-operation',{...body,mode:'real',confirm:deleting?'DELETE_STORAGE_FILE':'MOVE_STORAGE_TO_TRASH',plan_token:plan.plan_token});
        if(result.cleanup_warning)warnings.push(result.cleanup_warning);
        uncertain='';completed++;show(stage,completed,row.name);
      }
      await this.load(true);await this.onChanged({storage:this.storage,action,completed,total});
      this.notify((completed===total?'Готово. ':this.mode()!=='real'?'Режим изменён. Обработка остановлена. ':'Обработка остановлена. ')+(deleting?'Удалено: ':'Перемещено в корзину: ')+completed+' из '+total+'.'+(warnings.length?' Не все пустые папки убраны.':''),warnings.length?{details:warnings.join('\n')}:undefined);
    }catch(error){
      if(attempted)await this.load(true);
      const details=error.message+(uncertain?'\nРезультат последнего действия не подтверждён: '+uncertain+'. Проверьте список файлов.':'')+
        (total?'\nПодтверждено выполненных действий: '+completed+' из '+total+'.':'');
      this.notify(attempted?(deleting?'Не удалось завершить удаление.':'Не удалось завершить перенос.')+' Подтверждено: '+completed+' из '+total+'.':'Не удалось подготовить файлы.',{details});
    }finally{
      this.busy=false;this.pendingPath='';this.pendingAction='';this.ui.progress.hidden=true;this.render();
    }
  }
  async operate(row,action) {
    if(this.busy)return;
    if(!['delete','trash'].includes(action)||(action==='trash'&&this.storage!=='quarantine'))return;
    this.busy=true;this.pendingPath='';this.pendingAction='';++this.loadVersion;this.loading=false;this.render();
    let mutationAttempted=false;
    try {
      const body={storage:this.storage,file:row.file,action,mode:'dry-run'};
      const plan=await this.request('/api/storage-operation',body);
      const real=this.mode()==='real',deleting=action==='delete';
      const description='Файл: '+row.name+'\nПолный путь: '+plan.source+(deleting?'\n\nУдаление необратимо. Восстановить файл нельзя.':'\nНазначение: '+plan.destination+'\nФайл будет перемещён в папку Trash рядом с библиотекой.');
      const accepted=await ReportDialog.confirm(description+(real?'':'\n\nСейчас включён режим проверки. Для применения включите «Применить изменения» в настройках.'),{
        title:real?(deleting?'Удалить файл навсегда?':'Отправить в корзину?'):(deleting?'План удаления':'План перемещения'),
        confirmText:real?(deleting?'Удалить навсегда':'В корзину'):'Понятно',danger:real&&deleting,
      });
      if(!real||!accepted)return;
      if(this.mode()!=='real'){this.notify('Режим изменён. Файл остался на месте.');return;}
      if(!plan.plan_token)throw new Error('План операции устарел. Обновите список и повторите действие.');
      this.pendingPath=row.path;this.pendingAction=action;this.render();
      await this.release(row.path);
      if(this.mode()!=='real'){this.notify('Режим изменён. Файл остался на месте.');return;}
      mutationAttempted=true;
      const result=await this.request('/api/storage-operation',{...body,mode:'real',confirm:deleting?'DELETE_STORAGE_FILE':'MOVE_STORAGE_TO_TRASH',plan_token:plan.plan_token});
      this.notify((deleting?'Файл удалён навсегда.':'Файл перенесён в корзину.')+(result.cleanup_warning?' Пустую папку убрать не удалось.':''),result.cleanup_warning?{details:result.cleanup_warning}:undefined);
      await this.load(true);await this.onChanged(result);
    }catch(error){if(mutationAttempted)await this.load(true);this.notify(action==='delete'?'Не удалось удалить файл.':'Не удалось переместить файл.',{details:error.message});}
    finally{this.busy=false;this.pendingPath='';this.pendingAction='';this.render();}
  }
}
'''
