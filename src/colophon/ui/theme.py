"""Shared visual theme: brand colors, dark-mode handling, and global CSS.

Call `apply_theme()` once at the top of every page render so the palette and
base styles are present, `setup_dark_mode()` to honor the stored/system
preference, and `dark_mode_button()` to add the header toggle.
"""

from __future__ import annotations

from nicegui import app, ui

# Warm "Clay & paper": a terracotta accent on warm stone neutrals. Flat (no
# gradients or glows). All contrast-relevant colors are module constants so
# ui.colors(), the CSS, and tests/ui/test_contrast.py share one source (WCAG AA).
PRIMARY = "#b04e30"        # light accent: white-on-fill 5.28, on surface 5.03
POSITIVE = "#15803d"       # badge fill: white text 5.02
WARNING = "#b45309"        # badge fill: white text 5.02
INFO = "#0369a1"
NEGATIVE = "#dc2626"       # badge fill: white text 4.83
ACCENT_LIGHT = "#b04e30"
ACCENT_DARK = "#d6754f"    # as text on dark surface 5.00
MUTED_LIGHT = "#6c6256"    # 5.68
MUTED_DARK = "#b6ab9c"     # 7.13
BORDER_LIGHT = "#94876f"   # 3.36 vs light surface
BORDER_DARK = "#736a5a"    # 3.02 vs dark surface
SURFACE_LIGHT = "#fcf9f4"
SURFACE_DARK = "#262019"
PAGE_DARK = "#1c1916"
PAGE_LIGHT = "#f6f1ea"
# Outlined badges are coloured TEXT on the card surface, so they need text-contrast colours of their
# own: the fills above are tuned for white text on them, and read under 4.5:1 on the dark surface.
BADGE_TEXT_LIGHT = {
    "neutral": MUTED_LIGHT, "positive": "#136f35", "warning": "#9a4508", "negative": "#b91c1c",
    "info": "#075985",
}
BADGE_TEXT_DARK = {
    "neutral": MUTED_DARK, "positive": "#6cc287", "warning": "#e9a23b", "negative": "#f58a82",
    "info": "#6db9e8",
}

_LIGHT_VARS = {
    "col-radius": "12px",
    "colophon-accent": ACCENT_LIGHT,
    "colophon-sel": "rgba(176, 78, 48, .12)",
    "colophon-tag-bg": "rgba(176, 78, 48, .06)",  # quiet tonal fill for genre/tag chips (kept faint so accent text clears AA; the border carries the pill shape)
    "colophon-hover": "rgba(176, 78, 48, .06)",
    "colophon-zebra": "rgba(60, 50, 40, .035)",  # neutral row-stripe, subtler than hover
    "colophon-ring": "rgba(176, 78, 48, .45)",
    "colophon-line": "#e7ded2",
    "colophon-border": BORDER_LIGHT,
    "colophon-muted": MUTED_LIGHT,
    "colophon-surface": SURFACE_LIGHT,
    "colophon-page": PAGE_LIGHT,
    **{f"colophon-tone-{tone}": colour for tone, colour in BADGE_TEXT_LIGHT.items()},
}
_DARK_VARS = {
    # !important beats the inline --q-primary that ui.colors sets on <body>.
    "q-primary": f"{ACCENT_DARK} !important",
    "colophon-accent": ACCENT_DARK,
    "colophon-sel": "rgba(214, 117, 79, .18)",
    "colophon-tag-bg": "rgba(214, 117, 79, .06)",  # quiet tonal fill for genre/tag chips (kept faint so accent text clears AA; the border carries the pill shape)
    "colophon-hover": "rgba(214, 117, 79, .08)",
    "colophon-zebra": "rgba(255, 250, 244, .04)",  # neutral row-stripe, subtler than hover
    "colophon-ring": "rgba(214, 117, 79, .5)",
    "colophon-line": "#473f35",
    "colophon-border": BORDER_DARK,
    "colophon-muted": MUTED_DARK,
    "colophon-surface": SURFACE_DARK,
    "colophon-page": PAGE_DARK,
    **{f"colophon-tone-{tone}": colour for tone, colour in BADGE_TEXT_DARK.items()},
}


def _vars_block(selector: str, kv: dict[str, str]) -> str:
    lines = "\n".join(f"  --{name}: {value};" for name, value in kv.items())
    return f"{selector} {{\n{lines}\n}}\n"


_STATIC_CSS = """
@font-face {
  font-family: 'Spectral'; font-style: normal; font-weight: 600;
  font-display: swap; src: url('/assets/fonts/spectral-600.woff2') format('woff2');
}
@font-face {
  font-family: 'Spectral'; font-style: normal; font-weight: 700;
  font-display: swap; src: url('/assets/fonts/spectral-700.woff2') format('woff2');
}
/* Root font size scales gently with the viewport so the whole UI (all rem-based
   type, spacing, and icons) reads larger on big high-resolution screens instead of
   tiny. Floored at 16px so normal laptops/monitors are unchanged; only wide/high-res
   viewports scale up, and it's capped so it never gets oversized. */
html { font-size: clamp(16px, 0.29vw + 11.8px, 20px); }
body {
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica,
    Arial, sans-serif;
  background: var(--colophon-page);
  color: #2c271f;
}
body.body--dark { color: #ece4d8; }
/* Warm page surface in light mode (dark uses Quasar's dark_page). */
.q-page-container, .q-page { background: var(--colophon-page); }
.body--dark .q-page-container, .body--dark .q-page { background: #1c1916; }
/* Helper type classes consumed by the workspace. */
.colophon-book-title { font-family: 'Spectral', Georgia, 'Times New Roman', serif; }
.colophon-mono { font-family: ui-monospace, "SF Mono", Menlo, Consolas, monospace; }
/* Segmented toggle (Manage kind switcher): full-contrast unselected options, not the
   faint Quasar default. The active option keeps its accent fill + light text. */
.colophon-seg .q-btn:not(.q-btn--active) { color: #2c271f; }
.body--dark .colophon-seg .q-btn:not(.q-btn--active) { color: #ece4d8; }
/* One soft elevation for every card; 12px radius everywhere. */
.q-card {
  border-radius: var(--col-radius);
  background: var(--colophon-surface);
  box-shadow: 0 1px 2px rgba(24, 24, 27, .06), 0 1px 3px rgba(24, 24, 27, .05);
}
.body--dark .q-card { background: #262019; box-shadow: 0 1px 2px rgba(0, 0, 0, .45); }
/* Neutral, flat header/footer with a hairline rule (accent is reserved for
   actions, not the whole app bar). */
/* App-bar height scales with the viewport so the chrome (and the brand mark that
   fills it) doesn't read tiny on large high-resolution screens. Bounded so it stays
   sane on small and huge viewports. Everything that keys off the header height reads
   this one variable, so they can't drift. */
:root { --colophon-header-h: clamp(3.15rem, 0.9vw + 2.75rem, 4rem); }
.q-header {
  min-height: var(--colophon-header-h);
  box-shadow: none;
  background: var(--colophon-surface);
  color: #2c271f;
  border-bottom: 1px solid var(--colophon-line);
}
.body--dark .q-header {
  background: #262019;
  color: #ece4d8;
  border-bottom-color: var(--colophon-line);
}
.q-footer {
  background: var(--colophon-surface);
  color: #2c271f;
  border-top: 1px solid var(--colophon-line);
}
.body--dark .q-footer {
  background: #262019;
  color: #ece4d8;
  border-top-color: var(--colophon-line);
}
/* Rounded inputs and list rows to match the card radius scale. Outlined input
   boundaries use the AA control border (3:1), not the faint decorative hairline. */
.q-field--outlined .q-field__control { border-radius: 8px; }
.q-field--outlined .q-field__control:before { border-color: var(--colophon-border); }
.q-item { border-radius: 8px; }
/* Active-jobs indicator: the popover menu gets a comfortable minimum so progress bars
   and detail lines aren't cramped. */
.colophon-jobs-menu { min-width: 16rem; }
/* Pipeline stepper stages in the header: even padding, count badge sits inline with the label. */
.colophon-stage { padding-inline: 10px; }
.colophon-stage .q-badge { font-weight: 600; }
/* Row states: full warm tint for selection/hover, an inset ring for keyboard
   focus. No left-edge accent bar. */
.book-row-selected { background: var(--colophon-sel); }
.book-row:hover { background: var(--colophon-hover); }
.book-row-focused {
  background: var(--colophon-sel);
  box-shadow: inset 0 0 0 1px var(--colophon-ring);
}
/* The focus outline goes around the row, where it is easier to see than around a short title. */
.book-row:has(.colophon-book-title:focus-visible) {
  outline: 2px solid var(--colophon-accent); outline-offset: -2px;
}
.book-row .colophon-book-title:focus { outline: none; }
/* Zebra rows: a faint neutral stripe on even children so a wide row's leading control
   reads straight across to its name. Hover (terracotta) still shows on top. */
.colophon-zebra > *:nth-child(even) { background: var(--colophon-zebra); }
/* Let the title ellipsize instead of forcing the row wide: a flex child won't shrink
   below its content unless min-width is 0, and without this the right-pinned
   confidence/state badges get pushed off the (often narrow) list pane. */
.book-row .q-item__section--main,
.book-row .colophon-book-title,
.book-row .book-row-byline { min-width: 0; }
/* Line 1 wraps instead of squeezing: the title keeps a readable minimum and the badges drop to the
   next line when the pane is narrow. With no-wrap, an 862px window gave every title 0px while the
   confidence/state badges kept their full width. */
.book-row .book-row-line1 { flex-wrap: wrap; row-gap: 4px; }
.book-row .book-row-line1 > .colophon-book-title { flex: 1 1 8rem; min-width: min(8rem, 100%); }
/* The checkbox and cover sections take Quasar's avatar minimum (56px) plus 16px padding each, sized
   for a 40px avatar neither of them is. Sizing them to their content hands that width to the title. */
.book-row .q-item__section--avatar { min-width: 0; padding-right: 8px; }
/* A note is a sentence, and the end of it can be what decides ("read by Frank Muller"). */
.book-row .book-row-note { white-space: normal; overflow-wrap: anywhere; }
/* Buttons that answer the row's question go under its text, inside the row. */
.book-row-wrap { flex-wrap: wrap; }
.book-row-wrap > .q-item__section--main { flex-basis: 60%; }
.book-row-actions { flex: 1 0 100%; gap: 4px; padding-top: 4px; padding-left: 95px; }
.book-row-actions .q-btn { padding: 2px 8px; }
@media (max-width: 599px) { .book-row-actions { padding-left: 0; } }
/* A queue group header: one cause, not one book. Same rhythm as a book row, no card chrome; its
   opened rows sit flush like any other list rows. */
.colophon-queue-group .q-expansion-item__container > .q-item { min-height: 40px; padding: 4px 8px;
  align-items: center; gap: 8px; }
.colophon-queue-group .q-expansion-item__content,
.colophon-tree-folder .q-expansion-item__content { display: none; }
.colophon-queue-group .q-item__section--side { padding-left: 0; }
/* Quasar draws the line between two rows only when both are list items, which a group is not. */
.q-list--separator > * + .colophon-queue-group,
.q-list--separator > .colophon-queue-group + .q-item { border-top: 1px solid var(--colophon-line); }
/* The buttons line up under the label, and an opened group's rows are set in by the same amount. */
.colophon-queue-group .queue-group-actions { padding: 0 8px 8px 36px; gap: 4px; }
.colophon-queue-group .queue-group-actions .q-btn { padding: 2px 8px; }
.colophon-queue-group > .q-list { padding-left: 28px; }
/* The genre chip on line 3 gives way (ellipsis) before the duration and quality beside it do, but
   never to an empty box; the "+N" count keeps its width. */
.book-row .colophon-tag-chip { min-width: 3.5rem; flex-shrink: 1; overflow: hidden; }
.book-row .colophon-tag-more { min-width: 0; flex-shrink: 0; }
/* NiceGUI gives every row, column and card a 1rem gap on top of the q-gutter margins. In the two list
   panes that spent a third of the height on air, and pushed a row's warning icon to a second line. */
.book-row { padding: 4px 8px; }
.book-row .row { gap: 0; }
.colophon-pane-nav, .colophon-pane-mid { gap: 8px; }
.colophon-pane-mid .row { column-gap: 4px; }
.colophon-pane-nav .q-scrollarea__content, .colophon-pane-mid .q-scrollarea__content { padding: 0; }
.colophon-pane-nav .q-item { min-height: 32px; padding: 2px 8px; }
.colophon-pane-nav .q-item__section--avatar { min-width: 0; padding-right: 8px; }
.colophon-pane-mid .q-btn { padding-inline: 6px; }
.colophon-pane-mid .q-btn .on-left { margin-right: 6px; }
/* Under the width three panes need, show one at a time, chosen by the switcher (workspace._show_pane).
   Zooming a laptop to 200% lands here too, so the chrome also gives back height. */
.colophon-pane-switch { display: none; }
@media (max-width: 1023px) {
  .colophon-pane-switch { display: flex; gap: 4px; padding: 4px 8px 0; }
  .colophon-pane-switch .q-btn[aria-pressed="true"] { background: var(--colophon-sel); }
  .colophon-panes { padding: 8px; }
  .colophon-panes > .q-card, .colophon-panes > .colophon-resizer, .colophon-wide-only { display: none; }
  .colophon-panes.show-browse > .colophon-pane-nav,
  .colophon-panes.show-books > .colophon-pane-mid,
  .colophon-panes.show-details > .colophon-pane-detail { display: flex; flex: 1 1 0; width: auto; }
  .colophon-panes > .q-card { padding: 8px; }
  /* The switcher already names the pane. Kept for screen readers, which navigate by heading. */
  .colophon-panes .text-subtitle1[role="heading"] { position: absolute; width: 1px; height: 1px;
    overflow: hidden; clip-path: inset(50%); }
  .q-header { padding: 4px 8px; gap: 0 4px; }
  .q-header .row { gap: 0; }
  .q-header .q-btn { padding-inline: 8px; }
  .q-header > .text-h6 { font-size: 1rem; }
  .q-footer { padding-block: 0; }
}
.colophon-detail-aside { flex: 0 0 120px; }
@media (max-width: 599px) {
  /* All five page links fit a 320px window, which is also 1280px zoomed to 400%. */
  .q-header .colophon-tabs { margin-left: 0; }
  .q-header .colophon-tabs .q-btn { padding-inline: 4px; }
  /* The cover column beside the fields leaves them under 150px; put the fields below it. */
  .colophon-detail-body { flex-wrap: wrap; }
  .colophon-detail-body > .col { flex: 1 1 100%; }
  /* A small cover with its badges beside it, so the title and any warning show without scrolling. */
  .colophon-detail-aside { flex: 1 1 100%; flex-direction: row; }
  .colophon-detail-aside > .rounded { width: 48px !important; height: 72px !important; }
  .colophon-detail-aside > .rounded > .q-icon { font-size: 24px; }
}
/* Quasar paints tab panels white, a box of a second colour inside the warm card. */
.q-tab-panels { background: transparent; }
/* Keyboard users reach the book list without tabbing through every navigator entry. */
.colophon-skip { position: absolute; left: -9999px; z-index: 100; padding: 8px 12px;
  border-radius: 8px; background: var(--colophon-surface); color: var(--colophon-accent); }
.colophon-skip:focus { left: 8px; top: 8px; outline: 2px solid var(--colophon-accent); }
/* Pin every scroll area's content to its container width. Quasar's scroll content is absolutely
   positioned with width:auto, so it sizes to MAX-CONTENT: one long unbroken string -- a folder
   path, a filename -- inflates the whole box, every sibling section stretches to match, and the
   pane grows a horizontal scrollbar that pushes right-pinned controls out of sight. `ellipsis`
   does not prevent it: that clips the paint, not the intrinsic width. Every scroll area here is a
   vertical scroller, so this is the rule rather than a per-pane patch (it replaces one that fixed
   only the Books list). A pane that genuinely needs to scroll sideways must opt out explicitly. */
.q-scrollarea__content { width: 100%; }
/* Calmer scrollbars. */
::-webkit-scrollbar { width: 10px; height: 10px; }
::-webkit-scrollbar-thumb { background: rgba(120, 120, 128, .4); border-radius: 8px; }
::-webkit-scrollbar-thumb:hover { background: rgba(120, 120, 128, .6); }
/* Detail-pane structure: section captions, tool groups, sticky action bar. */
.colophon-seccap { font-size: 10px; letter-spacing: .07em; text-transform: uppercase;
  color: var(--colophon-accent); font-weight: 700; margin: 10px 0 4px; }
/* Detail-pane action groups: flat labeled clusters (caption + buttons) separated by
   space, NOT nested bordered boxes inside the panel (which read as cards-in-a-card).
   The caption + the gap carry the grouping. */
.colophon-toolgroups { display: flex; flex-wrap: wrap; align-items: flex-start;
  column-gap: 28px; row-gap: 2px; }
.colophon-toolgroup { display: flex; flex-direction: column; }
.colophon-toolgroup .colophon-seccap { margin-top: 2px; }
/* Empty / first-run states: calm, centered, and teaching — a muted icon, a bookish
   heading, a supporting line, and room for a call-to-action. */
.colophon-empty { text-align: center; }
.colophon-empty-icon { font-size: 2.4rem; color: var(--colophon-border); margin-bottom: 2px; }
.colophon-empty-head { font-family: 'Spectral', Georgia, 'Times New Roman', serif;
  font-size: 1.15rem; font-weight: 600; }
.colophon-empty-body { color: var(--colophon-muted); font-size: .85rem; line-height: 1.55;
  max-width: 26rem; text-wrap: pretty; }
/* Catalog list flows into responsive newspaper columns (top-to-bottom, so it still
   reads A->Z down each column) instead of one narrow column that wastes the width and
   scrolls forever. break-inside keeps a row whole across a column boundary. */
.colophon-catalog-list { column-width: 22rem; column-gap: 2.5rem; }
.colophon-catalog-list .q-item { break-inside: avoid; }
/* Polish: list captions (the author · series sub-line) ship at Quasar's 1.2
   line-height; 1.35 gives them room without loosening the dense rows much. */
.q-item__label--caption { line-height: 1.35; color: var(--colophon-muted); }
/* Confidence-signal badges get a little vertical inset so the text isn't flush. */
.colophon-signal.q-badge { padding: 2px 7px; }
/* Honor prefers-reduced-motion (a PRODUCT.md accessibility commitment): collapse
   motion so transitions/animations resolve instantly instead of animating. */
@media (prefers-reduced-motion: reduce) {
  *, *::before, *::after {
    animation-duration: .01ms !important;
    animation-iteration-count: 1 !important;
    transition-duration: .01ms !important;
    scroll-behavior: auto !important;
  }
}
.colophon-attention { border: 1px solid rgba(180, 83, 9, .38);
  border-radius: 8px; padding: 8px 10px; background: rgba(180, 83, 9, .06); }
.colophon-attention-item { display: flex; align-items: flex-start; gap: 8px; padding-block: 4px; }
.colophon-attention-item > .q-icon { flex: none; margin-top: 2px; }
.colophon-attention-item > .nicegui-column { flex: 1; min-width: 0; }
.colophon-attention-item + .colophon-attention-item { margin-top: 8px; padding-top: 12px;
  border-top: 1px solid var(--colophon-line); }
/* A fix can carry a whole title. It wraps as text beside its icon. */
.colophon-attention-item .q-btn { padding: 4px 8px; }
.colophon-attention-item .q-btn__content { flex-wrap: nowrap; text-align: left; }
/* Quasar gives the warning one dark text, which is hard to read on this fill. Its rule is
   `color: var(--q-dark) !important` in a cascade layer, which no rule here can override, so this
   changes the variable. */
.q-notification.bg-warning { --q-dark: #fff; }
/* The names to merge scroll by themselves, so a long selection keeps Merge and Cancel in reach. */
.colophon-merge-names { max-height: 10rem; overflow-y: auto; }
/* Manage: pairs of names that may be one. The buttons sit beside the names, or under them when narrow. */
.colophon-name-pairs { background: var(--colophon-surface); border: 1px solid var(--colophon-line);
  border-radius: 8px; padding: 12px 16px; }
.colophon-name-pair { display: flex; flex-wrap: wrap; align-items: center; gap: 4px 16px; padding-block: 8px; }
.colophon-name-pair + .colophon-name-pair { border-top: 1px solid var(--colophon-line); }
.colophon-name-pair .name-pair-text { flex: 1 1 16rem; min-width: 0; }
.colophon-name-pair .q-btn { padding: 4px 8px; }
/* NiceGUI's 1rem row gap on top of the gutter left a phone no room for the entry's name. */
.colophon-catalog-list .q-item__section--side .nicegui-row { gap: 0; }
.colophon-catalog-list .q-item__section--main { min-width: 0; overflow-wrap: anywhere; }
.colophon-catalog-list .q-item__section--avatar { min-width: 0; padding-right: 12px; }
/* In a narrow window the kinds scroll sideways and the buttons wrap under the filter. */
.colophon-kinds { max-width: 100%; overflow-x: auto; }
.colophon-catalog-filter { flex: 1 1 14rem; min-width: min(14rem, 100%); }
/* Files list (batch reorder). Two strengths of the SAME tonal wash, not two different
   devices: a filter match gets the faint tint, a selected row the stronger one, so
   "matches the filter" and "matched and chosen" read as one scale rather than as two
   unrelated signals. Deliberately not a coloured left-border — a side-stripe is a
   decorative accent masquerading as structure, and on a long non-contiguous match set
   it stripes most of the list. */
.colophon-file-match { background: var(--colophon-tag-bg); }
.colophon-file-selected { background: var(--colophon-sel); }
/* Primary save actions: a fixed toolbar above the detail scroll area (not inside it),
   so Save / Write tags / Mark ready stay visible however far the fields scroll. The
   hairline rule separates the toolbar from the scrolling content below. */
.colophon-actionbar { padding: 4px 0 10px; margin-bottom: 4px;
  border-bottom: 1px solid var(--colophon-line); }
/* Masked secret field (API tokens). Deliberately not a type=password input — Chrome ignores
   autocomplete=off on password fields and offers to save the token as a browser login credential.
   -webkit-text-security masks the value visually (Chromium, WebKit, and Firefox 118+ all honor it);
   the reveal toggle adds .colophon-secret-shown to un-mask on demand. */
.colophon-secret input { -webkit-text-security: disc; }
.colophon-secret.colophon-secret-shown input { -webkit-text-security: none; }
/* Page sub-header band: a recessive surface zone with a hairline rule, separating a
   page's controls + state-of-play from its body (the page -> surface -> line tonal
   rule). Shared across pages via chrome.page_toolbar. */
.colophon-toolbar { background: var(--colophon-surface); border-bottom: 1px solid var(--colophon-line);
  padding: 10px 16px; }
.body--dark .colophon-toolbar { background: #262019; }
/* Opt-in sticky toolbar (chrome.page_toolbar(sticky=True)): pins just below the fixed app bar so
   the controls stay reachable while the body scrolls. The offset must clear the app bar's rendered
   height (the brand mark plus its vertical padding, ~1.25rem taller than the bare header variable).
   Keying off --colophon-header-h keeps the two scaling together; a bare 50px let the bar tuck a
   couple dozen pixels under the taller header, clipping a pinned Save button. The toolbar's own
   opaque surface background keeps scrolled content from showing through. */
.colophon-toolbar-sticky { position: sticky; top: calc(var(--colophon-header-h) + 1.25rem); z-index: 10; }
/* Sticky footer band (chrome.page_footer): the mirror of the sticky toolbar, pinned to the
   bottom of the scroll area so page-level state stays in
   view without scrolling past a long body. Its own opaque surface keeps content from showing
   through, and a hairline top rule sets it off from the body. */
.colophon-footer { background: var(--colophon-surface); border-top: 1px solid var(--colophon-line);
  padding: 10px 16px; position: sticky; bottom: 0; z-index: 10;
  /* cancel NiceGUI's 1rem content padding-bottom so the band hugs the viewport edge */
  margin-bottom: -1rem; }
.body--dark .colophon-footer { background: #262019; }
/* Reading-column cap for form/prose pages: left-anchored (not centered), so the page
   frame stays identical to full-bleed pages while fields keep a scannable width. */
.colophon-measure-read { max-width: 768px; }
/* Cap wide explanatory tooltips so a multi-sentence hint wraps into a readable
   column instead of stretching across the viewport. */
.colophon-tip { max-width: 22rem; }
/* Quasar breaks a wrapped badge in the middle of a word. */
.colophon-chip.q-badge--multi-line { word-break: normal; overflow-wrap: anywhere; }
/* The panel a help button opens. */
.colophon-help { max-width: 24rem; line-height: 1.5; }
/* Quasar's tooltip grey puts its text at 4.41:1. */
.q-tooltip { background: #5f5a53; }
/* Header brand mark: the Colophon emblem, tone-swapped by theme (warm ink on the
   light paper header, warm paper on the dark header) so it reads on either surface. */
.colophon-brand { height: calc(var(--colophon-header-h) - 0.9rem); width: auto; display: inline-block; vertical-align: middle; }
.colophon-brand-dark { display: none; }
.body--dark .colophon-brand-light { display: none; }
.body--dark .colophon-brand-dark { display: inline-block; }
/* AA helpers (#105): warm muted text, muted outline chips, dark filled-button ink
   text (the dark accent fails white-on-fill), and a viewport cap on every dialog. */
.colophon-muted { color: var(--colophon-muted); }
/* A provenance chip ("Folder", "Inferred") says where a value came from; it is not a warning. An
   outline q-badge carries Quasar's `text-primary !important`, which NiceGUI puts in a cascade layer.
   For !important the EARLIEST layer wins and unlayered rules lose to every layer, so an unlayered
   override (even !important, even more specific) never applied and the chip rendered terracotta,
   reading as an alert that never cleared. `theme` is the first layer NiceGUI declares. */
@layer theme {
  .q-badge.colophon-chip { color: var(--colophon-muted) !important; }
  .q-badge.colophon-tone-neutral { color: var(--colophon-tone-neutral) !important; }
  .q-badge.colophon-tone-positive { color: var(--colophon-tone-positive) !important; }
  .q-badge.colophon-tone-warning { color: var(--colophon-tone-warning) !important; }
  .q-badge.colophon-tone-negative { color: var(--colophon-tone-negative) !important; }
  .q-badge.colophon-tone-info { color: var(--colophon-tone-info) !important; }
  .q-btn.colophon-tab { color: var(--colophon-muted) !important; }
  /* The palette colours are fills for white text. As text or icons they fail in dark mode. */
  .text-positive { color: var(--colophon-tone-positive) !important; }
  .text-warning { color: var(--colophon-tone-warning) !important; }
  .text-negative { color: var(--colophon-tone-negative) !important; }
  .text-info { color: var(--colophon-tone-info) !important; }
  /* Quasar marks keyboard focus with a faint tint only. The tint also stays after a click, where it
     lowers the contrast of a filled button's label, so an outline replaces it. */
  .q-btn:focus-visible, .q-checkbox:focus-visible, .q-radio:focus-visible, .q-toggle:focus-visible,
  .q-chip:focus-visible, .q-tab:focus-visible, .q-item:focus-visible, [role=button]:focus-visible,
  .q-scrollarea__container:focus-visible {
    outline: 2px solid var(--colophon-accent) !important; outline-offset: 2px !important; }
  /* Inside, where the space around them is clipped. */
  .q-tab:focus-visible, .q-item:focus-visible, .q-scrollarea__container:focus-visible {
    outline-offset: -2px !important; }
  .q-btn-group > .q-btn:focus-visible { outline-color: currentColor !important; outline-offset: -4px !important; }
  .q-uploader__header { background: transparent !important; color: var(--colophon-accent) !important; }
  body.desktop .q-btn:focus:not(:hover) > .q-focus-helper { opacity: 0 !important; }
  .colophon-pane-switch .q-btn { color: inherit !important; }
}
.colophon-chip { border-color: var(--colophon-border); }
/* The Tree view's focused folder (arrived from a queue group): a tonal band inside the toolbar,
   not a card (a card there would nest). */
.colophon-focus {
  border: 1px solid var(--colophon-border); border-radius: 8px;
  background: var(--colophon-tag-bg); padding: 8px 12px;
}
/* Genre/tag chips on book rows: a quiet outlined pill (muted text, faint terracotta border) so the
   metadata recedes under the title and clears AA on plain and selected rows alike, replacing
   NiceGUI's loud solid-primary default (dark text on full terracotta = 4.0:1). */
.colophon-tag-chip.q-chip {
  background: transparent;  /* any tint stacks on the selected row's and drops the text under 4.5:1 */
  color: var(--colophon-muted);
  border: 1px solid color-mix(in srgb, var(--colophon-accent) 30%, transparent);
  font-weight: 500;
  padding: 2px 9px;
  min-height: 0;
  max-width: 13rem;
}
.colophon-tag-chip.q-chip .q-chip__content { overflow: hidden; text-overflow: ellipsis; }
/* The "+N more" overflow pill recedes further: neutral tint, muted ink. */
.colophon-tag-more.q-chip {
  color: var(--colophon-muted);
  border-color: color-mix(in srgb, var(--colophon-muted) 28%, transparent);
}
.body--dark .q-btn.bg-primary, .body--dark .q-btn.bg-primary .q-btn__content {
  color: #1c1916 !important;  /* dark accent fails white-on-fill; beats Quasar .text-white */
}
/* Checkbox/radio/toggle text labels inherit the page's dark ink, so in dark mode
   they render dark-on-dark. Route them through the AA muted token. */
.body--dark .q-checkbox__label,
.body--dark .q-radio__label,
.body--dark .q-toggle__label { color: var(--colophon-muted); }
.q-dialog .q-card { max-width: calc(100vw - 2rem); }
/* Calm loading placeholders: tonal rows sized to real content, no shimmer.
   --colophon-line already flips between warm stone (light) and dark teak (dark). */
.colophon-skeleton-row {
  background: var(--colophon-line);
  border-radius: 6px;
  margin-bottom: 8px;
  opacity: 0.6;
}
"""

_CSS = _vars_block(":root", _LIGHT_VARS) + _vars_block(".body--dark", _DARK_VARS) + _STATIC_CSS


def apply_theme() -> None:
    """Set the brand palette and inject base CSS for the current page."""
    ui.colors(
        primary=PRIMARY,
        secondary="#8a7f70",
        accent=PRIMARY,
        positive=POSITIVE,
        negative=NEGATIVE,
        info=INFO,
        warning=WARNING,
        dark=SURFACE_DARK,        # elevated dark surface (cards, header)
        dark_page=PAGE_DARK,      # dark page background
    )
    ui.add_css(_CSS)


def preload_background_css(pref: str) -> str:
    """The `html` background rule that paints the page in the right theme color in
    the initial HTML, before the dark-mode class is applied on connect. Without it,
    every full-page navigation flashes the light background for an explicit-dark user
    (the dark class only arrives after the websocket connects). Styling `html`
    (Quasar styles `body`) means it shows only during the pre-hydration blank and
    never fights the hydrated theme. 'auto' uses the OS media query, like Quasar."""
    if pref == "dark":
        return f"html{{background:{PAGE_DARK}}}"
    if pref == "light":
        return f"html{{background:{PAGE_LIGHT}}}"
    return (
        f"html{{background:{PAGE_LIGHT}}}"
        f"@media(prefers-color-scheme:dark){{html{{background:{PAGE_DARK}}}}}"
    )


def preload_theme_background() -> None:
    """Inject the early page-background `<style>` into the document head. Call this in
    every page handler's *synchronous* prefix (before any `await`), so it lands in
    the initial HTML and the navigation paints in the right theme instead of flashing
    light until the dark-mode class arrives on connect."""
    pref = app.storage.general.get("dark_mode", "auto")
    ui.add_head_html(f"<style>{preload_background_css(pref)}</style>")


def setup_dark_mode() -> ui.dark_mode:
    """Apply the stored dark-mode preference, defaulting to the system setting.

    Returns the dark_mode control so a toggle can drive it."""
    pref = app.storage.general.get("dark_mode", "auto")
    dark = ui.dark_mode()
    if pref == "dark":
        dark.enable()
    elif pref == "light":
        dark.disable()
    else:
        # Follow the OS for the initial paint (Quasar 'auto'), then, once the
        # client is connected, pin the value to the matching explicit boolean.
        # This keeps the first render flash-free while ensuring later toggles are
        # explicit -> explicit (a clean repaint) rather than flipping out of
        # 'auto', which only restyles part of the page until the next navigation.
        dark.value = None

        async def _pin_to_system() -> None:
            try:
                is_dark = await ui.run_javascript(
                    "window.matchMedia('(prefers-color-scheme: dark)').matches"
                )
            except Exception:  # JS unavailable/timed out: stay on 'auto' (BLE001 intentional)
                return
            dark.value = bool(is_dark)

        ui.timer(0.1, _pin_to_system, once=True)
    return dark


def dark_mode_button(dark: ui.dark_mode) -> None:
    """A header button that toggles light/dark and persists the choice."""
    button = ui.button().props("flat round")

    def _sync() -> None:
        label = "Switch to light mode" if dark.value else "Switch to dark mode"
        button.props(f"icon={'light_mode' if dark.value else 'dark_mode'} aria-label=\"{label}\"")
        button.tooltip(label)

    def _toggle() -> None:
        going_dark = not bool(dark.value)
        dark.value = going_dark
        app.storage.general["dark_mode"] = "dark" if going_dark else "light"
        _sync()

    _sync()
    button.on_click(_toggle)
