"""Current week and expandable weekly history for the listening report."""


def listening_weeks_html(chevron_icon: str, cover_icon: str) -> str:
    return f"""
      <section class="listening-weeks" id="listeningWeeks" aria-labelledby="listeningWeekTitle" hidden>
        <h2 id="listeningWeekTitle">На этой неделе</h2>
        <p class="listening-week-dates" id="listeningWeekDates"></p>
        <p class="listening-week-note" id="listeningWeekStatus" role="status" hidden></p>
        <div id="listeningWeekOverview" hidden></div>
        <section class="listening-week-history" id="listeningWeekPast" aria-labelledby="listeningWeekHistoryTitle" hidden>
          <h2 id="listeningWeekHistoryTitle">Прошлые недели</h2>
          <div id="listeningWeekHistory"></div>
          <p class="listening-week-note" id="listeningWeekHistoryStatus" role="status" hidden></p>
        </section>
      </section>
      <template id="listeningWeekCards">
        <div class="listening-week-cards">
          <article class="listening-week-card">
            <h3>Прослушано</h3>
            <div class="listening-week-total">
              <p class="listening-week-time" data-week-time></p>
              <p class="listening-week-plays" data-week-plays></p>
            </div>
          </article>
          <article class="listening-week-card">
            <h3>Любимый исполнитель</h3>
            <div class="listening-week-favorite">
              <p data-week-artist></p>
              <span class="listening-cover listening-artist-cover listening-week-art" aria-hidden="true">{cover_icon}<img alt="" data-week-artist-cover hidden></span>
            </div>
          </article>
          <article class="listening-week-card">
            <h3>Любимый трек</h3>
            <div class="listening-week-favorite">
              <p data-week-track></p>
              <span class="listening-cover listening-week-art" aria-hidden="true">{cover_icon}<img alt="" data-week-track-cover hidden></span>
            </div>
          </article>
        </div>
      </template>
      <template id="listeningWeekHistoryRow">
        <details class="listening-week-row">
          <summary>
            <span class="listening-cover listening-week-thumb" aria-hidden="true">{cover_icon}<img alt="" data-week-thumb hidden></span>
            <span class="listening-week-row-copy">
              <strong data-week-period></strong>
              <span data-week-highlight></span>
              <small data-week-count></small>
            </span>
            <span class="listening-week-chevron" aria-hidden="true">{chevron_icon}</span>
          </summary>
          <div class="listening-week-details" data-week-details></div>
        </details>
      </template>
    """


LISTENING_WEEKS_CSS = r"""
.listening-weeks { margin-block-start: clamp(38px, 6cqi, 76px); }
.listening-weeks h2 { margin: 0; font-size: clamp(23px, 3.1cqi, 36px); line-height: 1.16; font-weight: 900; }
.listening-week-dates { margin: 6px 0 18px; color: var(--listening-muted); font-size: clamp(16px, 2cqi, 21px); }
.listening-week-note { margin: 12px 0 0; color: var(--listening-muted); }
.listening-week-cards { display: grid; grid-template-columns: .9fr 1fr 1fr; gap: 12px; }
.listening-week-card {
  display: flex; flex-direction: column; justify-content: space-between; gap: 12px;
  min-width: 0; padding: clamp(12px, 1.85cqi, 22px);
  border-radius: var(--radius); background: #0e1a2896;
}
.listening-week-card h3 { margin: 0; color: var(--listening-muted); font-size: 14px; font-weight: 650; }
.listening-week-card p { margin: 0; line-height: 1.15; }
.listening-week-total { display: grid; gap: 6px; }
.listening-week-time { font-size: clamp(24px, 3.8cqi, 42px); font-weight: 900; }
.listening-week-plays { color: var(--listening-muted); }
.listening-week-favorite { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.listening-week-favorite p { min-width: 0; font-size: clamp(17px, 2.1cqi, 25px); font-weight: 850; overflow-wrap: anywhere; }
.listening-week-art { flex-shrink: 0; align-self: center; width: clamp(46px, 6.5cqi, 76px); }
.listening-week-history { margin-block-start: clamp(32px, 4.5cqi, 54px); }
#listeningWeekHistory { display: grid; gap: 8px; margin-top: 14px; }
.listening-week-row { overflow: clip; border-radius: var(--radius-tile); background: #0e1a287a; }
.listening-week-row > summary {
  display: grid; grid-template-columns: auto minmax(0, 1fr) auto; align-items: center; gap: 14px;
  padding: 10px 14px; border-radius: var(--radius-tile); cursor: pointer; list-style: none;
}
.listening-week-row[open] > summary { border-radius: var(--radius-tile) var(--radius-tile) 0 0; }
.listening-week-row > summary::-webkit-details-marker { display: none; }
.listening-week-row > summary:hover { background: #c4eccd12; }
.listening-week-row > summary:focus-visible { outline: 2px solid currentColor; outline-offset: -2px; }
.listening-week-thumb { width: 48px; border-radius: 7px; }
.listening-week-row-copy { display: grid; gap: 2px; line-height: 1.25; }
.listening-week-row-copy strong { font-size: clamp(16px, 2cqi, 20px); font-weight: 850; }
.listening-week-row-copy span { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.listening-week-row-copy small { color: var(--listening-muted); }
.listening-week-chevron { display: grid; place-items: center; }
.listening-week-chevron svg { width: 18px; height: 18px; }
.listening-week-row[open] .listening-week-chevron { transform: rotate(90deg); }
.listening-week-details { padding: 2px 12px 12px; }
@container listening (max-width: 720px) {
  .listening-week-cards { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .listening-week-card:first-child { grid-column: 1 / -1; }
}
@container listening (max-width: 380px) {
  .listening-week-cards { grid-template-columns: minmax(0, 1fr); }
}
"""


LISTENING_WEEKS_JS = r"""
function listeningWeekStart(date = new Date()) {
  const dayOffset = (date.getDay() + 6) % 7;
  return new Date(date.getFullYear(), date.getMonth(), date.getDate() - dayOffset);
}

function listeningWeekOffset(monday, weeks) {
  return new Date(monday.getFullYear(), monday.getMonth(), monday.getDate() + 7 * weeks);
}

function listeningArchiveBoundaries(month, currentWeek) {
  const monthStart = new Date(month.getFullYear(), month.getMonth(), 1);
  const nextMonth = new Date(month.getFullYear(), month.getMonth() + 1, 1);
  const boundaries = [];
  let monday = listeningWeekStart(monthStart);
  while (monday < currentWeek) {
    const followingMonday = listeningWeekOffset(monday, 1);
    if (followingMonday.getTime() - 1 >= nextMonth.getTime()) break;
    if (!boundaries.length) boundaries.push(Math.max(0, monday.getTime()));
    boundaries.push(followingMonday.getTime());
    monday = followingMonday;
  }
  return boundaries;
}

async function requestListeningWeeks(boundaries) {
  const params = new URLSearchParams();
  for (const boundary of boundaries) params.append('boundary', boundary);
  const response = await fetch('/api/listening-weeks?' + params, {cache: 'no-store'});
  const result = await response.json();
  if (!response.ok || !result.ok) throw new Error(result.error);
  return result;
}

class ReportListeningWeeks {
  constructor(coverForEntry, numberFormat) {
    this.coverForEntry = coverForEntry;
    this.numberFormat = numberFormat;
    this.plurals = new Intl.PluralRules('ru-RU');
    this.dateFormat = new Intl.DateTimeFormat('ru-RU', {day: 'numeric', month: 'short'});
    this.yearFormat = new Intl.DateTimeFormat('ru-RU', {day: 'numeric', month: 'short', year: 'numeric'});
    this.requestId = 0;
    this.historyRequestId = 0;
    this.weekStart = null;
    const ids = ['listeningWeeks', 'listeningWeekDates', 'listeningWeekStatus', 'listeningWeekOverview',
      'listeningWeekPast', 'listeningWeekHistory', 'listeningWeekHistoryStatus',
      'listeningWeekCards', 'listeningWeekHistoryRow'];
    this.ui = Object.fromEntries(ids.map(id => [id, document.getElementById(id)]));
    this.currentCards = this.makeCards();
    this.ui.listeningWeekOverview.append(this.currentCards);
  }

  dateLabel(start, end) {
    const first = new Date(start);
    const last = new Date(end - 1);
    const year = this.weekStart.getFullYear();
    const format = first.getFullYear() === year && last.getFullYear() === year ? this.dateFormat : this.yearFormat;
    return format.formatRange(first, last);
  }

  playsLabel(plays) {
    const noun = {one: 'прослушивание', few: 'прослушивания'}[this.plurals.select(plays)] || 'прослушиваний';
    return this.numberFormat.format(plays) + ' ' + noun;
  }

  showStatus(element, message) {
    if (element.textContent !== message) element.textContent = message;
    element.hidden = !message;
  }

  async refresh(month, reloadHistory = false) {
    const ui = this.ui;
    const requestId = ++this.requestId;
    const start = listeningWeekStart();
    const end = listeningWeekOffset(start, 1);
    const weekChanged = this.weekStart?.getTime() !== start.getTime();
    if (weekChanged) {
      this.weekStart = start;
      ui.listeningWeekOverview.hidden = true;
      ui.listeningWeekDates.textContent = this.dateLabel(start.getTime(), end.getTime());
    }
    ui.listeningWeeks.hidden = false;
    if (reloadHistory || weekChanged) void this.refreshHistory(month, start);
    if (ui.listeningWeekOverview.hidden) this.showStatus(ui.listeningWeekStatus, 'Загружаем статистику недели…');
    try {
      const {weeks: [current]} = await requestListeningWeeks([start.getTime(), end.getTime()]);
      if (requestId !== this.requestId) return;
      const active = this.hasActivity(current);
      ui.listeningWeekOverview.hidden = !active;
      if (active) this.fillCards(this.currentCards, current);
      this.showStatus(ui.listeningWeekStatus, active ? '' : 'На этой неделе пока нет прослушиваний.');
    } catch {
      if (requestId === this.requestId) this.showStatus(ui.listeningWeekStatus, 'Не удалось загрузить статистику недели.');
    }
  }

  hasActivity(week) {
    return week.plays > 0 || week.listenedMs !== null;
  }

  async refreshHistory(month, currentWeek = listeningWeekStart()) {
    const ui = this.ui;
    const requestId = ++this.historyRequestId;
    const boundaries = listeningArchiveBoundaries(month, currentWeek);
    ui.listeningWeekPast.hidden = false;
    ui.listeningWeekHistory.replaceChildren();
    if (!boundaries.length) {
      this.renderHistory([]);
      return;
    }
    this.showStatus(ui.listeningWeekHistoryStatus, 'Загружаем прошлые недели…');
    try {
      const {weeks} = await requestListeningWeeks(boundaries);
      if (requestId === this.historyRequestId) this.renderHistory(weeks);
    } catch {
      if (requestId === this.historyRequestId) {
        this.showStatus(ui.listeningWeekHistoryStatus, 'Не удалось загрузить прошлые недели.');
      }
    }
  }

  makeCards() {
    return this.ui.listeningWeekCards.content.firstElementChild.cloneNode(true);
  }

  setTopCover(image, entry) {
    setListeningCover(image, entry ? this.coverForEntry(entry) : '');
  }

  fillCards(cards, week) {
    const artist = week.artists[0];
    const track = week.tracks[0];
    cards.querySelector('[data-week-time]').textContent = formatListeningMinutes(this.numberFormat, week.listenedMs);
    cards.querySelector('[data-week-plays]').textContent = this.playsLabel(week.plays);
    cards.querySelector('[data-week-artist]').textContent = artist?.name || '—';
    cards.querySelector('[data-week-track]').textContent = track?.title || '—';
    this.setTopCover(cards.querySelector('[data-week-artist-cover]'), artist);
    this.setTopCover(cards.querySelector('[data-week-track-cover]'), track);
  }

  renderHistory(weeks) {
    const ui = this.ui;
    for (const week of [...weeks].reverse()) {
      if (!this.hasActivity(week)) continue;
      const row = ui.listeningWeekHistoryRow.content.firstElementChild.cloneNode(true);
      const track = week.tracks[0];
      row.querySelector('[data-week-period]').textContent = this.dateLabel(week.start, week.end);
      const highlight = row.querySelector('[data-week-highlight]');
      highlight.hidden = !track;
      if (track) highlight.textContent = track.title;
      row.querySelector('[data-week-count]').textContent = this.playsLabel(track?.plays ?? week.plays);
      this.setTopCover(row.querySelector('[data-week-thumb]'), track);
      const cards = this.makeCards();
      this.fillCards(cards, week);
      row.querySelector('[data-week-details]').append(cards);
      ui.listeningWeekHistory.append(row);
    }
    this.showStatus(ui.listeningWeekHistoryStatus, ui.listeningWeekHistory.childElementCount ? '' :
      'В этом месяце нет завершённых недель с прослушиваниями.');
  }
}
"""
