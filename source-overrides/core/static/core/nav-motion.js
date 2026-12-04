/* Sliding nav pill: the green highlight glides from the current tab to the tapped one, in the phone
   dock and in the sidebar. It moves the moment the tap lands, so it plays while the next page loads. */
(() => {
  const reduce = matchMedia('(prefers-reduced-motion: reduce)');

  function setup(container, selector) {
    if (!container) return;
    const items = () => Array.from(container.querySelectorAll(selector));
    const original = items().find(el => el.classList.contains('active'));
    const pill = document.createElement('span');
    pill.className = 'nav-pill';
    pill.setAttribute('aria-hidden', 'true');
    container.prepend(pill);
    container.classList.add('has-nav-pill');

    function rect(el) {
      return { x: el.offsetLeft, y: el.offsetTop, w: el.offsetWidth, h: el.offsetHeight };
    }
    function paint(r, animate) {
      pill.classList.toggle('is-still', !animate || reduce.matches);
      if (!r || !r.w) { pill.style.opacity = '0'; return; }
      pill.style.width = r.w + 'px';
      pill.style.height = r.h + 'px';
      pill.style.transform = `translate(${r.x}px, ${r.y}px)`;
      pill.style.opacity = '1';
    }
    function current() {
      const el = items().find(item => item.classList.contains('active'));
      return el && el.offsetParent ? rect(el) : null;
    }
    paint(current(), false);

    // the sidebar opens on hover and the dock tabs change width: follow without animating
    const follow = new ResizeObserver(() => { if (!container.classList.contains('is-moving')) paint(current(), false); });
    [container, ...items()].forEach(el => follow.observe(el));
    addEventListener('resize', () => paint(current(), false));

    container.addEventListener('click', event => {
      const target = event.target.closest('a');
      if (!target || target.parentElement !== container || target.classList.contains('active')) return;
      if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      const from = current();
      const previous = items().filter(item => item.classList.contains('active'));

      // measure where the tapped tab ends up, then put the tabs back so their widths animate too
      container.classList.add('is-measuring');
      previous.forEach(item => item.classList.remove('active'));
      target.classList.add('active');
      const to = rect(target);
      target.classList.remove('active');
      previous.forEach(item => item.classList.add('active'));
      void container.offsetWidth;
      container.classList.remove('is-measuring');

      if (from) paint(from, false); else { paint(to, false); pill.style.opacity = '0'; }
      void pill.offsetWidth;
      previous.forEach(item => { item.classList.remove('active'); item.removeAttribute('aria-current'); });
      target.classList.add('active');
      target.setAttribute('aria-current', 'page');
      container.classList.add('is-moving');
      paint(to, true);
      setTimeout(() => container.classList.remove('is-moving'), 400);
    });

    // back/forward restores this page from memory: put the pill back on this page's own tab
    addEventListener('pageshow', event => {
      if (!event.persisted) return;
      items().forEach(item => { item.classList.toggle('active', item === original); if (item !== original) item.removeAttribute('aria-current'); });
      paint(current(), false);
    });
  }

  setup(document.querySelector('.mobile-dock'), ':scope > a');
  setup(document.querySelector('#sidebar nav'), ':scope > a');
})();
