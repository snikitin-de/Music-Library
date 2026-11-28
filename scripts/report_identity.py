"""Standalone identity-review page and its scoped client controller."""
import json

from audio_identity import public_result
from report_controls import page_actions_html, scan_progress_panel


def identity_page(tracks, heading=None, search=None, review_html=''):
    data = json.dumps([public_result(t) for t in tracks],ensure_ascii=False).replace('&','\\u0026').replace('<','\\u003c').replace('>','\\u003e')
    controls = '''
        <label><span>Способ проверки</span><select id="identityMethod" aria-label="Способ проверки"><option value="local">Локальная проверка</option><option value="acoustid">Распознавание AcoustID</option><option value="combined">AcoustID и проверка Shazam</option></select></label>
        <div class="identity-hidden-control"><span>Показывать убранные</span><button id="identityShowHidden" class="settings-switch" type="button" aria-pressed="false" aria-label="Показывать убранные"><span aria-hidden="true"></span></button></div>
      '''
    heading = heading or '<h1>Несоответствия</h1><p class="music-summary" id="identityMetrics" aria-live="polite"></p>'
    search = search or '<div class="search-control page-search track-search"><input id="identitySearch" type="search" placeholder="Исполнитель, альбом или трек" aria-label="Поиск по несоответствиям"></div>'
    return '''<section class="report-view identity-page" data-page="mismatches" id="mismatches" hidden aria-label="Несоответствия">
      <div class="header">''' + heading + '''</div>''' + search + page_actions_html('identityActions','Действия с несоответствиями','<button id="identityStart" type="button">Найти несоответствия</button><button id="identityRestore" type="button" hidden>Вернуть скрытые записи</button>') + '''
      <div class="toolbar duplicate-toolbar identity-toolbar identity-audit-controls">
      ''' + controls + '''</div>
      <div class="quarantine-panel visible" id="identityProgress" hidden>
        ''' + scan_progress_panel('identityProgressPanel') + '''
        <button class="small" id="identityCancel" type="button" title="Остановить после текущего файла">Остановить</button>
      </div>
      <div id="identityMessage" class="operation-status" role="status"></div>
      <div id="identityList"></div><template id="identityReviewSource">''' + review_html + '''</template><div id="identityEmpty" class="empty identity-empty" hidden>По текущему фильтру ничего не найдено.</div>
      <div class="list-pagination" id="identityPagination" data-auto-load="true" hidden><button class="small" type="button">Показать ещё</button></div>
      <script id="identityData" type="application/json">''' + data + '''</script>
    </section>'''


IDENTITY_JS = r'''
class ReportIdentity {
  constructor({rows, play, mode, groups=()=>[], bindGroup=()=>{}, onGroupsChanged=()=>{}, libraryKey=location.pathname, preferences=null, syncPlayback=()=>{}, notify=()=>{}, notifyAfterReload=notify, release=async()=>{}, afterMove=()=>location.reload()}) {
    this.rows = rows; this.play = play; this.mode = mode; this.busy = false;
    this.groups=groups;this.onGroupsChanged=onGroupsChanged;
    this.openPaths = new Set(); this.syncPlayback=syncPlayback;this.notify=notify;
    this.release=release;this.afterMove=afterMove;this.preferences=preferences;this.notifyAfterReload=notifyAfterReload;
    this.showHidden=!!preferences?.get('show_hidden');
    const ids = ['identityMetrics','identitySearch','identityMethod','identityShowHidden','identityStart','identityRestore','identityProgress','identityProgressPanel','identityCancel','identityList','identityEmpty','identityMessage','identityPagination'];
    this.ui = Object.fromEntries(ids.map(id => [id,document.getElementById(id)]));
    this.bindMethod(libraryKey);
    this.progress = ReportScanProgress.create(this.ui.identityProgressPanel);
    this.pager = new ReportPagedList(this.ui.identityList,this.ui.identityPagination,document.getElementById('mismatches'),card=>{if(card.dataset.reviewOnly==='yes')bindGroup(card);this.syncPlayback();});
    this.pager.activate();
    this.ui.identityShowHidden.addEventListener('click',()=>{
      this.showHidden=!this.showHidden;this.pager.limit=10;this.render();
      this.preferences?.set('show_hidden',this.showHidden);
    });
    preferences?.subscribe(values=>{this.showHidden=values.show_hidden;this.render();});
    this.ui.identitySearch.addEventListener('input',()=>{this.pager.limit=10;this.render();});
    this.ui.identityStart.addEventListener('click', () => {document.getElementById('identityActions').open=false;this.audit();});
    this.ui.identityRestore.addEventListener('click',()=>{document.getElementById('identityActions').open=false;this.restoreHidden();});
    this.ui.identityCancel.addEventListener('click', async () => {
      try { await this.request('/api/identity-audit/cancel',{progress_id:this.scanId}); this.ui.identityCancel.disabled=true;this.message('Остановка после текущего файла…'); }
      catch(error) {this.message(error.message);}
    });
    this.render();
    if(['http:','https:'].includes(location.protocol))this.scheduleRefresh();
  }
  bindMethod(libraryKey) {
    const key='music-report-identity-method:'+libraryKey;
    const select=this.ui.identityMethod;
    const valid=value=>['local','acoustid','combined'].includes(value);
    if(this.preferences) {
      this.preferences.subscribe(values=>{if(select.value!==values.identity_method){select.value=values.identity_method;select.dispatchEvent(new Event('change'));}});
      select.addEventListener('change',()=>{if(valid(select.value) && this.preferences.get('identity_method')!==select.value)this.preferences.set('identity_method',select.value);});
      return;
    }
    try {const saved=localStorage.getItem(key);if(valid(saved))select.value=saved;}catch{}
    select.dispatchEvent(new Event('change'));
    select.addEventListener('change',()=>{try{localStorage.setItem(key,valid(select.value)?select.value:'local');}catch{}});
  }
  filtered() {
    const q=this.ui.identitySearch.value.trim().toLocaleLowerCase('ru').replaceAll('ё','е');
    return this.rows.filter(row => {
      if(row.identity_duplicate)return false;
      if(row.identity_dismissed ? !this.showHidden : row.status!=='mismatch' && !row.identity_retained)return false;
      return [row.path,row.artist,row.title,row.album,row.recognized_artist,row.recognized_title].join(' ').toLocaleLowerCase('ru').replaceAll('ё','е').includes(q);
    });
  }
  filteredGroups() {
    const q=this.ui.identitySearch.value.trim().toLocaleLowerCase('ru').replaceAll('ё','е');
    return (this.groups?.()||[]).filter(card=>(card.dataset.search||'').toLocaleLowerCase('ru').replaceAll('ё','е').includes(q));
  }
  node(tag, text, className='') {
    const node=document.createElement(tag); node.textContent=text; if(className)node.className=className; return node;
  }
  button(text, action) {
    const button=this.node('button',text,'small'); button.type='button'; button.disabled=this.busy||!!this.applyBusy||!!this.renameBusy||!!this.trashBusy;
    button.addEventListener('click',event=>{event.preventDefault();event.stopPropagation();action();}); return button;
  }
  icon(name, className='') {
    const paths={play:'M5 5a2 2 0 0 1 3.008-1.728l11.997 6.998a2 2 0 0 1 .003 3.458l-12 7A2 2 0 0 1 5 19z',pause:'M6 4h4v16H6zM14 4h4v16h-4z',cover:'M3 3l18 18M10 3h9a2 2 0 0 1 2 2v9M21 21H5a2 2 0 0 1-2-2V5m0 12 5-5 4 4',chevron:'m6 9 6 6 6-6',check:'M20 7v5h-5M4 17v-5h5M6 7a7 7 0 0 1 11-2l3 3M4 16l3 3a7 7 0 0 0 11-2'};
    const svg=document.createElementNS('http://www.w3.org/2000/svg','svg');
    for(const [key,value] of Object.entries({viewBox:'0 0 24 24',fill:'none',stroke:'currentColor','stroke-width':'2','stroke-linecap':'round','stroke-linejoin':'round','aria-hidden':'true',class:className}))svg.setAttribute(key,value);
    const path=document.createElementNS('http://www.w3.org/2000/svg','path');path.setAttribute('d',paths[name]);svg.append(path);return svg;
  }
  card(row, statusLabel) {
    const card=this.node('details','','group-card identity-card');card.dataset.filePath=row.path;card.open=this.openPaths.has(row.path);
    card.addEventListener('toggle',()=>{if(card.open)this.openPaths.add(row.path);else this.openPaths.delete(row.path);});
    const head=this.node('summary','','group-header');
    const artwork=this.node('div','','group-cover');
    const cover=this.node('div','','music-cover music-cover-empty');
    const placeholder=this.icon('cover','empty-cover-icon');cover.append(placeholder);
    if(row.cover_url) {
      const img=this.node('img');img.src=row.cover_url;img.alt='Обложка трека '+row.title;img.loading='lazy';placeholder.setAttribute('hidden','');
      img.addEventListener('error',()=>{img.hidden=true;placeholder.removeAttribute('hidden');});cover.append(img);
    }
    artwork.append(cover);
    const heading=this.node('div','','group-heading-text identity-heading');
    heading.append(this.node('h2',row.title,'group-title music-title'),this.node('div',[row.artist,row.album].filter(Boolean).join(' · '),'group-meta'));
    const actions=this.node('div','','music-actions identity-main-actions');
    const listen=this.button('',()=>this.play(row.path));listen.className+=' duplicate-listen identity-listen';listen.setAttribute('aria-label','Слушать: '+row.title);listen.setAttribute('aria-pressed','false');
    listen.append(this.icon('play','duplicate-listen-play playback-icon'),this.icon('pause','duplicate-listen-pause playback-icon'),this.node('span','Слушать','duplicate-listen-label'));
    const rename=this.button('Переименовать файл',()=>this.rename(row));rename.className+=' identity-rename';
    actions.append(listen,rename);
    if(row.recognized_artist && row.recognized_title) {
      const recognized=this.button('Переименовать по распознанному',()=>this.applyRecognized(row));recognized.className+=' identity-apply';
      recognized.disabled=recognized.disabled||!row.checked||row.status!=='mismatch';actions.append(recognized);
    }
    head.append(artwork,heading,this.node('span',statusLabel,'group-status identity-badge identity-'+row.status),this.icon('chevron','group-chevron'));
    card.append(head);
    const body=this.node('div','','group-body');
    body.append(this.node('p',row.path,'music-path identity-path'));
    const compare=this.node('div','','duplicate-file-grid identity-compare');
    for(const [label,artist,title,album,recognized] of [
      ['Сейчас указано',row.tagged_artist,row.tagged_title,row.album,false],
      ['Распознано',row.recognized_artist,row.recognized_title,'',true],
    ]) {
      const col=this.node('div','','duplicate-file-column');col.append(this.node('h3',label,'identity-comparison-title'));
      if(recognized && !artist && !title)col.append(this.node('p',row.checked?'Запись не распознана.':'По звуку ещё не проверено.','identity-note'));
      else {
        const table=this.node('table','','quality-table');table.setAttribute('aria-label',label);
        const values=[['Исполнитель',artist],['Название',title]];if(album)values.push(['Альбом',album]);
        const tbody=this.node('tbody');
        for(const [key,value] of values){const tr=this.node('tr'),th=this.node('th',key);th.scope='row';tr.append(th,this.node('td',value||'—'));tbody.append(tr);}
        table.append(tbody);col.append(table);
      }
      compare.append(col);
    }
    body.append(compare);
    const notes=this.node('div','','identity-findings');
    const source=row.source || (row.method==='local'?'Локальная проверка':'');
    const tags=this.node('div','','music-pills');
    if(source)tags.append(this.node('span','Источник: '+source,'music-pill'));
    if(Number.isFinite(row.score))tags.append(this.node('span','Сходство AcoustID: '+row.score.toFixed(3)+' (не вероятность)','music-pill'));
    if(tags.children.length)notes.append(tags);
    for(const reason of row.reasons||[])notes.append(this.node('p',reason,'identity-note'));
    if(row.error && !(row.reasons||[]).some(reason=>reason.includes(row.error)))notes.append(this.node('p',row.error,'identity-error'));
    body.append(notes);
    if(row.segments?.length) {
      const detail=this.node('details');detail.append(this.node('summary','Результаты по фрагментам'));
      for(const part of row.segments)detail.append(this.node('p',Math.round(part.offset||0)+' с: '+(part.artist && part.title ? part.artist+' — '+part.title : part.error||'Не распознано'),'identity-note'));
      body.append(detail);
    }
    if(row.acoustid?.candidates?.length) {
      const detail=this.node('details');detail.append(this.node('summary','Возможные записи AcoustID'));
      for(const candidate of row.acoustid.candidates.slice(0,10))detail.append(this.node('p',candidate.artist+' — '+candidate.title,'identity-note'));
      body.append(detail);
    }
    const dismissing=this.reviewBusy && this.reviewPath===row.path;
    const dismiss=this.button(dismissing?(row.identity_dismissed?'Возвращаю…':'Убираю…'):(row.identity_dismissed?'Вернуть в несоответствия':'Убрать из несоответствий'),()=>this.review(row,row.identity_dismissed?'restore':'hide'));
    dismiss.className+=' identity-dismiss';dismiss.setAttribute('aria-busy',String(!!dismissing));
    dismiss.disabled=!!this.reviewBusy||!!this.applyBusy||!!this.renameBusy||!!this.trashBusy;actions.append(dismiss);
    const trashing=this.trashBusy && this.trashPath===row.path;
    const trash=this.button(trashing?'Перемещаю…':'В корзину',()=>this.trash(row));trash.className+=' identity-trash';
    trash.disabled=trash.disabled||!!this.reviewBusy;trash.setAttribute('aria-busy',String(!!trashing));actions.append(trash);
    body.append(actions);
    card.append(body);return card;
  }
  render() {
    const checked=this.rows.filter(r=>r.checked).length;
    const findings=this.rows.filter(r=>!r.identity_dismissed && !r.identity_duplicate && (r.status==='mismatch'||r.identity_retained));
    const metrics=[['Всего файлов',this.rows.length],['Проверено по звуку',checked],['Вероятных несоответствий',findings.filter(row=>row.status==='mismatch').length],['Не проверено по звуку',this.rows.length-checked]];
    const renamed=findings.filter(row=>row.status!=='mismatch' && row.identity_retained).length;
    if(renamed)metrics.push(['Переименовано',renamed]);
    const allGroups=this.groups?.()||[];
    if(allGroups.length)metrics.push(['Спорных совпадений',allGroups.length]);
    this.ui.identityMetrics.replaceChildren(...metrics.flatMap(([label,count],index)=>{
      const n=this.node('span');n.append(document.createTextNode(label+': '),this.node('strong',count.toLocaleString('ru')));
      return index?[document.createTextNode(' · '),n]:[n];
    }));
    const rows=this.filtered();
    const groups=this.filteredGroups();
    allGroups.forEach(card=>{card.hidden=!groups.includes(card);});
    this.onGroupsChanged?.();
    this.pager.setItems([...groups,...rows.map(row=>this.card(row,row.identity_dismissed?'Убрано':row.status!=='mismatch' && row.identity_retained?'Переименовано':'Вероятное несоответствие'))],false);
    this.ui.identityEmpty.hidden=rows.length+groups.length>0;
    this.ui.identityEmpty.textContent=findings.length || allGroups.length || this.showHidden?'По текущему поиску ничего не найдено.':this.rows.every(row=>row.status==='unchecked')?'Результатов пока нет.':'Вероятные несоответствия не найдены.';
    this.ui.identitySearch.disabled=!findings.length && !allGroups.length && !(this.showHidden && this.rows.some(row=>row.identity_dismissed));
    this.ui.identityShowHidden.setAttribute('aria-pressed',String(!!this.showHidden));
    this.ui.identityStart.disabled=this.busy||!!this.trashBusy||!this.rows.length;
    this.ui.identityRestore.hidden=!this.rows.some(row=>row.identity_dismissed);
    this.ui.identityRestore.disabled=!!this.reviewBusy||!!this.trashBusy;
    this.syncPlayback();
  }
  message(text) {this.ui.identityMessage.textContent='';if(text)this.notify(text);}
  async restoreHidden() {
    if(this.reviewBusy)return;
    const files=this.rows.filter(row=>row.identity_dismissed).map(row=>row.path);
    if(!files.length)return;
    if(!await ReportDialog.confirm('Отменить ручное скрытие записей: '+files.length.toLocaleString('ru')+'?\nВ список вернутся только вероятные несоответствия. Файлы не изменятся.',{title:'Вернуть скрытые записи?',confirmText:'Вернуть записи'}))return;
    this.reviewBusy=true;this.render();
    try {
      const result=await this.request('/api/identity-review',{action:'restore_all',files,confirm:'RESTORE_IDENTITY_EXCLUSIONS'});
      this.rows=result.rows;this.message('Ручное скрытие отменено.');
    }catch(error){this.message(error.message);}
    finally{this.reviewBusy=false;this.render();}
  }
  async review(row,action) {
    if(this.reviewBusy||this.trashBusy)return;
    this.reviewBusy=true;this.reviewPath=row.path;this.message('');this.render();
    try {
      let body={action,files:[row.path]};
      if(action==='artist') {
        const preview=await this.request('/api/identity-review',{action,anchor:row.path,preview:true});
        if(!preview.count){this.message('Нет записей этого исполнителя с совпадающим названием.');return;}
        const question='Исполнитель: '+preview.artist+'\nЗаписей к скрытию: '+preview.count.toLocaleString('ru')+'.\nИсполнитель и название совпадают без учёта пометок версии.\nФайлы останутся на месте.';
        if(!await ReportDialog.confirm(question,{title:'Убрать по исполнителю?',confirmText:'Убрать из несоответствий'}))return;
        body={action,anchor:row.path,files:preview.files,confirm:'HIDE_IDENTITY_ARTIST'};
      }
      const result=await this.request('/api/identity-review',body);
      this.rows=result.rows;
      this.notify(action==='restore'?'Трек возвращён в несоответствия.':'Трек убран из несоответствий.');
    }catch(error){this.message(error.message);}
    finally{this.reviewBusy=false;this.reviewPath='';this.render();}
  }
  scheduleRefresh() {
    clearTimeout(this.refreshTimer);
    this.refreshTimer=setTimeout(async()=>{
      try {const result=await this.request('/api/identity-audit');this.rows=result.rows;this.render();}
      catch(error){this.message('Не удалось обновить список после операции: '+error.message);}
    },100);
  }
  async request(url, body) {
    if(!['http:','https:'].includes(location.protocol))throw new Error('Для проверки откройте отчёт через локальный сервер.');
    const response=await fetch(url,body ? {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)} : {});
    const data=await response.json();if(!response.ok||!data.ok)throw new Error(data.error||'Не удалось выполнить запрос.');return data;
  }
  async audit(single=null) {
    if(this.busy)return;
    const rows=single?[single]:this.rows;
    if(!rows.length)return;
    const method=this.ui.identityMethod.value;
    const target=single?'выбранный файл':'всю библиотеку ('+rows.length.toLocaleString('ru')+' файлов)';
    const question=method==='local' ? 'Проверить локальные признаки: '+target+'?\nТеги и исходные файлы не изменятся.' : 'Проверить по звуку: '+target+'?\nОтпечатки отправятся в AcoustID'+(method==='combined'?', а спорные записи будут проверены по трём фрагментам через неофициальный клиент Shazam':'')+'.\nИсходные файлы не изменятся.';
    if(!await ReportDialog.confirm(question,{title:single?'Проверить файл?':'Найти несоответствия?',confirmText:'Начать проверку'}))return;
    this.busy=true;this.render();this.message('');this.scanId=ReportScanProgress.newId();this.ui.identityProgress.hidden=false;
    this.ui.identityProgressPanel.hidden=false;
    this.ui.identityCancel.disabled=false;
    this.progress.show({stage:'identity',processed:0,total:rows.length,current:''});
    this.polling=true;
    const currentScan=this.scanId;
    const poll=async()=>{
      while(this.polling && this.scanId===currentScan) {
        try {const data=await this.request('/api/identity-audit/progress?id='+encodeURIComponent(this.scanId));
          this.progress.show({...data,stage:'identity'});
        }catch{}
        if(this.polling)await new Promise(resolve=>setTimeout(resolve,1000));
      }
    };
    void poll();
    try {
      const result=await this.request('/api/identity-audit',{...(single?{files:[single.path]}:{}),scope:single?'single':'library',method,confirm:method==='local'?'':'ALLOW_IDENTITY_LOOKUP',force:!!single,progress_id:this.scanId});
      this.rows=result.rows;this.message((result.cancelled?'Проверка остановлена. ':'Проверка завершена. ')+'Проверено файлов: '+result.processed.toLocaleString('ru')+'.');
    }catch(error){this.message(error.message);}
    finally{this.polling=false;this.busy=false;this.ui.identityProgress.hidden=true;this.render();}
  }
  async rename(row) {
    if(this.busy||this.renameBusy||this.trashBusy)return;
    const current=row.name||row.path.split(/[\\/]/).pop();
    const name=await ReportDialog.prompt('Изменится только имя файла в текущей папке.\nСохраните расширение; теги останутся прежними.',{title:'Переименовать файл',inputLabel:'Имя файла',defaultValue:current,confirmText:'Продолжить'});
    if(name===null||name===current)return;
    this.renameBusy=true;this.render();
    try {
      const body={scope:'single',files:[row.path],name,mode:'dry-run'};
      const plan=await this.request('/api/identity-rename',body);
      if(this.mode()!=='real'){await ReportDialog.confirm('Было: '+current+'\nБудет: '+name+'\n\nДля применения включите «Применить изменения» в настройках.',{title:'План переименования',confirmText:'Понятно'});return;}
      if(!await ReportDialog.confirm('Было: '+current+'\nБудет: '+name+'\nПапка и теги не изменятся.',{title:'Переименовать файл?',confirmText:'Переименовать'}))return;
      const result=await this.request('/api/identity-rename',{...body,mode:'real',confirm:'RENAME_IDENTITY_FILE'});
      this.notifyAfterReload(result.message||'Файл переименован.');location.reload();
    }catch(error){this.message(error.message);}
    finally{this.renameBusy=false;this.render();}
  }
  async applyRecognized(row) {
    if(this.busy||this.applyBusy||this.renameBusy||this.trashBusy)return;
    this.applyBusy=true;this.message('');this.render();
    try {
      const body={scope:'single',files:[row.path],mode:'dry-run'};
      const plan=await this.request('/api/identity-apply',body);
      const real=this.mode()==='real';
      const message='Исполнитель: '+plan.old_tags.artist+' → '+plan.new_tags.artist+'\nНазвание: '+plan.old_tags.title+' → '+plan.new_tags.title+'\nИмя файла: '+plan.destination.split(/[\\/]/).pop()+'\n\nАльбом и обложка сохранятся. Перед изменением будет создана резервная копия.'+(real?'':'\n\nСейчас включён режим проверки. Для применения включите «Применить изменения» в настройках.');
      const accepted=await ReportDialog.confirm(message,{title:'Переименовать по распознанному?',confirmText:real?'Применить':'Понятно'});
      if(!real||!accepted)return;
      await this.request('/api/identity-apply',{...body,mode:'real',confirm:'APPLY_RECOGNIZED_IDENTITY',plan_token:plan.plan_token});
      this.notifyAfterReload('Теги и имя файла обновлены. Трек остаётся в несоответствиях.');
      location.reload();
    }catch(error){this.message(error.message);}
    finally{this.applyBusy=false;this.render();}
  }
  async trash(row) {
    if(this.busy||this.trashBusy||this.reviewBusy||this.applyBusy||this.renameBusy)return;
    if(this.mode()!=='real'){this.notify('Включите «Применить изменения», чтобы переместить файл в Trash.');return;}
    this.trashBusy=true;this.trashPath='';this.message('');this.render();
    try {
      if(!await ReportDialog.confirm('Переместить трек в папку Trash рядом с библиотекой?\n'+(row.title||row.name||row.path),{title:'Отправить в корзину?',confirmText:'В корзину',danger:true}))return;
      this.trashPath=row.path;this.render();
      await this.release(row.path);
      const result=await this.request('/api/trash-file',{file:row.path,mode:'real',confirm:'MOVE_TO_TRASH'});
      this.notifyAfterReload('Трек перенесён в Trash.');this.afterMove(result,[row.path]);
    }catch(error){this.message(error.message);}
    finally{this.trashBusy=false;this.trashPath='';this.render();}
  }
}
'''
