// A page small enough to run ui/assets/list_focus.js in Node: rows with a title and a button, a filter
// field, and a dialog. Reads the script's path and a scenario name, and prints what happened as JSON.
const fs = require('fs');
const [, , scriptPath, scenario] = process.argv;
const listeners = {};
const fire = (type, target, extra = {}) =>
  (listeners[type] || []).forEach((fn) => fn({ target, preventDefault() {}, ...extra }));
const told = []; // the titles whose focus the server hears about
const body = { name: 'body', closest: () => null, matches: () => false };
const document = {
  body, activeElement: body,
  addEventListener: (type, fn) => (listeners[type] = listeners[type] || []).push(fn),
  querySelectorAll: () => page.rows,
  querySelector: (sel) => (sel.includes('q-dialog') ? page.dialog : null),
};
const window = {};
const page = { rows: [], dialog: null };

function control(name, { row = null, title = false, field = false, dialog = null } = {}) {
  return {
    name, isConnected: true, getClientRects: () => [1], scrollIntoView() {},
    matches: (sel) => (title && sel.includes('data-book-title')) || (field && sel.includes('input')),
    closest: (sel) => (sel.includes('data-opens-book') ? (title ? this : null) : sel.includes('data-row') ? row
      : sel.includes('data-book-list') && row ? row : sel.includes('q-dialog') ? dialog : null),
    focus() {
      document.activeElement = this;
      fire('focusin', this);
      if (title && !window.colophonMovingFocus) told.push(name);
    },
  };
}
function row(key, label = key) {
  const made = { dataset: { row: key }, isConnected: true, getClientRects: () => [1], scrollIntoView() {} };
  made.title = control(`${label} title`, { row: made, title: true });
  made.button = control(`${label} button`, { row: made });
  made.matches = () => true;
  made.querySelector = () => made.title;
  made.querySelectorAll = () => [made.title, made.button];
  return made;
}
function rebuild(...rows) {
  page.rows.forEach((r) => { r.isConnected = r.title.isConnected = r.button.isConnected = false; });
  page.rows = rows;
  document.activeElement = body;
}
const press = (key) => fire('keydown', document.activeElement, { key });

new Function('window', 'document', fs.readFileSync(scriptPath, 'utf8'))(window, document);
page.rows = [row('a'), row('b'), row('c')];
const filter = control('filter', { field: true });
const scenarios = {
  'j moves focus quietly'() { press('j'); window.colophonFocusRow('a'); press('j'); window.colophonFocusRow('b'); },
  'two quick presses'() { press('j'); press('j'); window.colophonFocusRow('a'); window.colophonFocusRow('b'); },
  'the row is gone after a rebuild'() {
    page.rows[0].button.focus(); rebuild(row('b'), row('c')); window.colophonRestoreFocus();
  },
  'the row is still there after a rebuild'() {
    page.rows[1].button.focus(); rebuild(row('a'), row('b')); window.colophonRestoreFocus();
  },
  'the user moved to the filter before the reply'() { press('j'); filter.focus(); window.colophonFocusRow('a'); },
  'the user typed in the filter before the reply'() {
    press('j'); filter.focus(); press('b'); press('k'); window.colophonFocusRow('a');
  },
  'the user ticked a checkbox before the reply'() {
    press('j'); page.rows[2].button.focus(); fire('click', page.rows[2].button); window.colophonFocusRow('a');
  },
  'the user tabbed on before the reply'() {
    press('j'); window.colophonFocusRow('a'); press('j'); page.rows[0].button.focus(); window.colophonFocusRow('b');
  },
  'a dialog is open'() {
    page.dialog = {}; control('dialog', { dialog: page.dialog }).focus(); press('j'); window.colophonFocusRow('a');
  },
  'the second copy is clicked'() {
    page.rows = [row('a', 'first'), row('a', 'second')]; fire('click', page.rows[1].title); window.colophonFocusRow('a');
  },
};
scenarios[scenario]();
console.log(JSON.stringify({ focus: document.activeElement.name, told }));
