// Keyboard focus in the Books list. The server decides which book is next and rebuilds the list after
// an action; only the browser can move focus, or see that a rebuild took the focused control away.
//
// Markup (see _build_row and _render_queue_group in ui/workspace.py):
//   data-book-list   the list's container
//   data-row         a book row or a Queue group, with a key that survives a rebuild
//   data-book-title  the link in a book row that opens the book
(function () {
  if (window.colophonFocusRow) return;
  const ROWS = '[data-book-list] [data-row]';
  const shown = (el) => el.getClientRects().length > 0;
  const rows = () => [...document.querySelectorAll(ROWS)].filter(shown);
  const controls = (row) => [...row.querySelectorAll('[tabindex="0"], button')].filter(shown);
  // Where focus last was in the list: {el, key, control, index}.
  let last = null;

  function focus(el) {
    if (!el) return;
    window.colophonMovingFocus = true;
    el.focus({ preventScroll: true });
    window.colophonMovingFocus = false;
    (el.closest('.book-row') || el).scrollIntoView({ block: 'nearest' });
  }

  document.addEventListener('focusin', (e) => {
    const row = e.target.closest(ROWS);
    if (row) {
      last = {
        el: e.target, key: row.dataset.row,
        control: controls(row).indexOf(e.target), index: rows().indexOf(row),
      };
    } else if (!e.target.closest('.q-dialog')) {
      // A dialog opened from a row gives focus back to that row when it closes.
      last = null;
    }
  });
  // Pressing on something that takes no focus leaves the list without a focusin. Losing focus is not
  // enough to go by: a dialog takes it a moment after the button that opened it has let go.
  document.addEventListener('pointerdown', (e) => {
    if (!e.target.closest('[data-book-list], .q-dialog')) last = null;
  }, true);

  // The browser would also scroll the list for these; the server moves or selects instead.
  document.addEventListener('keydown', (e) => {
    if (e.target.matches('[data-book-title]') && ['ArrowUp', 'ArrowDown', ' '].includes(e.key)) {
      e.preventDefault();
    }
  });

  window.colophonFocusRow = (key) => {
    const row = rows().find((r) => r.dataset.row === key);
    if (row) focus(row.querySelector('[data-book-title]'));
  };

  // Call after a rebuild. Focus returns to the same control, or to the row now in its place.
  window.colophonRestoreFocus = () => {
    const lost = last;
    if (!lost) return;
    const deadline = Date.now() + 2000;
    (function attempt() {
      if (last !== lost) return;
      const waiting = lost.el.isConnected || document.activeElement !== document.body;
      const all = rows();
      if (!waiting && all.length) {
        const distance = (r) => Math.abs(all.indexOf(r) - lost.index);
        const same = all.filter((r) => r.dataset.row === lost.key).sort((a, b) => distance(a) - distance(b))[0];
        const row = same || all[Math.min(Math.max(lost.index, 0), all.length - 1)];
        const first = row.matches('.book-row') ? row.querySelector('[data-book-title]') : controls(row)[0];
        focus((same && controls(row)[lost.control]) || first);
      } else if (Date.now() < deadline) {
        setTimeout(attempt, 50);
      }
    })();
  };
})();
