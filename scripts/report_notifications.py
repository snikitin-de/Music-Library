"""Shared passive notifications for the standalone report.

Append the CSS after the report stylesheet and embed the JS before callers.
``ReportNotifications.show(text, {undo: true})`` keeps the existing playlist
Undo listener; a function passed as ``undo`` owns that notification's action.
Progress indicators and confirmation dialogs remain with their controllers.
"""

REPORT_NOTIFICATIONS_CSS = r'''
#playlistStatus.app-notification {
  position: fixed;
  left: 50%;
  bottom: calc(var(--player-height, 0px) + 16px + env(safe-area-inset-bottom, 0px));
  z-index: 101;
  display: flex;
  align-items: center;
  gap: 12px;
  box-sizing: border-box;
  width: max-content;
  max-width: min(460px, calc(100vw - 32px));
  max-height: min(40vh, 320px);
  overflow: auto;
  margin: 0;
  padding: 8px 16px;
  border: 0;
  border-radius: var(--radius-tile, 12px);
  transform: translateX(-50%);
  color: var(--text, #f5f5f5);
  background: var(--soft, #242424);
  box-shadow: 0 8px 24px #0008;
  font: 650 13px/1.55 "Library Nunito", "Segoe UI", Arial, sans-serif;
  text-align: left;
  overflow-wrap: anywhere;
}
#playlistStatus.app-notification[hidden] { display: none; }
#playlistStatusMessage { flex: 1; min-width: 0; white-space: pre-wrap; }
#playlistStatus.app-notification button.small {
  flex: 0 0 auto;
  min-height: 32px;
  padding: 5px 10px;
  font: inherit;
}
#playlistStatus .notification-close {
  order: 2;
  display: grid;
  place-items: center;
  flex: 0 0 28px;
  width: 28px;
  height: 28px;
  padding: 0;
  border: 0;
  border-radius: 50%;
  color: var(--muted, #a7a7a7);
  background: transparent;
  font: 400 22px/1 Arial, sans-serif;
}
#playlistStatus .notification-close:hover { color: var(--text, #f5f5f5); background: #ffffff12; }
'''


REPORT_NOTIFICATIONS_JS = r'''
globalThis.ReportNotifications = (() => {
  const reloadKey = 'music-library-notification-v1';
  let timer = null;
  let generation = 0;
  let duration = 0;
  let action = null;
  let detailText = '';
  let hovered = false;
  let focused = false;
  let ui = null;

  function clearTimer() {
    if (timer !== null) clearTimeout(timer);
    timer = null;
    generation += 1;
  }

  function hide() {
    clearTimer();
    action = null;
    detailText = '';
    hovered = false;
    focused = false;
    if (!ui) return;
    ui.status.hidden = true;
    ui.message.textContent = '';
    ui.undo.hidden = true;
    if(ui.details)ui.details.hidden=true;
  }

  function schedule() {
    clearTimer();
    if (!duration || hovered || focused || ui.status.hidden) return;
    const expected = generation;
    timer = setTimeout(() => {
      if (generation === expected) hide();
    }, duration);
  }

  function elements() {
    if (ui) return ui;
    const status = document.getElementById('playlistStatus');
    const message = document.getElementById('playlistStatusMessage');
    const undo = document.getElementById('restorePlaylist');
    if (!status || !message || !undo) return null;
    ui = {status, message, undo};
    status.classList.add('app-notification');
    message.setAttribute('role', 'status');
    message.setAttribute('aria-live', 'polite');
    message.setAttribute('aria-atomic', 'true');
    status.addEventListener('mouseenter', () => { hovered = true; clearTimer(); });
    status.addEventListener('mouseleave', () => { hovered = false; schedule(); });
    status.addEventListener('focusin', () => { focused = true; clearTimer(); });
    status.addEventListener('focusout', event => {
      focused = status.contains(event.relatedTarget);
      schedule();
    });
    // Boolean undo leaves the playlist controller's existing listener intact.
    undo.addEventListener('click', event => {
      if (typeof action !== 'function') return;
      event.stopImmediatePropagation();
      const callback = action;
      hide();
      callback();
    }, true);
    const close = document.createElement('button');
    close.type = 'button';
    close.className = 'notification-close';
    close.textContent = '×';
    close.setAttribute('aria-label', 'Закрыть уведомление');
    close.addEventListener('click', hide);
    status.append(close);
    return ui;
  }

  function show(message, options = {}) {
    if (!elements()) return false;
    const text = String(message ?? '').trim();
    if (!text) { hide(); return false; }
    clearTimer();
    action = typeof options.undo === 'function' ? options.undo : null;
    const hasUndo = options.undo === true || action !== null;
    duration = hasUndo ? 0 : 5000;
    if (Number.isFinite(options.duration) && options.duration >= 0) duration = options.duration;
    ui.message.textContent = text;
    detailText = typeof options.details === 'string' ? options.details.trim() : '';
    if(detailText&&!ui.details){
      const details=document.createElement('button');details.type='button';details.className='small notification-details';details.textContent='Подробнее';
      details.addEventListener('click',()=>{
        if(!detailText)return;
        const text=detailText;hide();
        void ReportDialog.confirm(text,{title:'Подробности',confirmText:'Понятно'});
      });
      ui.details=details;ui.status.append(details);
    }
    if(ui.details)ui.details.hidden=!detailText;
    ui.undo.hidden = !hasUndo;
    ui.status.hidden = false;
    schedule();
    return true;
  }

  function showOnNextLoad(message) {
    const text = String(message ?? '').trim();
    if (!text) return false;
    try {
      sessionStorage.setItem(reloadKey, JSON.stringify({message: text, created: Date.now()}));
      return true;
    } catch (_) {
      show(text);
      return false;
    }
  }

  function restoreOnLoad() {
    try {
      const stored = sessionStorage.getItem(reloadKey);
      if (!stored) return false;
      // Consume before displaying so another reload cannot repeat the notice.
      sessionStorage.removeItem(reloadKey);
      const notice = JSON.parse(stored);
      if (!notice || typeof notice.message !== 'string' || !Number.isFinite(notice.created)) return false;
      const age = Date.now() - notice.created;
      if (age < 0 || age > 300000) return false;
      return show(notice.message);
    } catch (_) {
      return false;
    }
  }

  return {show, hide, showOnNextLoad, restoreOnLoad};
})();
'''
