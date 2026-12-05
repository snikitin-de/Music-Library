"""Track metadata editor embedded in the standalone report."""

from report_dialogs import dialog_header_html


def tag_editor_html():
    return f'''<dialog class="app-dialog track-tag-dialog" id="trackTagDialog" aria-labelledby="trackTagTitle">
      <form id="trackTagForm">
        {dialog_header_html("trackTagTitle", "Редактировать теги", "trackTagCancel")}
        <p id="trackTagFilename" class="app-dialog-message"></p>
        <fieldset id="trackTagFields" hidden>
          <div class="track-tag-assets">
            <div class="track-tag-cover">
              <img id="trackTagCoverPreview" alt="Обложка трека" hidden>
              <label>Обложка
                <input id="trackTagCover" type="file" accept="image/jpeg,image/png" aria-describedby="trackTagCoverHint">
                <small id="trackTagCoverHint">JPEG или PNG, до 10 МБ</small>
              </label>
            </div>
            <label>Текст песни
              <input id="trackTagLyrics" type="file" accept=".lrc,.txt" aria-describedby="trackTagLyricsHint">
              <small id="trackTagLyricsHint">.lrc или .txt, до 256 КБ. Файл сохранится рядом с треком.</small>
            </label>
          </div>
          <div class="track-tag-grid" id="trackTagMain"></div>
          <details id="trackTagAdvanced">
            <summary>Дополнительные теги</summary>
            <div class="track-tag-grid" id="trackTagExtra"></div>
          </details>
        </fieldset>
        <p id="trackTagStatus" class="app-dialog-message" role="status"></p>
        <div class="playlist-dialog-actions">
          <button class="small" id="trackTagCancel" type="button">Закрыть</button>
          <button class="small" id="trackTagSave" type="submit" disabled>Проверить</button>
        </div>
      </form>
    </dialog>'''


TAG_EDITOR_CSS = """
.track-tag-dialog { width: min(720px, calc(100vw - 32px)); }
.track-tag-dialog form { display: grid; gap: 16px; }
.track-tag-dialog fieldset { min-width: 0; padding: 0; margin: 0; border: 0; }
.track-tag-dialog details { margin-top: 18px; }
.track-tag-dialog summary { cursor: pointer; padding: 8px 0; }
.track-tag-grid, .track-tag-assets { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px; align-items: start; }
.track-tag-assets { border-bottom: 1px solid #ffffff1a; padding-bottom: 16px; margin-bottom: 16px; }
.track-tag-dialog label { display: grid; gap: 6px; min-width: 0; }
.track-tag-dialog label small { color: var(--muted); }
.track-tag-cover { display: flex; gap: 12px; align-items: center; }
.track-tag-cover img { width: 64px; height: 64px; border-radius: 6px; object-fit: contain; background: #151515; }
.track-tag-dialog input, .track-tag-dialog textarea, .track-tag-dialog select { width: 100%; }
.track-tag-dialog input[type=file] {
  min-height: 0; height: auto; padding: 0; border: 0; border-radius: 0;
  background: transparent; font-size: 12px;
}
.track-tag-dialog input[type=file]::file-selector-button {
  margin-inline-end: 8px; padding: 6px 10px; border: 0; border-radius: 5px;
  background: #383838; color: var(--text); font: inherit; cursor: pointer;
}
.track-tag-dialog input[type=file]:enabled:hover::file-selector-button { background: #484848; }
.track-tag-dialog textarea, .track-tag-dialog select {
  border: 1px solid transparent; border-radius: 8px; padding: 8px 12px; font: inherit; color: var(--text); background: #303030;
}
.track-tag-dialog textarea { resize: vertical; min-height: 66px; }
.track-tag-dialog #trackTagStatus:empty { display: none; }
.track-tag-dialog #trackTagStatus[data-error="true"] { color: #ffacba; }
@media (max-width: 580px) {
  .track-tag-grid, .track-tag-assets { grid-template-columns: minmax(0, 1fr); }
}
"""


TAG_EDITOR_JS = r"""
class ReportTagEditor {
  constructor({mode, release, saved}) {
    Object.assign(this, {mode, release, saved});
    const ids = ['Dialog', 'Form', 'Filename', 'Fields', 'CoverPreview', 'Cover', 'CoverHint',
      'Lyrics', 'Main', 'Advanced', 'Extra', 'Status', 'Cancel', 'Save'];
    this.ui = Object.fromEntries(ids.map(id => [id, document.getElementById('trackTag' + id)]));
    const ui = this.ui;
    ui.Cancel.addEventListener('click', () => ui.Dialog.close());
    ui.Dialog.addEventListener('cancel', event => {
      if (this.busy) event.preventDefault();
    });
    ui.Dialog.addEventListener('close', () => {
      this.session = null;
      this.preview('');
      if (this.trigger?.isConnected) this.trigger.focus({preventScroll: true});
    });
    ui.Cover.addEventListener('change', () => {
      const file = ui.Cover.files[0];
      this.preview(this.session.cover_url, file?.size <= 10 * 1024 * 1024 ? file : null);
    });
    for (const event of ['input', 'change']) {
      ui.Fields.addEventListener(event, () => {
        if (!this.session?.pending) return;
        this.session.pending = null;
        this.resetSaveLabel();
        this.status();
      });
    }
    ui.Form.addEventListener('submit', event => {
      event.preventDefault();
      void this.submit();
    });
  }

  status(message = '', error = false) {
    this.ui.Status.textContent = message;
    this.ui.Status.dataset.error = String(error);
  }

  resetSaveLabel() {
    this.ui.Save.textContent = this.mode() === 'real' ? 'Сохранить' : 'Проверить';
  }

  preview(url, file) {
    if (this.previewUrl) URL.revokeObjectURL(this.previewUrl);
    this.previewUrl = file ? URL.createObjectURL(file) : '';
    const src = this.previewUrl || url;
    if (src) this.ui.CoverPreview.src = src;
    else this.ui.CoverPreview.removeAttribute('src');
    this.ui.CoverPreview.hidden = !src;
  }

  async request(url, body) {
    if (location.protocol === 'file:') throw new Error('Откройте отчёт через локальный сервер.');
    const response = await fetch(url, body ? {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body),
    } : {cache: 'no-store'});
    const result = await response.json();
    if (!response.ok || !result.ok) throw new Error(result.error || 'Редактор недоступен.');
    return result;
  }

  async open(path, cover = '') {
    const ui = this.ui;
    const session = this.session = {path};
    this.trigger = document.activeElement;
    ui.Form.reset();
    ui.Main.replaceChildren();
    ui.Extra.replaceChildren();
    ui.Advanced.open = false;
    ui.Advanced.hidden = true;
    ui.Filename.textContent = path.split(/[\\/]/).pop();
    ui.Fields.hidden = false;
    ui.Fields.disabled = true;
    this.preview(cover);
    ui.Save.disabled = true;
    this.resetSaveLabel();
    this.status('Загружаю теги…');
    ui.Dialog.showModal();
    try {
      const result = await this.request('/api/track-tags?' + new URLSearchParams({file: path}));
      if (this.session !== session) return;
      Object.assign(session, result);
      ui.Filename.textContent = result.name;
      ui.Cover.disabled = !result.can_embed_cover;
      ui.CoverHint.textContent = result.can_embed_cover
        ? 'JPEG или PNG, до 10 МБ' : 'Формат трека не поддерживает встроенную обложку.';
      this.preview(result.cover_url);
      session.inputs = result.fields.map(field => [field, this.addField(field)]);
      ui.Advanced.hidden = !ui.Extra.children.length;
      ui.Fields.disabled = false;
      ui.Save.disabled = false;
      this.status();
    } catch (error) {
      if (this.session === session) this.status(error.message, true);
    }
  }

  addField(field) {
    const label = document.createElement('label');
    const caption = document.createElement('span');
    caption.textContent = field.label;
    let input;
    if (field.kind === 'bool') {
      input = document.createElement('select');
      input.add(new Option('Не задано', ''));
      input.add(new Option('Да', 'true'));
      input.add(new Option('Нет', 'false'));
    } else if (['lines', 'multiline', 'timed'].includes(field.kind)) {
      input = document.createElement('textarea');
      input.rows = 2;
      if (field.kind === 'lines') input.placeholder = 'Одно значение на строку';
      if (field.kind === 'timed') input.placeholder = '[["Строка", 1000]]';
    } else {
      input = document.createElement('input');
      if (field.kind === 'date') input.placeholder = 'ГГГГ или ГГГГ-ММ-ДД';
      if (field.kind === 'integer') input.inputMode = 'numeric';
      if (field.kind === 'number') input.inputMode = 'decimal';
    }
    input.value = field.value;
    label.append(caption, input);
    (field.main ? this.ui.Main : this.ui.Extra).append(label);
    return input;
  }

  async uploadCover(file) {
    if (file.size > 10 * 1024 * 1024) throw new Error('Размер обложки превышает 10 МБ.');
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onerror = () => reject(new Error('Не удалось прочитать обложку.'));
      reader.onload = () => resolve(reader.result.split(',')[1]);
      reader.readAsDataURL(file);
    });
  }

  async uploadLyrics(file) {
    const extension = file.name.slice(file.name.lastIndexOf('.')).toLowerCase();
    if (!['.lrc', '.txt'].includes(extension)) throw new Error('Выберите файл .lrc или .txt.');
    if (file.size > 256 * 1024) throw new Error('Размер текста песни превышает 256 КБ.');
    const bytes = await file.arrayBuffer();
    let text;
    try {
      text = new TextDecoder('utf-8', {fatal: true}).decode(bytes);
    } catch (_error) {
      text = new TextDecoder('windows-1251').decode(bytes);
    }
    return {extension, text};
  }

  async submit() {
    const ui = this.ui;
    const session = this.session;
    if (this.busy || !session?.inputs) return;
    const real = this.mode() === 'real';
    this.busy = ui.Fields.disabled = ui.Save.disabled = ui.Cancel.disabled = true;
    try {
      if (real && session.pending) {
        const body = session.pending;
        this.status('Сохраняю изменения…');
        if (Object.keys(body.tags).length || body.cover) await this.release(session.path);
        const result = await this.request('/api/track-tags', {
          ...body, mode: 'real', confirm: 'EDIT_TRACK_TAGS',
        });
        ui.Dialog.close();
        this.saved(result);
        return;
      }
      const changed = session.inputs.filter(([field, input]) => field.value !== input.value);
      const tags = Object.fromEntries(changed.map(([field, input]) => [field.name, input.value]));
      const items = changed.map(([field]) => field.label);
      const body = {file: session.path, revision: session.revision, tags};
      if (ui.Cover.files[0]) {
        body.cover = await this.uploadCover(ui.Cover.files[0]);
        items.push('Встроенная обложка');
      }
      if (ui.Lyrics.files[0]) {
        body.lyrics = await this.uploadLyrics(ui.Lyrics.files[0]);
        items.push('Текст песни рядом с треком');
      }
      if (!items.length) throw new Error('Нет изменений для сохранения.');
      if (!real) {
        this.status('Проверяю изменения…');
        const preview = await this.request('/api/track-tags', body);
        this.status('Будут изменены поля и файлы\n' + preview.items.join('\n') + '\n\nДля записи включите «Применить изменения» в настройках отчёта.');
        return;
      }
      session.pending = body;
      ui.Save.textContent = 'Подтвердить запись';
      this.status('Проверьте изменения для этого трека\n' + items.join('\n'));
    } catch (error) {
      session.pending = null;
      this.resetSaveLabel();
      this.status(error.message, true);
    } finally {
      this.busy = ui.Fields.disabled = ui.Save.disabled = ui.Cancel.disabled = false;
    }
  }
}
"""
