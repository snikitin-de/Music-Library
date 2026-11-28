"""Incremental mounting of report track rows and duplicate groups."""

REPORT_PAGINATION_JS = r"""
class ReportPagedList {
  constructor(container, panel, page, onMount) {
    this.container = container;
    this.panel = panel;
    this.page = page;
    this.onMount = onMount;
    this.items = [];
    this.limit = 10;
    this.started = false;
    this.button = panel.querySelector('button');
    this.count = panel.querySelector('[role="status"]');
    this.automatic = panel.dataset?.autoLoad === 'true' && 'IntersectionObserver' in window;
    this.button.addEventListener('click', () => this.more());
    if ('IntersectionObserver' in window) {
      this.observer = new IntersectionObserver(entries => {
        if (entries.some(entry => entry.isIntersecting)) this.more();
      }, {rootMargin: '200px 0px'});
      this.observer.observe(this.automatic ? this.panel : this.button);
    }
  }

  setItems(items, reset = true) {
    this.items = items;
    if (reset) this.limit = 10;
    if (this.started) this.render();
  }

  activate() {
    if (!this.started) {
      this.started = true;
      this.render();
    }
  }

  more() {
    if (!this.started || this.page.hidden || this.limit >= this.items.length) return;
    this.limit += 10;
    this.render();
  }

  render() {
    const next = this.items.slice(0, this.limit);
    const wanted = new Set(next);
    const mounted = this.container.tBodies ?? this.container.children;
    Array.from(mounted).forEach(card => {
      if (!wanted.has(card)) {
        card.querySelectorAll('audio').forEach(player => player.pause());
        card.remove();
      }
    });
    next.forEach((card, index) => {
      if (mounted[index] !== card) {
        this.container.insertBefore(card, mounted[index] || null);
      }
      this.onMount(card, index);
    });
    const hasMore = next.length < this.items.length;
    this.panel.hidden = this.items.length === 0 || (!this.count && !hasMore);
    this.button.hidden = this.automatic || !hasMore;
    if (this.count) this.count.textContent = 'Показано ' + next.length.toLocaleString('ru-RU') + ' из ' + this.items.length.toLocaleString('ru-RU');
  }
}
"""
