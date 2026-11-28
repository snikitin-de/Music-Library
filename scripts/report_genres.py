"""Whole-chip horizontal genre navigation for the standalone report."""

GENRES_JS = r"""
function setupWholeGenreRail(rail, previous, next) {
  const originalAttributes = new WeakMap();
  const chips = () => [...rail.querySelectorAll('.music-genre')];
  const edgeSpace = () => Math.max(0, parseFloat(getComputedStyle(rail).scrollPaddingInlineStart) || 40);
  const maximumScroll = () => Math.max(0, rail.scrollWidth - rail.clientWidth);
  const viewport = () => {
    const left = rail.getBoundingClientRect().left + rail.clientLeft;
    const right = left + rail.clientWidth;
    return {
      left: previous.hidden ? left : Math.max(left + edgeSpace(), previous.getBoundingClientRect().right + 8),
      right: next.hidden ? right : Math.min(right - edgeSpace(), next.getBoundingClientRect().left - 8),
    };
  };

  function refresh() {
    // Reserve enough room for a long label between both navigation buttons.
    // visibility preserves each chip's geometry and the rail's scrollWidth.
    rail.style.setProperty('--genre-chip-max-width', `${Math.max(1, rail.clientWidth - 2 * edgeSpace())}px`);
    previous.hidden = rail.scrollLeft <= 0;
    next.hidden = rail.scrollLeft >= maximumScroll();
    const bounds = viewport();
    const buttons = chips();
    const visible = [];
    buttons.forEach(chip => {
      if (!originalAttributes.has(chip)) {
        originalAttributes.set(chip, {
          tabIndex: chip.getAttribute('tabindex'),
          ariaHidden: chip.getAttribute('aria-hidden'),
        });
      }
      const rect = chip.getBoundingClientRect();
      const whole = rail.clientWidth > 0 && rect.left >= bounds.left && rect.right <= bounds.right;
      chip.style.visibility = whole ? '' : 'hidden';
      if (whole) {
        visible.push(chip);
        const original = originalAttributes.get(chip);
        for (const [name, value] of [['tabindex', original.tabIndex], ['aria-hidden', original.ariaHidden]]) {
          if (value === null) chip.removeAttribute(name);
          else chip.setAttribute(name, value);
        }
      } else {
        chip.setAttribute('tabindex', '-1');
        chip.setAttribute('aria-hidden', 'true');
      }
    });
    const focused = document.activeElement;
    let replacement;
    if (focused === previous && previous.hidden) replacement = !next.hidden ? next : visible[0];
    else if (focused === next && next.hidden) replacement = !previous.hidden ? previous : visible.at(-1);
    else if (buttons.includes(focused) && focused.style.visibility === 'hidden') replacement = visible[0];
    if (replacement) replacement.focus({preventScroll: true});
  }

  function scrollTo(left, instant = false) {
    const reduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    rail.scrollTo({left: Math.max(0, Math.min(left, maximumScroll())), behavior: instant || reduced ? 'instant' : 'smooth'});
    refresh();
  }

  function turn(direction) {
    refresh();
    const bounds = viewport();
    const buttons = chips();
    const target = direction > 0
      ? buttons.find(chip => chip.getBoundingClientRect().right > bounds.right)
      : buttons.reverse().find(chip => chip.getBoundingClientRect().left < bounds.left);
    if (!target) return;
    const rect = target.getBoundingClientRect();
    const left = rail.getBoundingClientRect().left + rail.clientLeft;
    const delta = direction > 0
      ? rect.left - left - edgeSpace()
      : rect.right - (left + rail.clientWidth - edgeSpace());
    scrollTo(rail.scrollLeft + delta);
  }

  function onKeydown(event) {
    if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
    const buttons = chips();
    const current = buttons.indexOf(event.target);
    if (current < 0) return;
    const index = event.key === 'Home' ? 0 : event.key === 'End' ? buttons.length - 1
      : Math.max(0, Math.min(buttons.length - 1, current + (event.key === 'ArrowRight' ? 1 : -1)));
    const target = buttons[index];
    event.preventDefault();
    refresh();
    if (target.style.visibility === 'hidden') {
      const rect = target.getBoundingClientRect();
      const left = rail.getBoundingClientRect().left + rail.clientLeft;
      scrollTo(rail.scrollLeft + rect.left - left - edgeSpace(), true);
    }
    target.focus({preventScroll: true});
  }

  rail.addEventListener('scroll', refresh, {passive: true});
  rail.addEventListener('keydown', onKeydown);
  if (typeof ResizeObserver !== 'undefined') new ResizeObserver(refresh).observe(rail);
  else window.addEventListener('resize', refresh);
  refresh();
  return {refresh, turn};
}
"""

GENRES_CSS = """
.music-genre { max-width: var(--genre-chip-max-width, 100%); white-space: normal; overflow-wrap: anywhere; text-overflow: clip; overflow: visible; }
"""
