// Escape closes a dialog when that cannot lose anything: no control in it has changed and no job is
// running. Otherwise Quasar's own handling of a persistent dialog applies, a small shake.
//
// The server marks what only it knows (see `hold_open` and `escape_presses` in ui/chrome.py):
//   data-hold     a job is running, or its results have not been applied
//   data-dismiss  the button to press instead of closing, when Close does more than close
(function () {
  if (window.__colophonDialogEscape) return;
  window.__colophonDialogEscape = true;

  const CONTROLS =
    'input, textarea, .q-select, [role=checkbox], [role=radio], [role=switch], [aria-pressed]';
  // dialog -> Map(control -> value when first seen). Controls stay in the map after a dialog moves to
  // its next step and removes them, so an edit made in an earlier step still counts.
  const seen = new WeakMap();
  let armed = null;

  function topDialog() {
    const open = [...document.querySelectorAll('.q-dialog')].filter((d) => d.querySelector('.q-dialog__inner'));
    return open[open.length - 1] || null;
  }

  function valueOf(el) {
    if (el.matches('input[type=file]')) return '';
    if (el.matches('input, textarea')) return el.value;
    if (el.matches('.q-select')) return el.textContent;
    return el.getAttribute('aria-checked') || el.getAttribute('aria-pressed');
  }

  function record() {
    const dialog = topDialog();
    if (!dialog) return;
    if (!seen.has(dialog)) seen.set(dialog, new Map());
    const values = seen.get(dialog);
    dialog.querySelectorAll(CONTROLS).forEach((el) => {
      if (!values.has(el)) values.set(el, valueOf(el));
    });
  }

  function changed(dialog) {
    return [...(seen.get(dialog) || [])].some(([el, value]) => valueOf(el) !== value);
  }

  function working(dialog) {
    return [...dialog.querySelectorAll('.q-spinner')].some((s) => !s.closest('.q-img'));
  }

  // These all reach the window before the control changes, so the value recorded is the original one.
  ['focusin', 'pointerdown', 'click', 'beforeinput', 'keydown'].forEach((type) =>
    window.addEventListener(type, record, true));

  // A list or menu that is open takes Escape for itself, and may be gone by keyup.
  window.addEventListener('keydown', (e) => {
    armed = e.key === 'Escape' && !e.isComposing && !document.querySelector('.q-menu') ? topDialog() : null;
  }, true);
  window.addEventListener('blur', () => { armed = null; });

  window.addEventListener('keyup', (e) => {
    if (e.key !== 'Escape') return;
    const dialog = armed;
    armed = null;
    if (!dialog || dialog !== topDialog()) return;
    if (dialog.querySelector('[data-hold]') || working(dialog)) return;
    const dismiss = dialog.querySelector('[data-dismiss]');
    if (!dismiss && changed(dialog)) return;
    e.stopImmediatePropagation();
    if (dismiss) dismiss.click();
    else dialog.dispatchEvent(new CustomEvent('colophon-dismiss'));
  }, true);
})();
