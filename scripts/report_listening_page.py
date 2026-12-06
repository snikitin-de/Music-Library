"""Monthly listening report and a clock for actual playback."""

from report_listening_weeks import listening_weeks_html


def listening_page_html(title, newer_icon, older_icon, cover_icon):
    return f"""
    <section class="report-view listening-page" data-page="listeningStats" id="listeningStats" aria-labelledby="listeningStatsTitle" hidden>
      <h1 id="listeningStatsTitle">{title}</h1>
      <div class="listening-hero">
        <div class="listening-period" role="group" aria-label="Месяц прослушивания">
          <button id="listeningNext" type="button" aria-label="Следующий месяц">{newer_icon}</button>
          <h2 id="listeningMonth" aria-live="polite"></h2>
          <button id="listeningPrevious" type="button" aria-label="Предыдущий месяц">{older_icon}</button>
        </div>
        <dl id="listeningTotals" class="listening-totals" hidden>
          <div><dt>Прослушано</dt><dd id="listeningMinutes"></dd></div>
          <div><dt>Прослушиваний</dt><dd id="listeningPlays"></dd></div>
        </dl>
        <p id="listeningStatus" class="listening-status" role="status" hidden></p>
      </div>
      <div id="listeningRankings" class="listening-rankings" hidden>
        <section class="listening-ranking" aria-labelledby="listeningArtistsTitle">
          <h2 id="listeningArtistsTitle">Любимые исполнители</h2>
          <div class="listening-cover listening-artist-cover" aria-hidden="true">{cover_icon}<img id="listeningArtistCover" alt="" hidden></div>
          <ol id="listeningArtists"></ol>
        </section>
        <section class="listening-ranking" aria-labelledby="listeningTracksTitle">
          <h2 id="listeningTracksTitle">Любимые треки</h2>
          <div class="listening-cover listening-track-cover" aria-hidden="true">{cover_icon}<img id="listeningTrackCover" alt="" hidden></div>
          <ol id="listeningTracks"></ol>
        </section>
      </div>
      {listening_weeks_html(older_icon, cover_icon)}
    </section>
    """


LISTENING_CSS = r"""
.side-nav a[href="#listeningStats"] span { white-space: normal; overflow-wrap: anywhere; }
.app-workspace:has(#listeningStats:not([hidden])) {
  background:
    radial-gradient(ellipse 6% 5% at 86% 7%, #293d51 calc(100% - 1px), transparent),
    radial-gradient(ellipse 53% 42% at 92% -12%, #0e1a27 calc(100% - 1px), transparent),
    radial-gradient(ellipse 9% 7% at 81% 77%, #162738 calc(100% - 1px), transparent),
    radial-gradient(ellipse 65% 58% at 101% 79%, #20354a calc(100% - 1px), transparent),
    radial-gradient(ellipse 45% 39% at -15% 85%, #122131 calc(100% - 1px), transparent),
    #192a3d;
}
.listening-page {
  --listening-ink: #c4eccd;
  --listening-muted: #b2d6bd;
  container: listening / inline-size;
  max-width: 1220px;
  margin-inline: auto;
  padding-top: clamp(24px, 4vw, 54px);
  color: var(--listening-ink);
}
.listening-page h1 { margin: 0; font-size: clamp(24px, 3.2vw, 36px); line-height: 1.16; font-weight: 900; }
.listening-hero {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, auto);
  align-items: end;
  gap: 14px 24px;
  padding-block: clamp(24px, 4.8cqi, 60px);
}
.listening-period {
  display: grid; grid-column: 2; grid-row: 1;
  grid-template-columns: 36px minmax(0, auto) 36px;
  align-items: center; justify-content: end;
  gap: clamp(8px, 1.4cqi, 16px);
}
.listening-period h2 {
  margin: 0; font-size: clamp(23px, 5.9cqi, 70px); line-height: 1.05; font-weight: 1000;
  letter-spacing: -.045em; text-align: right; text-wrap: balance;
}
.listening-period button {
  display: grid; place-items: center; width: 36px; height: 36px;
  padding: 0; border: 0; border-radius: 50%; background: #b9e8d31a; color: inherit;
}
.listening-period button:hover:not(:disabled) { background: #b9e8d33b; }
.listening-period button:focus-visible { outline: 2px solid currentColor; outline-offset: 3px; }
.listening-period button:disabled { opacity: .38; }
.listening-period svg { width: 20px; height: 20px; }
.listening-totals { display: flex; grid-column: 1; grid-row: 1; flex-wrap: wrap; gap: 12px 32px; margin: 0; }
.listening-totals[hidden], .listening-rankings[hidden], .listening-ranking[hidden], .listening-cover img[hidden] { display: none; }
.listening-totals div { display: flex; flex-direction: column-reverse; gap: 5px; }
.listening-totals dt { color: var(--listening-muted); font-size: 14px; }
.listening-totals dd { margin: 0; font-size: clamp(24px, 4cqi, 42px); font-weight: 900; line-height: 1; font-variant-numeric: tabular-nums; }
.listening-status { grid-column: 1 / -1; margin: 0; max-width: 70ch; color: var(--listening-muted); font-size: 14px; }
.listening-rankings { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: clamp(24px, 5cqi, 64px); }
.listening-ranking {
  display: grid; grid-template: auto 1fr / auto minmax(0, 1fr);
  align-items: start; gap: 16px clamp(12px, 2.5cqi, 32px);
}
.listening-ranking h2 { grid-column: 1 / -1; margin: 0; font-size: clamp(20px, 2.8cqi, 34px); line-height: 1.2; font-weight: 900; }
.listening-cover {
  position: relative; display: grid; place-items: center; overflow: hidden;
  width: clamp(64px, 13cqi, 146px); aspect-ratio: 1; align-self: start; border-radius: 12px;
  background: linear-gradient(150deg, #304d53, #202f44);
}
.listening-cover svg { width: 33%; height: 33%; }
.listening-artist-cover { border-radius: 50%; }
.listening-track-cover { border-radius: 0; transform: translateY(5%) rotate(6deg); }
.listening-cover img { position: absolute; inset: 0; width: 100%; height: 100%; object-fit: cover; }
.listening-ranking ol {
  min-width: 0; padding: 0 0 0 1.35em; margin: 0;
  font-size: clamp(15px, 1.9cqi, 21px); font-variant-numeric: tabular-nums;
}
.listening-ranking li { padding: 3px 0 5px 2px; }
.listening-ranking li::marker { content: counter(list-item) "\00a0"; }
.listening-ranking li:first-child::marker { font-weight: 850; }
.listening-rank-row { display: flex; align-items: baseline; gap: .65em; }
.listening-rank-name {
  min-width: 0; margin-right: auto; line-height: 1.25; font-weight: 450;
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
.listening-ranking li:first-child .listening-rank-name { font-weight: 850; }
.listening-rank-count { color: var(--listening-muted); font-size: .76em; }
@container listening (max-width: 800px) {
  .listening-hero { grid-template-columns: minmax(0, 1fr); }
  .listening-period { grid-column: 1; }
  .listening-totals { grid-row: auto; }
}
@container listening (max-width: 620px) {
  .listening-rankings { grid-template-columns: minmax(0, 1fr); }
}
"""


LISTENING_CLOCK_JS = r"""
class ReportListeningClock {
  constructor(audio, save, now = () => Math.round(performance.timeOrigin + performance.now())) {
    this.save = save;
    this.now = now;
    this.startedAt = null;
    this.sessionId = globalThis.crypto?.randomUUID?.() || Math.random().toString(36).slice(2);
    this.sequence = 0;
    const start = () => this.startedAt ??= this.now();
    audio.addEventListener('playing', start);
    audio.addEventListener('seeked', () => {
      if (!audio.paused && !audio.ended && audio.readyState >= 3) start();
    });
    for (const event of ['pause', 'waiting', 'seeking', 'ended', 'error', 'emptied']) {
      audio.addEventListener(event, () => this.stop());
    }
    audio.addEventListener('timeupdate', () => {
      if (this.startedAt !== null && this.now() - this.startedAt >= 15000) this.checkpoint();
    });
  }

  checkpoint() {
    if (this.startedAt === null) return;
    const startedAt = this.startedAt;
    const endedAt = this.now();
    if (endedAt <= startedAt) return;
    this.startedAt = endedAt;
    this.save({id: this.sessionId + '-' + this.sequence++, startedAt, endedAt});
  }

  stop() {
    this.checkpoint();
    this.startedAt = null;
  }
}
"""


LISTENING_PAGE_JS = r"""
function formatListeningMinutes(numberFormat, listenedMs) {
  if (listenedMs === null) return '—';
  if (listenedMs < 60000) return '0 минут';
  return numberFormat.format(Math.floor(listenedMs / 60000)) + ' мин';
}

function setListeningCover(image, cover) {
  if (cover) {
    if (image.getAttribute('src') !== cover) {
      image.hidden = false;
      image.onerror = () => { image.hidden = true; };
      image.src = cover;
    }
  } else {
    image.hidden = true;
    image.removeAttribute('src');
  }
}

class ReportListeningPage {
  constructor(storage, audio, coverForEntry) {
    this.storage = storage;
    this.coverForEntry = coverForEntry;
    const ids = ['listeningStats', 'listeningPrevious', 'listeningNext', 'listeningMonth', 'listeningTotals',
      'listeningMinutes', 'listeningPlays', 'listeningRankings', 'listeningArtists', 'listeningTracks',
      'listeningArtistCover', 'listeningTrackCover', 'listeningStatus'];
    this.ui = Object.fromEntries(ids.map(id => [id, document.getElementById(id)]));
    this.month = this.currentMonth();
    this.monthFormat = new Intl.DateTimeFormat('ru-RU', {month: 'long', year: 'numeric'});
    this.numberFormat = new Intl.NumberFormat('ru-RU');
    this.requestId = 0;
    this.saveFailed = false;
    this.ui.listeningPrevious.addEventListener('click', () => this.moveMonth(-1));
    this.ui.listeningNext.addEventListener('click', () => this.moveMonth(1));
    if (storage.server) {
      this.weeks = new ReportListeningWeeks(this.coverForEntry, this.numberFormat);
      this.clock = new ReportListeningClock(audio, interval => void this.saveTime(interval));
      window.addEventListener('pagehide', () => this.clock.checkpoint());
      document.addEventListener('visibilitychange', () => {
        if (document.hidden) this.clock.checkpoint();
      });
    }
  }

  currentMonth() {
    const now = new Date();
    return new Date(now.getFullYear(), now.getMonth(), 1);
  }

  moveMonth(direction) {
    const next = new Date(this.month.getFullYear(), this.month.getMonth() + direction, 1);
    if (next > this.currentMonth() || next.getFullYear() < 1970) return;
    this.month = next;
    void this.refresh();
    void this.weeks?.refreshHistory(this.month);
  }

  show() {
    this.clock?.checkpoint();
    void this.refresh();
    void this.weeks?.refresh(this.month, true);
  }

  refreshActivity() {
    if (this.ui.listeningStats.hidden) return;
    void this.refresh(true);
    void this.weeks?.refresh(this.month);
  }

  async saveTime(interval) {
    const change = {action: 'listening-time', ...interval};
    try {
      await this.storage.request(change).catch(() => this.storage.request(change));
    } catch {
      this.saveFailed = true;
    }
    this.refreshActivity();
  }

  status(message) {
    this.ui.listeningStatus.textContent = message;
    this.ui.listeningStatus.hidden = !message;
  }

  async refresh(quiet = false) {
    const ui = this.ui;
    if (ui.listeningStats.hidden) return;
    const requestId = ++this.requestId;
    const end = new Date(this.month.getFullYear(), this.month.getMonth() + 1, 1);
    const label = this.monthFormat.formatToParts(this.month)
      .map(({type, value}) => type === 'month' ? value.toLocaleUpperCase('ru-RU') : value)
      .join('');
    if (ui.listeningMonth.textContent !== label) ui.listeningMonth.textContent = label;
    ui.listeningPrevious.disabled = this.month.getFullYear() === 1970 && this.month.getMonth() === 0;
    ui.listeningNext.disabled = this.month >= this.currentMonth();
    if (!this.storage.server) {
      return this.status('Откройте отчёт через локальный сервер, чтобы посмотреть статистику.');
    }
    if (!quiet) {
      ui.listeningTotals.hidden = true;
      ui.listeningRankings.hidden = true;
      this.status('Загружаем статистику…');
    }
    try {
      const params = new URLSearchParams({start: Math.max(0, this.month.getTime()), end: end.getTime()});
      const response = await fetch('/api/listening-stats?' + params, {cache: 'no-store'});
      const summary = await response.json();
      if (!response.ok || !summary.ok) throw new Error(summary.error);
      if (requestId === this.requestId) this.render(summary);
    } catch {
      if (requestId !== this.requestId) return;
      this.status('Не удалось загрузить статистику прослушивания.');
    }
  }

  render({plays, listenedMs, artists, tracks}) {
    const ui = this.ui;
    ui.listeningTotals.hidden = false;
    ui.listeningMinutes.textContent = formatListeningMinutes(this.numberFormat, listenedMs);
    ui.listeningPlays.textContent = this.numberFormat.format(plays);
    ui.listeningRankings.hidden = !plays;
    if (plays) {
      this.renderRank(ui.listeningArtists, ui.listeningArtistCover, artists, 'name');
      this.renderRank(ui.listeningTracks, ui.listeningTrackCover, tracks, 'title');
    }
    if (this.saveFailed) this.status('Не удалось сохранить часть времени прослушивания.');
    else this.status('');
  }

  renderRank(list, image, rows, key) {
    list.parentElement.hidden = !rows.length;
    setListeningCover(image, rows.length ? this.coverForEntry(rows[0]) : '');
    list.replaceChildren(...rows.map((row, index) => {
      const item = document.createElement('li');
      const content = document.createElement('div');
      content.className = 'listening-rank-row';
      const name = document.createElement(index === 0 ? 'strong' : 'span');
      name.className = 'listening-rank-name';
      name.textContent = row[key];
      name.title = row[key];
      const count = document.createElement('small');
      count.className = 'listening-rank-count';
      count.textContent = this.numberFormat.format(row.plays);
      count.title = 'Прослушиваний';
      count.setAttribute('aria-label', 'Прослушиваний: ' + count.textContent);
      content.append(name, count);
      item.append(content);
      return item;
    }));
  }
}
"""
