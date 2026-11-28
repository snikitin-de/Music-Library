"""Shared, centered application dialogs with asynchronous user decisions."""

from html import escape


def dialog_header_html(heading_id: str, title: str, cancel_id: str) -> str:
    return f'''<div class="app-dialog-head">
        <h2 id="{escape(heading_id)}">{escape(title)}</h2>
        <button class="window-close" type="button" data-dialog-cancel="{escape(cancel_id)}" aria-label="Закрыть окно" title="Закрыть">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="m18 6-12 12M6 6l12 12"/></svg>
        </button>
      </div>'''


def action_dialog_html(close_icon: str) -> str:
    return f'''<dialog class="app-dialog playlist-dialog" id="reportActionDialog" aria-labelledby="reportActionTitle" aria-describedby="reportActionMessage">
      <form method="dialog">
        <div class="app-dialog-head">
          <h2 id="reportActionTitle">Подтвердите действие</h2>
          <button class="window-close" id="reportActionClose" type="button" aria-label="Закрыть подтверждение" title="Закрыть">{close_icon}</button>
        </div>
        <p class="app-dialog-message" id="reportActionMessage"></p>
        <label class="app-dialog-input" id="reportActionInputRow" hidden>
          <span id="reportActionInputLabel">Значение</span>
          <input id="reportActionInput" autocomplete="off">
        </label>
        <div class="playlist-dialog-actions">
          <button class="small" id="reportActionCancel" type="button" autofocus>Отмена</button>
          <button class="small" id="reportActionConfirm" type="submit" value="confirm">Продолжить</button>
        </div>
      </form>
    </dialog>'''


REPORT_DIALOGS_JS = r'''
globalThis.ReportDialog = (() => {
  let queue=Promise.resolve();
  document.addEventListener('click',event=>{
    const close=event.target.closest('[data-dialog-cancel]');
    if(close)document.getElementById(close.dataset.dialogCancel)?.click();
  });
  function show(message, options, prompt) {
    return new Promise(resolve=>{
      const ids=['reportActionDialog','reportActionTitle','reportActionMessage','reportActionInputRow','reportActionInputLabel','reportActionInput','reportActionConfirm','reportActionCancel','reportActionClose'];
      const ui=Object.fromEntries(ids.map(id=>[id,document.getElementById(id)]));
      const dialog=ui.reportActionDialog;
      const previous=document.activeElement;
      dialog.returnValue='cancel';
      dialog.dataset.variant=options.danger?'danger':'default';
      ui.reportActionTitle.textContent=options.title||'Подтвердите действие';
      ui.reportActionMessage.textContent=message;
      ui.reportActionConfirm.textContent=options.confirmText||'Продолжить';
      ui.reportActionInputRow.hidden=!prompt;
      ui.reportActionInput.disabled=!prompt;
      ui.reportActionInput.required=prompt;
      ui.reportActionInput.value=options.defaultValue||'';
      ui.reportActionInputLabel.textContent=options.inputLabel||'Значение';
      const cancel=()=>dialog.close('cancel');
      const finish=()=>{
        ui.reportActionCancel.removeEventListener('click',cancel);
        ui.reportActionClose.removeEventListener('click',cancel);
        const accepted=dialog.returnValue==='confirm';
        if(previous?.isConnected)previous.focus({preventScroll:true});
        resolve(prompt?(accepted?ui.reportActionInput.value:null):accepted);
      };
      ui.reportActionCancel.addEventListener('click',cancel);
      ui.reportActionClose.addEventListener('click',cancel);
      dialog.addEventListener('close',finish,{once:true});
      dialog.showModal();
      if(prompt){ui.reportActionInput.focus();ui.reportActionInput.select();}
      else ui.reportActionCancel.focus();
    });
  }
  function enqueue(message,options,prompt) {
    const result=queue.then(()=>show(message,options,prompt));
    queue=result.catch(()=>{});
    return result;
  }
  return {
    confirm:(message,options={})=>enqueue(message,options,false),
    prompt:(message,options={})=>enqueue(message,options,true),
  };
})();
'''
