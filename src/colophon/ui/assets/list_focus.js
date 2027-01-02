// Keyboard focus in the Books list. The server decides which book is next and rebuilds the list after
// an action; only the browser can move focus, or see that a rebuild took the focused control away.
//
// Markup (see _build_row and _render_queue_group in ui/workspace.py):
//   data-book-list   the list's container
//   data-row         a book row or a Queue group, with a key that survives a rebuild
//   data-book-title  the link in a book row that opens the book
//   data-opens-book  the part of a book row that opens the book when clicked
(function () {
  if (window.colophonFocusRow) return;
  const ROWS = '[data-book-list] [data-row]';
  const STEPS = ['j', 'k', 'ArrowUp', 'ArrowDown'];
  // NiceGUI sends the server no list shortcuts while one of these has focus.
  const TAKES_KEYS = 'input, select, button, textarea';
  const shown = (el) => el.getClientRects().length > 0;
  const rows = () => [...document.querySelectorAll(ROWS)].filter(shown);
  const controls = (row) => [...row.querySelectorAll('[tabindex="0"], button')].filter(shown);
  // Where focus last was in the list: {el, key, control, index}.
  let last = null;
  // What had focus when the user asked for a row, and the row they clicked if they clicked one. The
  // server's answer takes a moment, and by then they may be typing somewhere else.
  let asked = { from: null, row: null };

  function focus(el) {
    el.focus({ preventScroll: true });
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

  document.addEventListener('click', (e) => {
    const row = e.target.closest('[data-opens-book]') && e.target.closest(ROWS);
    if (row) asked = { from: document.activeElement, row };
  }, true);
  document.addEventListener('keydown', (e) => {
    if (!STEPS.includes(e.key) || e.target.matches(TAKES_KEYS)) return;
    asked = { from: document.activeElement, row: null };
  }, true);

  // The browser would also scroll the list for these; the server moves or selects instead.
  document.addEventListener('keydown', (e) => {
    if (e.target.matches('[data-book-title]') && ['ArrowUp', 'ArrowDown', ' '].includes(e.key)) {
      e.preventDefault();
    }
  });

  // The server moved to this book. It is not told about the focus this causes (see _build_row).
  window.colophonFocusRow = (key) => {
    const active = document.activeElement;
    if (document.querySelector('.q-dialog') || (active !== document.body && active !== asked.from)) return;
    const clicked = asked.row && asked.row.isConnected && asked.row.dataset.row === key;
    const row = clicked ? asked.row : rows().find((r) => r.dataset.row === key);
    const title = row && row.querySelector('[data-book-title]');
    if (!title) return;
    window.colophonMovingFocus = true;
    focus(title);
    window.colophonMovingFocus = false;
    asked.from = title;
  };

  // Call after a rebuild. Focus returns to the same control, or to the row now in its place,
  // which the server hears of, because the list shortcuts act on the book it knows about.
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
