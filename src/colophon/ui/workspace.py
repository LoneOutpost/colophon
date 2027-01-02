"""Workspace page: an application shell with a navigation drawer, a book list,
and a detail pane.

Built from Quasar/NiceGUI structural components (header, drawer, cards, lists)
rather than bare containers, so it reads as an application: elevated header,
bordered drawer, carded panels with separators and list items. Follows the
project polish rules: real icons (no emoji), a loading state on every async
action, no dead controls, and a consistent spacing scale.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Callable
from functools import partial
from pathlib import Path

from nicegui import app, background_tasks, ui

from colophon.controller import AppController, RerunResult
from colophon.core.attention import attention_items
from colophon.core.audio_quality import book_quality_summary, format_file_quality
from colophon.core.book_search import (
    FIELDS,
    Condition,
    book_matches,
    build_token,
    field_label,
    format_query,
    parse_query,
)
from colophon.core.chapters import file_boundary_chapters
from colophon.core.confidence_axioms import identity_ceiling
from colophon.core.detail_pane import DetailPane, Pane
from colophon.core.fields import EDITABLE_FIELDS, field_provenance, get_field
from colophon.core.filename_parser import compile_template
from colophon.core.graph_resolve import _name_key
from colophon.core.guidance import FOLDER_NAME_PHRASE, FixAction, finding_phrase
from colophon.core.models import BookState, BookUnit, FindingCode, Phase, PhaseState
from colophon.core.normalize import FIELD_NORMALIZERS, NORMALIZABLE_FIELDS
from colophon.core.perf import span
from colophon.core.state_labels import state_badge_tooltip, state_description
from colophon.core.tokens import PARSE_TOKENS, parse_field_for
from colophon.core.triage import (
    FACET_DEFAULTS,
    WEAK_ID_TRUST_TIERS,
    apply_facets,
    blocking_reason,
    confidence_bucket,
    has_blocking_error,
    sort_books,
    weak_identity_reason,
)
from colophon.core.view_state import snapshot_to_view, view_to_snapshot
from colophon.services.ingest import auto_scan_needs_confirmation
from colophon.ui import state_panel
from colophon.ui.attention import AttentionActions, render_items
from colophon.ui.chrome import (
    brand_mark,
    empty_state,
    heading,
    jobs_indicator,
    name_control,
    outline_badge,
)
from colophon.ui.dialogs import (
    attach_history_menu,
    bulk_remap_dialog,
    bulk_tag_dialog,
    busy,
    chapter_edit_dialog,
    compare_dialog,
    cover_dialog,
    match_dialog,
    modal,
    move_rename_dialog,
    notify_with_undo,
    persist_dialog,
    quick_match_dialog,
    remap_dialog,
    remove_from_library_dialog,
    scan_dialog,
    single_flight,
    tag_dialog,
)
from colophon.ui.filter_input import filter_input
from colophon.ui.graph_view import (
    combine_folder_dialog,
    folder_tree_url,
    nodes_url_for_book,
    reclassify_folder_dialog,
)
from colophon.ui.repeat_notes import repeat_notes
from colophon.ui.skeleton import skeleton_rows
from colophon.ui.state_panel import _PHASE_ICONS, _PHASE_LABELS
from colophon.ui.tabs import app_tabs
from colophon.ui.theme import dark_mode_button

logger = logging.getLogger(__name__)

_auto_scan_attempted = False  # once-per-process guard for the lazy scan-if-empty auto-scan

# Sentinel marking a bulk-edit field whose selected books hold differing values.
_MIXED = object()

_TOKEN_RE = re.compile(r"\$(\w+)")


def _placeholder_fields(template: str) -> list[str]:
    """Parse field names a $Token template can produce, in order, no dupes or $Skip."""
    seen: list[str] = []
    for name in _TOKEN_RE.findall(template):
        field = parse_field_for(name)
        if field and field not in seen:
            seen.append(field)
    return seen


def _move_focus(ids: list[str], current: str | None, delta: int) -> str | None:
    """The next focused id when moving by `delta` (+1 down, -1 up) through `ids`.

    From no focus (or a stale id no longer present), Down lands on the first row
    and Up on the last. Movement clamps at the ends (no wrap). Returns None only
    when there is nothing to focus."""
    if not ids:
        return None
    if current is None or current not in ids:
        return ids[0] if delta > 0 else ids[-1]
    index = max(0, min(len(ids) - 1, ids.index(current) + delta))
    return ids[index]


# Short state label + outline tone (see theme.BADGE_TEXT_LIGHT) for the per-row state badge.
_PAGE = 50  # book rows rendered per chunk; ~a viewport, the rest fill in on scroll
_KEEP_ROWS = 300  # most book rows redrawn after an action; each takes about 4 ms of the event loop
_NAV_PAGE = 80  # navigator entity rows (author/series/franchise) rendered per chunk
_FILES_PAGE = 50  # Details-pane file rows rendered per "Show more"; each row is ~25 elements
# Queue group kind -> (icon, Quasar color) for its header in the Queue scope.
_QUEUE_ICON: dict[str, tuple[str, str]] = {
    "blocked": ("error", "negative"),
    "unsure": ("help_outline", "warning"),
    "finding": ("warning_amber", "warning"),
    "weak": ("trending_down", "warning"),
    "copies": ("content_copy", "warning"),
    "parts": ("call_split", "warning"),
}
_STATE_BADGE: dict[BookState, tuple[str, str]] = {
    BookState.DETECTED: ("Detected", "neutral"),
    BookState.IDENTIFIED: ("Identified", "neutral"),
    BookState.NEEDS_REVIEW: ("Unsure", "warning"),
    BookState.READY: ("Ready", "positive"),
    BookState.ENCODING: ("Encoding", "info"),
    BookState.ENCODED: ("Encoded", "info"),
    BookState.ORGANIZED: ("Organized", "info"),
    BookState.FAILED: ("Failed", "negative"),
    BookState.SKIPPED: ("Skipped", "neutral"),
}

# The State facet filter's options — one per BookState, in lifecycle order. Kept exhaustive: a
# missing state silently hides those books from the filter (Encoded/Organized/Skipped were absent).
# A test pins this to the full BookState enum so it can't drift again.
_STATE_FILTER_OPTIONS: dict[str, str] = {
    BookState.DETECTED.value: "Detected",
    BookState.IDENTIFIED.value: "Identified",
    BookState.NEEDS_REVIEW.value: "Unsure",
    BookState.READY.value: "Ready",
    BookState.ENCODING.value: "Encoding",
    BookState.ENCODED.value: "Encoded",
    BookState.ORGANIZED.value: "Organized",
    BookState.FAILED.value: "Failed",
    BookState.SKIPPED.value: "Skipped",
}

# The Library panes, as the narrow-window switcher names them.
_PANES = {"browse": "Browse", "books": "Books", "details": "Details"}

# Books-list sort orders, in menu order.
_SORT_OPTIONS = {"title": "Title A-Z", "conf_asc": "Worst first", "conf_desc": "Best first"}

# Status-bar state badges: (BookState value, short label, color). Shown only when count > 0.
_STATUS_BADGES = [
    ("detected", "Detected", "grey-7"),
    ("identified", "Identified", "grey-7"),
    ("needs_review", "Unsure", "warning"),
    ("ready", "Ready", "positive"),
    ("organized", "Organized", "info"),
    ("failed", "Failed", "negative"),
]


def _fmt_duration(seconds: float) -> str:
    """Format a file length as hours and minutes, e.g. '1h 2m' or '47m'."""
    minutes = round(seconds / 60)
    hours, mins = divmod(minutes, 60)
    return f"{hours}h {mins}m" if hours else f"{mins}m"



def _confidence_color(value: float) -> str:
    if value >= 75:
        return "positive"
    if value >= 40:
        return "warning"
    return "negative"


def identity_badge(book: BookUnit) -> tuple[str, str, str]:
    """The book's featured confidence as (label, colour, tooltip): its identity score, labelled with
    the ceiling its class of evidence can reach (70 from the library's own labelling, 95 with a
    source match, 100 once confirmed), because a bare number compares different scales.

    Identity is featured before AND after a match. It already counts the match as evidence, so it
    only rises when a source agrees; the provider's own match score measures something else (how
    closely one returned record fits) and lives in the State tab. The colour is `confidence_bucket`,
    shared with the Confidence facet and the sort.
    """
    score, ceiling = book.identity_confidence, identity_ceiling(book) * 100
    colour = _BAND_COLOUR[confidence_bucket(book)]
    of = f"{score:.0f} of a possible {ceiling:.0f}"
    if book.manually_confirmed:
        verdict = f"{of}: you confirmed this book."
    elif score >= ceiling:
        verdict = (f"{of}: as far as this evidence goes. "
                   "Match it against a source, or mark it ready, to settle it further.")
    elif colour == "positive":
        verdict = f"{of}: well backed, and a source match agrees."
    elif colour == "warning":
        verdict = f"{of}: some of the evidence is missing or disagrees."
    else:
        verdict = f"{of}: little of this identity is backed up."
    # Tight separator: the badge sits beside the title in the dense list, and every character it
    # takes is one the title loses to an ellipsis. The title is what the row exists to show.
    return (f"{score:.0f}/{ceiling:.0f}", colour,
            "How well the evidence (your folders, file tags, and any source match) supports this "
            f"book's identity. {verdict}")


_BAND_COLOUR = {"high": "positive", "mid": "warning", "low": "negative"}


def _state_badge(book: BookUnit) -> None:
    """Render the per-book state badge. The tooltip always explains the state, and appends
    the specific review reasons when the book is uncertain."""
    label, tone = _STATE_BADGE.get(book.state, (book.state.value, "neutral"))
    outline_badge(label, tone).tooltip(state_badge_tooltip(book))


_CHIP_FIELDS = ("genre", "tag")


def book_haystack(book: BookUnit) -> str:
    """Lowercased searchable text for a book: title, authors, narrators, series,
    genres, tags, publisher, and language. Used by the Books list free-text filter
    (and the Manage tab's 'show books' jump)."""
    return " ".join(
        filter(None, [
            book.title or "",
            "; ".join(book.authors),
            "; ".join(book.narrators),
            "; ".join(s.name for s in book.series),
            "; ".join(book.genres),
            "; ".join(book.tags),
            book.publisher or "",
            book.language or "",
        ])
    ).lower()


def _editor_text(widget) -> str:
    """Read an editor widget's value as a '; '-joined string. Chip selects hold a
    list of values; text inputs hold a plain string."""
    value = widget.value
    if isinstance(value, list):
        return "; ".join(x.strip() for x in value if x and x.strip())
    return value or ""


def _cover_src(book: BookUnit, *, thumb: bool = False) -> str | None:
    """The cover-serving URL for a book, or None when it has no cover. The
    `?v=` cache-buster refreshes the image whenever the book changes; `thumb`
    requests the small downscaled cover for the list/navigator rows."""
    if book.cover_path or book.cover_url:
        size = "&size=thumb" if thumb else ""
        return f"/cover/{book.id}?v={int(book.updated_at.timestamp())}{size}"
    return None


def _render_cover(
    book: BookUnit, *, width: int, height: int, icon: str = "", thumb: bool = False
) -> None:
    """Render a book's cover at its natural aspect ratio: the width is fixed and the
    height follows the image, so portrait (book) and square covers both show
    uncropped. `height` sizes the neutral placeholder box shown when there is no
    cover (kept book-shaped). `thumb` serves the small cover (list/navigator rows)."""
    src = _cover_src(book, thumb=thumb)
    if src:
        # Hidden from screen readers: the title beside it says which book this is.
        ui.image(src).props("aria-hidden=true").classes("rounded").style(f"width:{width}px;height:auto")
    else:
        with ui.element("div").classes("flex items-center justify-center rounded").style(
            f"width:{width}px;height:{height}px;background:rgba(120,120,128,.15)"
        ):
            ui.icon("menu_book", color="grey-6").classes(icon)


def _mixed_quality(book: BookUnit) -> str | None:
    """What differs between the book's files, for the audio quality list."""
    return next((f.detail for f in book.findings if f.code is FindingCode.MIXED_QUALITY), None)


def render_workspace(controller: AppController, dark: ui.dark_mode, initial_filter: str = "",
                     open_book_id: str = "") -> None:
    # Theme + dark-mode are applied by the page handler *before* it awaits the client
    # (so they ship in the initial HTML and the page doesn't flash the light theme);
    # `dark` is passed in for the header toggle rather than created here.
    # Make the content area fill exactly between the fixed header and footer so the
    # three-pane workspace never spills into a page-level scroll (each pane scrolls
    # internally). Flex-fill the Quasar page instead of a fragile fixed height.
    ui.query(".nicegui-content").classes("!p-0").style("flex: 1; min-height: 0")
    ui.query(".q-page").classes("column")
    # Draggable dividers between the three panes. The nav and middle widths are
    # driven by CSS custom properties on :root so NiceGUI's Vue style bindings never
    # clobber them (direct element-style mutation does not survive a re-render). The
    # detail pane keeps flex:1 and absorbs the rest. Widths persist per browser in
    # localStorage; window.colophonResetColumns() (Reset columns button) clears them.
    ui.add_head_html(
        "<style>"
        ".colophon-pane-nav{flex:0 0 var(--colophon-nav-w,260px);"
        "width:var(--colophon-nav-w,260px);min-width:0}"
        ".colophon-pane-mid{flex:0 0 var(--colophon-mid-w,460px);"
        "width:var(--colophon-mid-w,460px);min-width:0}"
        ".colophon-resizer{flex:0 0 9px;cursor:col-resize;align-self:stretch;"
        "display:flex;align-items:center;justify-content:center;touch-action:none}"
        ".colophon-resizer::after{content:'';width:1px;height:32px;border-radius:1px;"
        "background:rgba(120,120,128,.35);transition:background .15s}"
        ".colophon-resizer:hover::after{width:2px}"
        ".colophon-resizer:hover::after{background:var(--q-primary)}"
        "</style>"
    )
    # Run via run_javascript (not a <script> in add_head_html): on the async index
    # page the head HTML is injected after load, and browsers do not execute script
    # tags inserted that way. The IIFE guards against re-running on reconnect.
    ui.run_javascript(
        "(function(){"
        "if(window.__colophonResizerReady)return;window.__colophonResizerReady=true;"
        "var MIN={nav:200,mid:340},MAX={nav:460,mid:Infinity},DET_MIN=380,GAP=18;"
        "var VAR={nav:'--colophon-nav-w',mid:'--colophon-mid-w'},DEF={nav:260,mid:460};"
        "var KEY={nav:'colophon.navW',mid:'colophon.midW'};"
        "function setW(key,px){document.documentElement.style.setProperty(VAR[key],px+'px');}"
        "function getW(k){var v=parseInt(getComputedStyle(document.documentElement)"
        ".getPropertyValue(VAR[k]),10);return isNaN(v)?DEF[k]:v;}"
        # Clamp both panes to their range, then to a window budget so the detail pane never
        # drops below DET_MIN (shrink the middle first, then the nav). Runs on load + resize,
        # so an over-wide persisted width is reined in on a smaller screen instead of squashing.
        "function fit(){var W=window.innerWidth;"
        "var nav=Math.max(MIN.nav,Math.min(MAX.nav,getW('nav')));"
        "var mid=Math.max(MIN.mid,Math.min(MAX.mid,getW('mid')));"
        "var over=(nav+mid+GAP+DET_MIN)-W;"
        "if(over>0){var m=Math.max(MIN.mid,mid-over);over-=(mid-m);mid=m;}"
        "if(over>0){nav=Math.max(MIN.nav,nav-over);}"
        "setW('nav',nav);setW('mid',mid);}"
        "['nav','mid'].forEach(function(k){"
        "var v=localStorage.getItem(KEY[k]);if(v)setW(k,parseInt(v,10));});"
        "fit();window.addEventListener('resize',fit);"
        "var drag=null;"
        "document.addEventListener('pointerdown',function(e){"
        "var h=e.target.closest&&e.target.closest('.colophon-resizer');if(!h)return;"
        "var pane=h.previousElementSibling;if(!pane)return;"
        "var key=pane.classList.contains('colophon-pane-nav')?'nav':'mid';"
        "drag={key:key,startX:e.clientX,startW:pane.getBoundingClientRect().width};"
        "document.body.style.userSelect='none';e.preventDefault();});"
        "document.addEventListener('pointermove',function(e){"
        "if(!drag)return;var w=drag.startW+(e.clientX-drag.startX);"
        "w=Math.round(Math.max(MIN[drag.key],Math.min(MAX[drag.key],w)));"
        "setW(drag.key,w);fit();drag.last=getW(drag.key);});"
        "document.addEventListener('pointerup',function(){"
        "if(!drag)return;if(drag.last)localStorage.setItem(KEY[drag.key],drag.last);"
        "drag=null;document.body.style.userSelect='';});"
        "window.colophonResetColumns=function(){"
        "['nav','mid'].forEach(function(k){"
        "localStorage.removeItem(KEY[k]);"
        "document.documentElement.style.removeProperty(VAR[k]);});fit();};"
        "})();"
    )
    selected_ids: set[str] = set()
    # The one place that decides what the Details column shows. Reads `selected_ids` live; every
    # site below asks it rather than re-deriving the rule (see core/detail_pane.py).
    detail_pane = DetailPane(selected_ids)
    # Which of the open book's files are checked in the Files list, for the batch
    # top/bottom reorder. A sibling of `selected_ids`, held here in the same enclosing
    # closure so it survives `show_detail`'s rebuild — but unlike `selected_ids` it is
    # purely transient: it is never persisted and is dropped the moment the detail pane
    # switches to a different book (see the reset in `show_detail`).
    file_selection: dict[str, object] = {
        "book_id": None, "paths": set(), "filter": "", "last_clicked": None,
    }
    # `scope` is the author/series/all/queue selection; `folder_filter` is an
    # orthogonal, persistent constraint set by browsing a folder. Both the Books
    # list and the navigator (author/series list) respect the folder filter, and
    # a scope selection refines within it.
    scope: dict[str, object] = {"kind": "all", "key": None}
    folder_filter: dict[str, object] = {"path": None}
    book_filter: dict[str, str] = {"text": initial_filter or ""}
    # Which pane a narrow window shows, with the elements that reflect it (filled in by the shell).
    narrow: dict = {"pane": "books", "row": None, "buttons": {}}
    editor_state: dict[str, object] = {
        "book_id": None, "is_dirty": None, "save_pending": None, "save": None, "write": None,
        "inputs": None, "unsaved": None,
    }

    # The page's client, captured while the page is built. ui.run_javascript resolves the client
    # through the current slot, which is the clicked element's: a handler that repaints the pane
    # holding its own button (the navigator's Select all) deletes that slot mid-handler, and the
    # call raised, leaving the selection made but the bulk editor never opened.
    page_client = ui.context.client

    def _set_dirty(value: bool) -> None:
        """Mirror the editor's unsaved-changes state into the browser so the
        beforeunload guard (see the keyboard/unload block) can warn on navigation."""
        page_client.run_javascript(f"window.__colophon_dirty = {'true' if value else 'false'}")

    def _clear_editor_state() -> None:
        editor_state.update(
            book_id=None, is_dirty=None, save_pending=None, save=None, write=None,
            inputs=None, unsaved=None,
        )
        _set_dirty(False)
        _persist_view()

    def _guard_nav(target_book_id, then) -> bool:
        """If a different dirty detail is open, prompt and return True (handled);
        else return False so the caller proceeds."""
        is_dirty = editor_state["is_dirty"]
        if is_dirty is None or not is_dirty() or editor_state["book_id"] == target_book_id:
            return False
        with modal("Unsaved changes") as d, ui.card().classes("w-96"):
            ui.label("Unsaved changes").classes("text-subtitle1")
            ui.label("This book has unsaved edits.").classes("text-caption colophon-muted")
            with ui.row().classes("w-full justify-end q-gutter-sm q-mt-sm"):
                ui.button("Cancel", on_click=d.close).props("flat")
                ui.button(
                    "Discard", on_click=lambda: (d.close(), _clear_editor_state(), then())
                ).props("flat color=negative")

                async def _save_and() -> None:
                    save_pending = editor_state["save_pending"]
                    if save_pending is not None:
                        await save_pending()
                    d.close()
                    then()

                ui.button("Save and continue", icon="save", on_click=_save_and)
        d.open()
        return True

    # Keyboard navigation: the focused book row and the live row elements + a
    # registry of widgets the shortcuts drive (the filter input).
    focus: dict[str, str | None] = {"id": None}
    # A book can show more than once (the Queue lists it under each of its causes), so every copy
    # of a row and of its checkbox is kept: focus tints them all and a toggle updates them all.
    row_elements: dict[str, list[ui.item]] = {}
    row_checks: dict[str, list[ui.checkbox]] = {}
    refs: dict[str, object] = {"filter": None}
    view: dict[str, object] = {
        "multiselect": False, "group_by": "author",
    }
    _list_view: dict[str, object] = {"books": [], "rendered": 0, "sig": None}
    _list_el: dict[str, object] = {"el": None}      # the ui.list() holding rows
    # Navigator entity rows are windowed the same way the book list is: a slice is
    # rendered up front and the rest fill in on scroll. `pending` holds one zero-arg
    # render closure per entity; `el` is the ui.list() they render into.
    _nav_view: dict[str, object] = {"pending": [], "rendered": 0, "el": None}
    _list_footer: dict[str, object] = {"el": None}  # the "Showing X of Y" caption
    # The Queue scope windows its entries (one per cause group) the same way; `pending` holds one
    # zero-arg render closure per group. `entries` is what has rendered, in display order (for
    # keyboard focus). `open` holds the keys of groups the user opened and `sig` the scope and
    # filters they were opened under, so an action's repaint keeps them open and in place.
    _queue_view: dict[str, object] = {
        "pending": [], "rendered": 0, "entries": [], "open": set(), "sig": None,
    }
    list_scroll = None                              # assigned at the layout site
    detail_scroll = None                            # the detail pane's scroll area (layout site)
    # The detail pane's tab and scroll offset persist across book navigation so cycling
    # books (arrow keys or clicking) stays on the same tab and, on At a Glance, holds the
    # scroll position instead of snapping back to Details at the top.
    _detail_view = {"tab": "details", "scroll": 0.0}
    # How far the Files list is expanded, and for which book. Every file action rebuilds the pane
    # through show_detail, so without this an action on row 120 would snap the list back to one
    # page; opening a different book starts over at one page.
    _files_view: dict[str, object] = {
        "book_id": None, "shown": _FILES_PAGE, "siblings_shown": _FILES_PAGE,
        "chapters_shown": _FILES_PAGE,
    }

    _VIEW_KEY = "workspace_view"

    def _tab_storage():
        """app.storage.tab, or None when the client is not connected (e.g. a
        reconnect race or a background callback). View persistence is best-effort:
        a transient no-connection must never raise and 500 the page."""
        try:
            return app.storage.tab
        except RuntimeError:
            return None

    def _persist_view() -> None:
        store = _tab_storage()
        if store is None:
            return
        store[_VIEW_KEY] = view_to_snapshot(
            scope=scope, folder_filter=folder_filter, view=view,
            filter_text=book_filter["text"], selected_ids=selected_ids,
            open_book_id=editor_state["book_id"],
        )

    _tab = _tab_storage()
    _restored = snapshot_to_view(
        _tab.get(_VIEW_KEY) if _tab is not None else None,
        known_book_ids={b.id for b in controller.books_all()},
        known_authors=set(controller.known_authors()),
        known_series=set(controller.known_series()),
    )
    scope.update(_restored.scope)
    folder_filter["path"] = _restored.folder_filter_path
    view.update(_restored.view)
    if not initial_filter:  # an explicit ?filter= query wins over the snapshot
        book_filter["text"] = _restored.filter_text
    selected_ids.update(_restored.selected_ids)

    view["facets"] = dict(FACET_DEFAULTS)
    view["sort"] = "title"

    def _selected_books() -> list:
        # Batched, cache-backed: show_bulk runs this on every selection change, and one query +
        # JSON parse per id costs ~0.5 ms a book — seconds of blocked loop on a full selection.
        return controller.books_by_ids(selected_ids)

    def _in_folder(book) -> bool:
        """True when `book` is within the active folder filter (or none is set)."""
        path = folder_filter["path"]
        if not path:
            return True
        folder = Path(str(path))
        return book.source_folder == folder or folder in book.source_folder.parents

    def _books_for_scope() -> list:
        tree = controller.library_tree()
        kind, key = scope["kind"], scope["key"]
        if kind == "queue":
            # A book can sit in more than one group (a finding and a weak match); list it once.
            seen: dict[str, object] = {}
            for g in controller.review_queue(list(tree.all_books)).groups:
                for b in g.books:
                    seen.setdefault(b.id, b)
            books = list(seen.values())
        elif kind == "check_matches":
            books = controller.books_to_check_matches(list(tree.all_books))
        elif kind == "check_quality":
            books = controller.books_to_check_quality(list(tree.all_books))
        elif kind == "check_edition":
            books = controller.books_to_check_edition(list(tree.all_books))
        elif kind == "author":
            node = next((a for a in tree.authors if a.name == key), None)
            # dedup by id: a book in two of this author's series is filed under each
            books = list({b.id: b for s in node.series for b in s.books}.values()) + node.standalone if node else []
        elif kind == "series" and key:
            books = [b for s in tree.series if s.name == key for b in s.books]
        elif kind == "franchise" and key:
            books = [b for f in tree.franchises if f.name == key for b in f.books]
        elif kind == "phase" and key:
            books = controller.books_with_phase(Phase(key), PhaseState.FRESH)
        else:  # "all"
            books = list(tree.all_books)
        # The folder filter applies on top of every scope selection.
        return [b for b in books if _in_folder(b)]

    def _matches_filter(book, conditions: list[Condition]) -> bool:
        if not conditions:
            return True
        filename = controller.book_filename(book)
        any_haystack = f"{book_haystack(book)} {filename.lower()}"
        return book_matches(book, conditions, filename=filename, any_haystack=any_haystack)

    def _scoped_books() -> list:
        """Scope ∧ folder ∧ text — the candidate set before facets/sort."""
        books = _books_for_scope()
        conditions = parse_query(book_filter["text"])
        if conditions:
            books = [b for b in books if _matches_filter(b, conditions)]
        return books

    def _visible_books() -> list:
        """Scope ∧ folder ∧ text, then the active facets and the chosen sort. Check matches keeps
        the controller's worst-fit-first order: that order is the point of the lane."""
        books = apply_facets(_scoped_books(), view["facets"])
        return books if scope["kind"] == "check_matches" else sort_books(books, view["sort"])

    def _queue_candidates() -> list:
        """The books the Queue and Check matches are computed over: the library narrowed by the
        folder filter, the text filter and the facets. The navigator counts and the Queue pane both
        use it, so their numbers agree."""
        conditions = parse_query(book_filter["text"])
        books = [b for b in controller.library_tree().all_books
                 if _in_folder(b) and _matches_filter(b, conditions)]
        return apply_facets(books, view["facets"])

    def _list_signature() -> tuple[str, ...]:
        """Which list is on screen: its scope and filters. Only an author, series or phase has a key."""
        return (str(scope["kind"]), str(scope["key"]), str(folder_filter["path"]),
                book_filter["text"], repr(view["facets"]))

    def _filters_active() -> bool:
        return bool(book_filter["text"].strip() or folder_filter["path"]
                    or any(view["facets"].values()))

    # --- attention pane (findings + guided actions) ---
    def _acknowledge(b, key: str) -> None:
        """Dismiss one finding and repaint every pane that shows it: the detail (the finding
        itself), the row (its warning icon), the navigator (Queue) and the status bar.
        The Details and At a Glance buttons each repainted a different subset, so the dismissed
        finding stayed on screen until a refresh."""
        controller.acknowledge_finding(b, key)
        ui.notify("Dismissed", type="info")
        repaint(nav=True, list=True, status=True, detail_book_id=b.id)

    async def _use_suggested(b, item, button) -> None:
        """Fix a conflict finding with the folder's value: a manual, undoable edit of its field that
        also settles the finding. Repaints what `_acknowledge` does, on the id the edit left it at.
        The edit re-derives the book's folder, so it runs off the event loop behind a busy button."""
        with busy(button):
            try:
                updated = await asyncio.to_thread(controller.apply_finding_suggestion, b, item.key)
            except ValueError:
                ui.notify("This conflict has no folder value to apply any more", type="warning")
                return
        field = "author" if item.field == "authors" else item.field
        message = f'Set {field} to "{item.suggested}".'
        if item.source and "tag" in item.source:
            # The file still carries the tag the finding complained about until tags are written.
            message += " Write tags to update the file."
        ui.notify(message, type="positive")
        repaint(nav=True, list=True, status=True, detail_book_id=updated.id)

    async def _accept_folder_name(button, name: str, run, follow: BookUnit | None) -> None:
        """Make an author folder take its own name as author (`run` does it). Every book under it
        re-derives, so this runs off the event loop behind a busy button, and the detail pane
        follows `follow`, the book it showed, to the id the re-derive left it at."""
        with busy(button):
            try:
                await asyncio.to_thread(run)
            except ValueError:
                ui.notify("This book is no longer under an author folder", type="warning")
                return
            target = None
            if follow is not None:
                target = await asyncio.to_thread(controller.resolve_detail_target, follow)
                target = target or follow.id
        ui.notify(f'Set the folder "{name}" as the author for its books.', type="positive")
        repaint(nav=True, list=True, status=True, detail_book_id=target)

    async def _use_folder_name(b, item, button) -> None:
        """The Attention fix for a folder-name conflict: the author folder above `b` takes its name."""
        await _accept_folder_name(
            button, item.suggested, lambda: controller.accept_folder_name_for(b), b)

    def _delete_book_from_disk_flow(b) -> None:
        """Delete a book's audio files (and its folder if no audio remains) from disk — the shared
        flow for the detail-pane 'Delete from disk' button and the Attention pane's corrupt-book
        action. Runs off the event loop; refreshes/repaints on completion."""
        from colophon.ui.dialogs import confirm_delete_from_disk_dialog

        file_count = len(b.source_files)
        folder_kept = controller.folder_kept_after_book_delete(b)

        async def _run() -> None:
            result = await asyncio.to_thread(controller.delete_book_from_disk, b)
            if result.errors:
                ui.notify("; ".join(result.errors), type="warning")
            if result.book_removed:
                ui.notify("Deleted and removed the folder" if result.folder_removed
                          else "Deleted; folder kept (audio remains)")
                refresh_list()
                _clear_selection()
            else:
                show_detail(b.id)  # partial failure: refresh the trimmed book

        confirm_delete_from_disk_dialog(
            book_title=b.title or Path(b.source_folder).name,
            file_count=file_count, folder_kept=folder_kept, on_confirm=_run,
        )

    def _delete_book_items(book) -> None:
        """Attention-pane delete: a missing book is removed from the library (its files are already
        gone); a book with corrupt files is deleted from disk (the whole book and its folder)."""
        if book.missing:
            from colophon.ui.dialogs import confirm_delete_dialog

            async def _run() -> None:
                await asyncio.to_thread(controller.remove_missing, book)
                ui.notify("Removed", type="info")
                refresh_list()
                _clear_selection()

            confirm_delete_dialog([], book_removed=True, on_confirm=_run)
        else:
            _delete_book_from_disk_flow(book)

    # --- detail pane ---
    def show_detail(book_id: str) -> None:
        if _guard_nav(book_id, lambda: show_detail(book_id)):
            return
        detail_container.clear()
        detail_actions.clear()
        book = controller.get_book(book_id)
        if file_selection["book_id"] != book_id:
            # A new book: the file selection (and anything scoped to the old one) is transient
            # and does not carry over.
            file_selection["book_id"] = book_id
            file_selection["paths"] = set()
            file_selection["filter"] = ""
            file_selection["last_clicked"] = None
        with detail_container:
            if book is None:
                _clear_editor_state()
                with empty_state(
                    "menu_book", "Select a book",
                    "Pick a title from the list to view its metadata, match it against "
                    "sources, edit fields, and set the cover.",
                ):
                    pass
                return

            def _details_body() -> None:
                # editable fields, each prefilled with its value + provenance badge
                inputs: dict[str, ui.input | ui.textarea] = {}
                originals: dict[str, str] = {}
                autocomplete = {
                    "author": controller.known_authors(),
                    "series": controller.known_series(),
                    "franchise": controller.known_franchises(),
                }

                def _build_field(field: str) -> None:
                    value = get_field(book, field) or ""
                    originals[field] = value
                    with ui.row().classes("items-center w-full no-wrap q-gutter-xs"):
                        if field in _CHIP_FIELDS:
                            current = [s.strip() for s in value.split(";") if s.strip()]
                            known = controller.known_genres() if field == "genre" else controller.known_tags()
                            if field == "genre":
                                known = sorted(set(known) | set(controller.genre_policy().accepted))
                            inp = ui.select(
                                sorted(set(known) | set(current)), label=field, value=current,
                                multiple=True, new_value_mode="add-unique",
                            ).props("use-chips use-input dense").classes("col")
                            inputs[field] = inp
                            source = field_provenance(book, field)
                            if source:
                                ui.badge(controller.source_label(source)).props("outline").classes("colophon-chip").classes("self-center").tooltip(controller.source_tooltip(source))
                            return
                        if field == "description":
                            inp = ui.textarea(field, value=value).props("dense").classes("col")
                        else:
                            inp = ui.input(
                                field, value=value, autocomplete=autocomplete.get(field)
                            ).props("dense").classes("col")
                            if field in ("year", "asin", "isbn"):
                                inp.classes("colophon-mono")
                        inputs[field] = inp
                        source = field_provenance(book, field)
                        if source:
                            ui.badge(controller.source_label(source)).props("outline").classes("colophon-chip").classes("self-center").tooltip(controller.source_tooltip(source))

                async def _save_pending(b=book) -> bool:
                    """Persist any pending field edits silently, advancing the editor's
                    baseline. Returns True when something was saved. The scoped re-derive runs off
                    the event loop so a large-author subtree can't jank the socket."""
                    changed = {
                        f: (_editor_text(inputs[f]) or None)
                        for f in EDITABLE_FIELDS
                        if _editor_text(inputs[f]) != originals[f]
                    }
                    if not changed:
                        return False
                    await asyncio.to_thread(controller.save_fields, b, changed)
                    for f in changed:
                        originals[f] = _editor_text(inputs[f])
                    return True

                def _unsaved() -> dict[str, object]:
                    return {f: inputs[f].value for f in EDITABLE_FIELDS
                            if _editor_text(inputs[f]) != originals[f]}

                def _is_dirty() -> bool:
                    return bool(_unsaved())

                async def _save(b=book) -> None:
                    if not await _save_pending(b):
                        ui.notify("No changes")
                        return
                    _set_dirty(False)
                    ui.notify("Saved")
                    repaint(list=True, nav=True, status=True, detail_book_id=b.id)

                def _normalize_all() -> None:
                    for f, inp in inputs.items():
                        fn = FIELD_NORMALIZERS.get(f)
                        if fn is None or f in _CHIP_FIELDS:
                            continue
                        inp.set_value(fn(_editor_text(inp)))
                    ui.notify("Normalized fields")

                async def _fetch_chapters(b=book, asin=None) -> None:
                    res = await controller.apply_audnexus_chapters(b, asin=asin)
                    if not res.ok:
                        ui.notify(res.error or "No chapters found", type="warning")
                        return
                    ui.notify(f"Applied {res.count} chapters from Audible")
                    if res.mismatch:
                        def _fmt(ms: int) -> str:
                            s = ms // 1000
                            return f"{s // 3600}:{(s % 3600) // 60:02d}"
                        ui.notify(
                            f"Audible runtime {_fmt(res.audible_runtime_ms)} vs your files "
                            f"{_fmt(res.source_runtime_ms)} - chapters may not line up",
                            type="warning", timeout=8000,
                        )
                    show_detail(b.id)

                async def _fetch_clicked(b=book) -> None:
                    if (b.asin or "").strip():
                        await _fetch_chapters(b)
                        return
                    with modal("Fetch chapters from Audible") as dlg, ui.card().classes("w-80"):
                        ui.label("Fetch chapters from Audible").classes("text-subtitle1")
                        asin_in = ui.input("ASIN").props("dense").classes("w-full")
                        with ui.row().classes("w-full justify-end q-gutter-sm q-mt-sm"):
                            ui.button("Cancel", on_click=dlg.close).props("flat")

                            async def _go() -> None:
                                value = (asin_in.value or "").strip()
                                if not value:
                                    ui.notify("Enter an ASIN")
                                    return
                                dlg.close()
                                await _fetch_chapters(b, asin=value)

                            ui.button("Fetch", icon="cloud_download", on_click=_go)
                    dlg.open()

                blocked = has_blocking_error(book)
                block_tip = blocking_reason(book) if blocked else None
                # Render the primary actions into the fixed slot ABOVE the scroll area
                # (detail_actions), not inline, so Save / Write tags / Mark ready stay
                # visible from anywhere in a long editor. These closures keep access to
                # _save / _save_pending even though they mount in an outer container.
                with detail_actions:
                    ui.button("Save", icon="save", on_click=_save).props("unelevated")
                    write_btn = ui.button("Write tags", icon="sell", on_click=lambda b=book: tag_dialog(controller, b, refresh_list=refresh_list, refresh_status=refresh_status, save_pending=lambda: _save_pending(b))).props("outline")
                    write_btn.set_enabled(not blocked)
                    if block_tip:
                        write_btn.tooltip(f"Can't persist — {block_tip}")
                    ui.space()
                    # One readiness control, and its undo in the same place. A confirmed book offers
                    # Recheck instead: it withdraws the confirmation and re-scores against sources.
                    # Every repaint includes the navigator, whose Queue counts books by their open
                    # findings; marking ready acknowledges them, so skipping the nav left a Ready
                    # book counted in the Queue.
                    if book.manually_confirmed:
                        recheck_btn = ui.button("Recheck", icon="refresh").props("flat").tooltip(
                            "Withdraw your confirmation and re-score this book against the sources"
                        )

                        async def _recheck(b=book) -> None:
                            with busy(recheck_btn):
                                down = await controller.recheck_confidence(b)
                            if down:
                                names = ", ".join(controller.source_label(n) for n in down)
                                ui.notify(
                                    f"Confirmation withdrawn. {names} could not be reached, so the "
                                    "score may be too low. Match the book again later.",
                                    type="warning",
                                )
                            else:
                                ui.notify("Confirmation withdrawn; confidence rechecked")
                            repaint(nav=True, list=True, status=True, detail_book_id=b.id)

                        recheck_btn.on_click(single_flight(_recheck))
                    else:
                        def _mark_ready(b=book) -> None:
                            settled = controller.mark_ready(b)
                            ui.notify("Marked ready" + (
                                f", and settled {settled} open finding{'s' if settled != 1 else ''}"
                                if settled else ""))
                            repaint(nav=True, list=True, status=True, detail_book_id=b.id)

                        ready_btn = ui.button("Mark ready", icon="check", on_click=_mark_ready).props(
                            "flat"
                        ).tooltip("You've reviewed this book and it's right. Settles its open findings.")
                        ready_btn.set_enabled(not blocked)
                        if block_tip:
                            ready_btn.tooltip(f"Can't mark ready — {block_tip}")

                with ui.row().classes("w-full no-wrap items-start q-gutter-md colophon-detail-body"):
                    # Left aside: cover, status, location.
                    with ui.column().classes("items-center q-gutter-xs colophon-detail-aside"):
                        _render_cover(book, width=112, height=168, icon="text-h2")
                        _cval, _ccolor, _ctip = identity_badge(book)
                        ui.badge(_cval).props(f"color={_ccolor}").tooltip(_ctip)
                        _state_badge(book)
                    # Main column: title, source path, tools, grouped fields.
                    with ui.column().classes("col q-gutter-none").style("min-width: 0"):
                        with ui.row().classes("items-center no-wrap w-full q-gutter-xs"):
                            ui.label(book.title or "(untitled)").classes(
                                "colophon-book-title text-h6 col ellipsis"
                            )
                            ui.button(
                                icon="hub",
                                on_click=lambda b=book: ui.navigate.to(nodes_url_for_book(b.id)),
                            ).props('flat dense round aria-label="Show in the graph"').tooltip(
                                "Show this book in the graph"
                            )
                        if book.source_folder is not None:
                            with ui.row().classes("items-center no-wrap w-full q-gutter-xs q-mb-xs"):
                                ui.icon("folder", size="0.875rem").classes("colophon-muted")
                                ui.label(str(book.source_folder)).classes(
                                    "text-caption colophon-muted ellipsis col"
                                ).style("min-width: 0; direction: rtl; text-align: left; "
                                        "unicode-bidi: plaintext").tooltip(str(book.source_folder))
                        if book.confidence_signals:
                            with ui.row().classes("items-center w-full q-gutter-xs q-mb-xs"):
                                for sig in book.confidence_signals:
                                    color = "positive" if sig.points >= 0 else "negative"
                                    outline_badge(
                                        f"{sig.name.replace('_', ' ')} {sig.points:+d}", color
                                    ).classes("colophon-signal").tooltip(sig.detail)

                        # Attention sits up top, right under the confidence read-out, so the score,
                        # the signals behind it, and the problems that need a human read as one story.
                        if controller._active_findings(book) or book.missing:
                            with ui.element("div").classes("colophon-attention w-full q-mb-sm"):
                                with ui.row().classes("items-center q-gutter-xs q-mb-xs"):
                                    heading("Attention", 3).classes("text-subtitle2")
                                render_items(attention_items(book, controller._active_findings(book)),
                                             book, _attn, controller.source_label,
                                             hide=frozenset({FixAction.FILES}))
                                ui.button(
                                    "Full details in At a Glance", icon="visibility",
                                    on_click=lambda: _tabs.set_value("state"),
                                ).props("flat dense no-caps").classes("q-mt-xs")

                        # --- metadata tool groups ---
                        with ui.row().classes("w-full q-mb-sm colophon-toolgroups"):
                            with ui.element("div").classes("colophon-toolgroup"):
                                ui.label("Fetch from sources").classes("colophon-seccap")
                                with ui.row().classes("q-gutter-xs"):
                                    ui.button("Matches", icon="travel_explore", on_click=lambda b=book: compare_dialog(controller, b, show_detail=show_detail, refresh_list=refresh_list)).props("flat dense no-caps").tooltip("Find and apply metadata matches")
                                    ui.button("Chapters", icon="toc", on_click=_fetch_clicked).props("flat dense no-caps").tooltip("Fetch chapters from Audible")
                                    ui.button("Cover", icon="image", on_click=lambda b=book: cover_dialog(controller, b, show_detail=show_detail)).props("flat dense no-caps").tooltip("Search or set the cover")
                            with ui.element("div").classes("colophon-toolgroup"):
                                ui.label("Clean up").classes("colophon-seccap")
                                with ui.row().classes("q-gutter-xs"):
                                    ui.button("Normalize", icon="text_format", on_click=_normalize_all).props("flat dense no-caps").tooltip("Normalize all text fields")
                                    ui.button("Remap", icon="swap_horiz", on_click=lambda b=book: remap_dialog(controller, b, refresh_list=refresh_list, show_detail=show_detail)).props("flat dense no-caps").tooltip("Move one field's value to another")
                                    _folder_kind = controller.folder_classification(book.source_folder)
                                    ui.button(
                                        "Reclassify", icon="sell",
                                        on_click=lambda b=book, k=_folder_kind: reclassify_folder_dialog(
                                            controller, b.source_folder, k,
                                            on_done=lambda i=b.id: (refresh_list(), show_detail(i))),
                                    ).props("flat dense no-caps").tooltip(
                                        f"Reclassify this book's folder (now: {_folder_kind or 'unclassified'}). "
                                        "Use when a book was mistaken for an author.")
                                    if len(controller.folder_books(book.source_folder)) > 1:
                                        ui.button(
                                            "Combine", icon="merge",
                                            on_click=lambda b=book: combine_folder_dialog(
                                                controller, b.source_folder,
                                                on_done=lambda i=b.id: (refresh_list(), show_detail(i))),
                                        ).props("flat dense no-caps").tooltip(
                                            "Combine this folder's files into one book (chapters). "
                                            "Use when one book was split into many.")
                                    elif controller.folder_is_combined(book.source_folder):
                                        def _uncombine(b=book) -> None:
                                            controller.uncombine_folder(b.source_folder)
                                            ui.notify("Split back into separate books")
                                            refresh_list()
                                        ui.button("Uncombine", icon="call_split", on_click=_uncombine) \
                                            .props("flat dense no-caps").tooltip(
                                                "Split this combined book back into separate books")
                            with ui.element("div").classes("colophon-toolgroup"):
                                ui.label("Re-evaluate").classes("colophon-seccap")
                                with ui.row().classes("q-gutter-xs"):
                                    async def _rescan_book(b=book) -> None:
                                        result = await asyncio.to_thread(controller.reevaluate_scope, b)
                                        ui.notify(f"Rescanned: {result.changes.summary()}")
                                        # A rescan can change the derived title/author or resolve a
                                        # missing/corrupt state, so refresh the list + status + nav,
                                        # not just the detail pane (match _rerun_one/_reprobe).
                                        target = result.plan.units[0] if result.plan.units else None
                                        repaint(nav=True, list=True, status=True,
                                                detail_book_id=target.id if target else b.id)
                                    ui.button(
                                        "Rescan this book", icon="refresh", on_click=_rescan_book,
                                    ).props("flat dense no-caps").tooltip(
                                        "Re-read this book's files and re-derive it (its folder place stays fixed)"
                                    )
                            if book.missing:
                                with ui.element("div").classes("colophon-toolgroup"):
                                    ui.label("Missing").classes("colophon-seccap")
                                    with ui.row().classes("q-gutter-xs"):
                                        async def _remove_missing(b=book) -> None:
                                            await asyncio.to_thread(controller.remove_missing, b)
                                            ui.notify("Removed missing book")
                                            # The record is gone; show_detail(None-ish)
                                            # renders the empty placeholder and clears
                                            # editor state for the now-deleted id.
                                            repaint(list=True, status=True, detail_book_id=b.id)
                                        ui.button("Remove missing", icon="delete_outline", on_click=_remove_missing).props(
                                            "flat dense no-caps color=negative"
                                        ).tooltip("Delete this orphaned record (the folder is gone)")
                            else:
                                with ui.element("div").classes("colophon-toolgroup"):
                                    ui.label("Library").classes("colophon-seccap")
                                    with ui.row().classes("q-gutter-xs"):
                                        def _remove_book(b=book) -> None:
                                            remove_from_library_dialog(
                                                controller,
                                                [b.id],
                                                label=f'"{b.title or Path(b.source_folder).name}"',
                                                on_done=lambda bid=b.id: repaint(
                                                    nav=True, list=True, status=True,
                                                    detail_book_id=bid,
                                                ),
                                            )
                                        ui.button(
                                            "Remove from library", icon="delete_outline",
                                            on_click=_remove_book,
                                        ).props("flat dense no-caps color=negative").tooltip(
                                            "Forget this book (files stay on disk)"
                                        )
                                        ui.button(
                                            "Delete from disk", icon="delete_forever",
                                            on_click=lambda b=book: _delete_book_from_disk_flow(b),
                                        ).props("flat dense no-caps color=negative").tooltip(
                                            "Permanently delete this book's audio files (and the folder if nothing else remains)"
                                        )

                        # --- grouped fields ---
                        ui.label("Identity").classes("colophon-seccap")
                        with ui.grid(columns=2).classes("w-full"):
                            for f in ("title", "subtitle", "author", "narrator", "series",
                                      "sequence", "franchise"):
                                _build_field(f)
                        ui.label("Description").classes("colophon-seccap")
                        _build_field("description")
                        ui.label("Publication").classes("colophon-seccap")
                        with ui.grid(columns=2).classes("w-full"):
                            for f in ("year", "publisher", "language", "asin", "isbn"):
                                _build_field(f)
                        _abridged_opts = {None: "Unknown", False: "Unabridged", True: "Abridged"}
                        ui.select(
                            _abridged_opts, value=book.abridged, label="Abridged",
                            on_change=lambda e, b=book: (controller.set_abridged(b, e.value), refresh_list()),
                        ).props("dense").classes("w-full")
                        ui.label("Classification").classes("colophon-seccap")
                        _build_field("genre")
                        _build_field("tag")

                for _inp in inputs.values():
                    _inp.on_value_change(lambda _e=None: _set_dirty(True))

                editor_state.update(
                    book_id=book_id, is_dirty=_is_dirty, inputs=inputs, unsaved=_unsaved,
                    save_pending=_save_pending, save=_save,
                    write=lambda b=book: tag_dialog(controller, b, refresh_list=refresh_list, refresh_status=refresh_status, save_pending=lambda: _save_pending(b)),
                )
                _set_dirty(False)
                _persist_view()

                if book.source_files:
                    ui.separator().classes("q-my-sm")
                    ui.label(f"Files ({len(book.source_files)})").classes("text-subtitle2")

                    all_paths = [sf.path for sf in book.source_files]
                    # The selection is data, not rendered rows: it may hold files on pages not yet
                    # shown. Drop any path the book no longer owns (renamed, excluded, deleted) so
                    # the "N selected" count is the number Send to top/bottom will actually move.
                    file_selection["paths"] &= set(all_paths)

                    def _file_matches(name: str) -> bool:
                        # Deliberately dumb: a plain case-insensitive substring match, not a
                        # disc/track parser. That's what lets it survive a naming scheme
                        # nobody anticipated — the user just types what to match.
                        needle = str(file_selection["filter"]).strip().lower()
                        return not needle or needle in name.lower()

                    def _set_file_filter(text: str) -> None:
                        file_selection["filter"] = text
                        show_detail(book.id)

                    def _select_matching() -> None:
                        file_selection["paths"].update(p for p in all_paths if _file_matches(p.name))
                        show_detail(book.id)

                    def _clear_file_selection() -> None:
                        file_selection["paths"] = set()
                        file_selection["last_clicked"] = None
                        show_detail(book.id)

                    def _select_label(p: Path) -> str:
                        # One definition of the checkbox's accessible name, so the keyboard handler
                        # can find the box again after the rebuild.
                        return f"Select {p.name}"

                    def _on_file_click(e, p: Path) -> None:
                        # Plain click: toggle just this row. Shift-click: select the inclusive
                        # range from the last-clicked row to this one — the contiguous-run
                        # convenience that "Select matching" (non-contiguous) doesn't cover.
                        shift = bool(isinstance(e.args, dict) and e.args.get("shiftKey"))
                        anchor = file_selection["last_clicked"]
                        if shift and anchor in all_paths and p in all_paths:
                            i, j = all_paths.index(anchor), all_paths.index(p)
                            lo, hi = min(i, j), max(i, j)
                            file_selection["paths"].update(all_paths[lo:hi + 1])
                        elif p in file_selection["paths"]:
                            file_selection["paths"].discard(p)
                        else:
                            file_selection["paths"].add(p)
                        file_selection["last_clicked"] = p
                        show_detail(book.id)

                    def _on_file_key(e, p: Path) -> None:
                        # Space/Enter on the checkbox. Quasar toggles its own box on the key without
                        # a click event, so the selection (which a click drives) never heard it: the
                        # box showed ticked while nothing was selected. Route the key through the same
                        # toggle (Shift+Space extends a range like Shift-click), then put focus back
                        # on this row's box, since the rebuild drops it and a keyboard user would be
                        # thrown to the top of the page after every toggle.
                        key = e.args.get("key") if isinstance(e.args, dict) else None
                        if key not in (" ", "Enter", "Spacebar"):
                            return
                        _on_file_click(e, p)
                        # The rebuilt row arrives over the websocket, so wait (up to ~2s) for the NEW
                        # box: the old one keeps the same label until the rebuild lands. Through the
                        # page client: this handler's own checkbox was just deleted by the rebuild.
                        page_client.run_javascript(
                            f"(function(label){{const old=document.activeElement;let n=0;(function f(){{"
                            f"const el=document.querySelector('[aria-label=\"'+CSS.escape(label)+'\"]');"
                            f"if(el&&el!==old&&el.isConnected){{el.focus();}}"
                            f"else if(n++<40){{setTimeout(f,50);}}"
                            f"}})();}})({json.dumps(_select_label(p))})"
                        )

                    def _send_files_to_edge(edge: str) -> None:
                        paths = [p for p in all_paths if p in file_selection["paths"]]
                        controller.move_files_to_edge(book, paths, edge)
                        file_selection["paths"] = set()
                        file_selection["last_clicked"] = None
                        ui.notify(f"Sent {len(paths)} file(s) to the {edge}")
                        show_detail(book.id)

                    with ui.row().classes("items-center w-full no-wrap q-gutter-xs q-mt-xs"):
                        filter_input(
                            _set_file_filter, placeholder="Filter files",
                            value=str(file_selection["filter"]), aria_label="Filter files",
                        ).classes("col")
                        ui.button(
                            "Select matching", icon="playlist_add_check",
                            on_click=_select_matching,
                        ).props("flat dense no-caps").tooltip(
                            "Add every file matching the filter to the selection"
                        ).set_enabled(bool(str(file_selection["filter"]).strip()))

                    if file_selection["paths"]:
                        with ui.row().classes(
                            "colophon-actionbar w-full no-wrap items-center q-gutter-sm"
                        ):
                            ui.label(f"{len(file_selection['paths'])} selected").classes(
                                "text-caption colophon-muted"
                            )
                            ui.space()
                            ui.button(
                                "Send to top", icon="vertical_align_top",
                                on_click=lambda: _send_files_to_edge("top"),
                            ).props("flat dense no-caps")
                            ui.button(
                                "Send to bottom", icon="vertical_align_bottom",
                                on_click=lambda: _send_files_to_edge("bottom"),
                            ).props("flat dense no-caps")
                            ui.button(icon="close", on_click=_clear_file_selection).props(
                                'flat dense round aria-label="Clear file selection"'
                            ).tooltip("Clear file selection")

                    players = []  # one audio container per row; only one preview plays at a time
                    files = book.source_files
                    if _files_view["book_id"] != book.id:
                        _files_view.update(
                            book_id=book.id, shown=_FILES_PAGE, siblings_shown=_FILES_PAGE,
                            chapters_shown=_FILES_PAGE)

                    # An empty filter matches everything (so "Select matching" can act as a
                    # select-all), but the match HIGHLIGHT must not: marking every row when
                    # nothing is typed is pure noise, and it puts terracotta on the whole list
                    # rather than the <=10% the design system allows.
                    highlighting = bool(str(file_selection["filter"]).strip())

                    def _move(p: Path, idx: int, delta: int) -> None:
                        controller.move_file(book, p, delta)
                        # A file moved past the last shown row would vanish from view; keep it.
                        _files_view["shown"] = max(_files_view["shown"], idx + delta + 1)
                        show_detail(book.id)

                    def _delete_file(p: Path) -> None:
                        from colophon.ui.dialogs import confirm_delete_dialog
                        last = len(book.source_files) == 1

                        async def _run() -> None:
                            result = await asyncio.to_thread(controller.delete_file, book, p)
                            if result.errors:
                                ui.notify("; ".join(result.errors), type="warning")
                            else:
                                ui.notify("Deleted from disk")
                            if result.book_removed:
                                _clear_selection()
                            else:
                                show_detail(book.id)

                        confirm_delete_dialog([p], book_removed=last, on_confirm=_run)

                    def _file_menu(p: Path) -> None:
                        # Rename, exclude and delete sit behind one overflow menu. Six
                        # always-visible icons per row is the cramped-admin-panel shape PRODUCT.md
                        # names as an anti-reference (the icons out-weigh the filename, the one
                        # thing the row exists to show), and it kept two destructive actions one
                        # stray click from the safe ones.
                        ui.menu_item(
                            "Move or rename…",
                            lambda: move_rename_dialog(
                                controller, book, p, show_detail=show_detail,
                                clear_selection=_clear_selection))
                        ui.separator()
                        ui.menu_item(
                            "Exclude from this book",
                            lambda: (controller.exclude_file(book, p), ui.notify("Excluded"),
                                     show_detail(book.id)))
                        ui.menu_item("Delete from disk…", lambda: _delete_file(p))

                    def _file_row(idx: int, sf) -> None:
                        row_classes = ["colophon-file-row"]
                        if highlighting and _file_matches(sf.path.name):
                            row_classes.append("colophon-file-match")
                        if sf.path in file_selection["paths"]:
                            row_classes.append("colophon-file-selected")
                        with ui.item().classes(" ".join(row_classes)):
                            with ui.item_section().props("side"):
                                box = ui.checkbox(value=sf.path in file_selection["paths"])
                                # Set directly, never through a props string: a quote in the name
                                # could add a ':prop', which NiceGUI evaluates as JavaScript.
                                box.props("dense").props["aria-label"] = _select_label(sf.path)
                                box.on(
                                    "click", lambda e, p=sf.path: _on_file_click(e, p),
                                    args=["shiftKey"],
                                ).on(
                                    "keyup", lambda e, p=sf.path: _on_file_key(e, p),
                                    args=["key", "shiftKey"],
                                )
                            with ui.item_section():
                                ui.item_label(sf.path.name)
                                quality = format_file_quality(sf)
                                dur = _fmt_duration(sf.duration_seconds)
                                caption = f"{dur} · {quality}" if quality else dur
                                ui.item_label(caption).props("caption")
                                player = ui.element("div").classes("w-full")
                                players.append(player)

                                def _toggle_player(slot=player, bid=book.id, i=idx):
                                    # Lazy + single-active: the <audio> element (and its
                                    # request) only exists while a player is open. Clear
                                    # every player first — removing an <audio> stops its
                                    # playback — then open this one unless it was already
                                    # open (so a second click on the same row toggles off).
                                    was_open = bool(slot.default_slot.children)
                                    for other in players:
                                        other.clear()
                                    if not was_open:
                                        with slot:
                                            ui.html(
                                                f'<audio controls autoplay preload="none" '
                                                f'style="width:100%;margin-top:8px" '
                                                f'src="/audio/{bid}/{i}"></audio>'
                                            )

                            # Play and the two nudges stay inline: they are the frequent, safe,
                            # per-row actions. The rest live in the overflow menu.
                            with ui.item_section().props("side"):
                                with ui.row().classes("q-gutter-xs no-wrap"):
                                    ui.button(icon="play_arrow", on_click=_toggle_player).props('flat dense round aria-label="Play the start of this file"').tooltip("Play the start of this file")
                                    ui.button(icon="arrow_upward", on_click=lambda p=sf.path, i=idx: _move(p, i, -1)).props('flat dense round aria-label="Move file up"').tooltip("Move file up").set_enabled(idx > 0)
                                    ui.button(icon="arrow_downward", on_click=lambda p=sf.path, i=idx: _move(p, i, 1)).props('flat dense round aria-label="Move file down"').tooltip("Move file down").set_enabled(idx < len(files) - 1)
                                    # The menu's contents are built on first open, as the
                                    # navigator's kebab does: built eagerly, four menu elements
                                    # per row pushed a 1,188-file book's page back up by a third.
                                    with ui.button(icon="more_vert").props(
                                        'flat dense round aria-label="More actions for this file"'
                                    ):
                                        file_menu = ui.menu()
                                        built = {"done": False}

                                        def _populate(_=None, m=file_menu, p=sf.path,
                                                      built=built) -> None:
                                            if built["done"]:
                                                return
                                            built["done"] = True
                                            with m:
                                                _file_menu(p)

                                        file_menu.on("before-show", _populate)

                    def _paged_list(count: int, row, key: str, noun: str,
                                    props: str = "dense bordered") -> None:
                        """Render `count` rows through `row(i)` a page at a time: the first
                        `_files_view[key]`, then a "Show N more" that appends in place, so the
                        pane is never rebuilt just to see further down."""
                        rows_el = ui.list().props(props).classes("w-full")
                        footer = ui.row().classes("items-center q-gutter-sm")
                        rendered = {"n": 0}

                        def _render(upto: int) -> None:
                            end = min(upto, count)
                            with rows_el:
                                for i in range(rendered["n"], end):
                                    row(i)
                            rendered["n"] = end
                            _files_view[key] = max(_files_view[key], end)
                            footer.clear()
                            remaining = count - end
                            if remaining:
                                with footer:
                                    ui.label(f"Showing {end} of {count} {noun}").classes(
                                        "colophon-muted text-caption")
                                    ui.button(
                                        f"Show {min(_FILES_PAGE, remaining)} more",
                                        on_click=lambda: _render(rendered["n"] + _FILES_PAGE),
                                    ).props("flat dense no-caps")

                        _render(_files_view[key])

                    # Paged: a file row carries ~25 elements, so a 1,000-file book built eagerly
                    # blocks the event loop long enough for NiceGUI to drop the page.
                    _paged_list(len(files), lambda i: _file_row(i, files[i]), "shown", "files")

                    # A multi-book folder lists every sibling book's files here, so it pages too.
                    siblings = controller.folder_sibling_files(book)

                    def _sibling_row(i: int) -> None:
                        sib_path, owner = siblings[i]
                        with ui.item().classes("colophon-sibling-row"):
                            with ui.item_section():
                                ui.item_label(sib_path.name)
                                ui.item_label(f"in {owner.title or owner.source_folder.name}").props("caption")
                            with ui.item_section().props("side"):
                                async def _reassign(p=sib_path) -> None:
                                    target = await asyncio.to_thread(controller.reassign_file, book, p)
                                    ui.notify("Added to this book")
                                    show_detail(target.id)
                                ui.button(
                                    icon="playlist_add", on_click=_reassign,
                                ).props('flat dense round color=primary aria-label="Add to this book"').tooltip("Add this file to this book")

                    if siblings:
                        ui.label("Other files in this folder").classes("text-subtitle2 q-mt-sm")
                        _paged_list(len(siblings), _sibling_row, "siblings_shown", "files")

                    # chapters: applied named chapters (book.chapters) or file-boundary default
                    applied = bool(book.chapters)
                    chapters = book.chapters if applied else file_boundary_chapters(
                        [(sf.path.name, sf.duration_seconds) for sf in book.source_files]
                    )
                    with ui.row().classes("items-center w-full no-wrap q-mt-sm"):
                        ui.label(f"Chapters ({len(chapters)})").classes("text-subtitle2")
                        if applied:
                            ui.badge("custom").props("outline").classes("colophon-chip").classes("self-center")
                        ui.space()
                        ui.button(
                            "Edit", icon="edit",
                            on_click=lambda b=book, chs=chapters: chapter_edit_dialog(
                                controller, b, chs, show_detail=show_detail
                            ),
                        ).props("flat dense no-caps")
                        ui.button(
                            "Fetch from Audible", icon="cloud_download", on_click=_fetch_clicked
                        ).props("flat dense no-caps")
                        if applied:
                            ui.button(
                                "Reset to file boundaries", icon="restart_alt",
                                on_click=lambda b=book: (controller.reset_chapters(b), show_detail(b.id)),
                            ).props("flat dense no-caps")
                    # Without named chapters there is one per file, so this pages like the Files
                    # list. The rows are display-only; Edit hands the dialog every chapter.
                    def _chapter_row(i: int) -> None:
                        ch = chapters[i]
                        with ui.item().classes("colophon-chapter-row"):
                            with ui.item_section():
                                ui.item_label(f"{i + 1}. {ch.title}")
                            with ui.item_section().props("side"):
                                _t = ch.start_ms // 1000
                                ui.item_label(
                                    f"{_t // 3600}:{(_t % 3600) // 60:02d}:{_t % 60:02d}"
                                ).props("caption")

                    _paged_list(len(chapters), _chapter_row, "chapters_shown", "chapters",
                                props="dense")

            # What the Attention buttons do, on either tab.
            async def _organize(b=book) -> None:
                await persist_dialog(
                    controller, refresh_all=_refresh_all,
                    selected_ids={b.id}, clear_selection=_clear_selection,
                )

            def _reprobe(b=book) -> None:
                if controller.reprobe_book(b):
                    ui.notify("The file can be read now")
                else:
                    ui.notify(
                        "Still no readable audio. Replace the file first.", type="warning"
                    )
                refresh_list()
                show_detail(b.id)

            def _fix_extension(b=book) -> None:
                n = controller.fix_extension_mismatches(b)
                ui.notify(f"Renamed {n} file(s) to the correct extension" if n
                          else "No files needed renaming",
                          type="positive" if n else "info")
                refresh_list()
                show_detail(b.id)

            async def _rerun_one(b: BookUnit, phase: Phase) -> None:
                # Pregrouped, targeted re-run over this title's grouped files: the full flow
                # (Search re-reads the files off disk, Categorize/Identify re-derive from the
                # cached ones) with the folder's grouping frozen so nothing re-clusters.
                result = await asyncio.to_thread(controller.rerun_book_pipeline, [b], phase)
                _rerun_notify(result)
                # The re-run can churn b's id, so follow the book to its surviving id (fall
                # back to b.id, which renders the empty state if it truly vanished).
                target = await asyncio.to_thread(controller.resolve_detail_target, b)
                repaint(list=True, status=True, detail_book_id=target or b.id)

            _attn = AttentionActions(
                reprobe=_reprobe,
                organize=_organize,
                files=lambda: _tabs.set_value("details"),
                matches=lambda b=book: compare_dialog(
                    controller, b, show_detail=show_detail, refresh_list=refresh_list),
                acknowledge=lambda key, b=book: _acknowledge(b, key),
                delete=lambda b=book: _delete_book_items(b),
                rerun_phase=_rerun_one,
                fix_extension=_fix_extension,
                use_suggested=lambda item, btn, b=book: _use_suggested(b, item, btn),
                use_folder_name=lambda item, btn, b=book: _use_folder_name(b, item, btn),
            )

            with ui.tabs().props("dense no-caps").classes("w-full") as _tabs:
                ui.tab("details", label="Details", icon="edit")
                ui.tab("state", label="At a Glance", icon="visibility")
            # Reopen on the tab the user last had, so navigating books doesn't yank them
            # off At a Glance back to Details.
            _tabs.on_value_change(lambda e: _detail_view.update(tab=e.value))
            with ui.tab_panels(_tabs, value=_detail_view["tab"]).classes("w-full"):
                with ui.tab_panel("details").classes("q-pa-none"):
                    _details_body()
                with ui.tab_panel("state").classes("q-pa-none"):
                    state_panel.render(controller, book, actions=_attn)

        # Cycling books on At a Glance holds the scroll offset; Details opens at the top.
        if _detail_view["tab"] == "state" and _detail_view["scroll"] and detail_scroll is not None:
            detail_scroll.scroll_to(pixels=_detail_view["scroll"])

    def _clear_selection() -> None:
        """Clear the ENTIRE selection across every view and collapse the bulk
        panel. The single canonical 'clear everything' used by the footer button,
        the bulk Clear selection button, the navigator Deselect all, and after a
        bulk operation runs on the selection."""
        selected_ids.clear()
        repaint(nav=True, list=True, status=True)
        _update_count()
        _render_pane(detail_pane.open(None))

    # --- bulk editor (shown when 2+ books are selected) ---
    def show_bulk() -> None:
        if _guard_nav(None, show_bulk):
            return
        _clear_editor_state()
        detail_container.clear()
        # Save / Write tags / Mark ready act on ONE book and live outside the scroll area, so
        # clearing the container alone would strand them above the bulk editor.
        detail_actions.clear()
        books = _selected_books()
        with detail_container:
            with ui.row().classes("items-center w-full"):
                ui.icon("edit_note").classes("text-h6")
                ui.label(f"Editing {len(books)} books").classes("text-h6 q-ml-xs")
            ui.label("Blank fields are left unchanged.").classes("text-caption colophon-muted")
            ui.separator().classes("q-my-sm")

            inputs: dict[str, ui.input | ui.textarea] = {}
            originals: dict[str, object] = {}
            autocomplete = {
                "author": controller.known_authors(),
                "series": controller.known_series(),
                "franchise": controller.known_franchises(),
            }
            for field in EDITABLE_FIELDS:
                values = {(get_field(b, field) or "") for b in books}
                mixed = len(values) > 1
                common = "" if mixed else next(iter(values), "")
                originals[field] = _MIXED if mixed else common
                with ui.row().classes("items-center w-full no-wrap q-gutter-xs"):
                    if field in _CHIP_FIELDS:
                        current = [s.strip() for s in common.split(";") if s.strip()]
                        known = controller.known_genres() if field == "genre" else controller.known_tags()
                        if field == "genre":
                            known = sorted(set(known) | set(controller.genre_policy().accepted))
                        inp = ui.select(
                            sorted(set(known) | set(current)), label=field,
                            value=[] if mixed else current,
                            multiple=True, new_value_mode="add-unique",
                        ).props("use-chips use-input dense").classes("col")
                        if mixed:
                            inp.props('hint="(multiple values)"')
                        inputs[field] = inp
                        continue
                    if field == "description":
                        inp = ui.textarea(field, value=common).props("dense").classes("col")
                    else:
                        inp = ui.input(
                            field, value=common, autocomplete=autocomplete.get(field)
                        ).props("dense").classes("col")
                    if mixed:
                        inp.props('placeholder="(multiple values)"')
                    inputs[field] = inp

            def _pending_bulk_edits() -> dict[str, str]:
                """The field -> text the form is holding for fields the user actually changed. Read
                from the widgets, so it must run on the event loop; the writing does not."""
                pending: dict[str, str] = {}
                for field, inp in inputs.items():
                    current = _editor_text(inp)
                    original = originals[field]
                    if original is _MIXED:
                        if current:  # only touch a mixed field if the user set something
                            pending[field] = current
                    elif current != original:
                        pending[field] = current
                return pending

            async def _apply_pending_bulk() -> int:
                """Apply pending bulk-field edits silently, advancing the baseline. Returns the
                number of fields applied across the selection. Each field rewrites every selected
                book, so the writes go to a worker thread."""
                pending = _pending_bulk_edits()
                if not pending:
                    return 0

                def _write() -> None:
                    for field, current in pending.items():
                        controller.bulk_edit(books, field, current or None)

                await asyncio.to_thread(_write)
                originals.update(pending)  # baseline now matches the applied values
                return len(pending)

            async def _apply_bulk() -> None:
                with busy(apply_btn):
                    n = await _apply_pending_bulk()
                if not n:
                    ui.notify("No changes")
                    return
                ui.notify(f"Updated {n} field(s) on {len(books)} books")
                _clear_selection()


            ui.separator().classes("q-my-sm")
            with ui.row().classes("items-center w-full no-wrap q-gutter-sm"):
                ui.label("Normalize").classes("text-caption colophon-muted")
                norm_options = {"__all__": "All text fields"} | {f: f for f in NORMALIZABLE_FIELDS}
                norm_field = ui.select(
                    norm_options, value="__all__"
                ).props("dense outlined").classes("col")

                async def _normalize() -> None:
                    chosen = norm_field.value
                    fields = NORMALIZABLE_FIELDS if chosen == "__all__" else [chosen]

                    def _run() -> tuple[str, int]:
                        batch_id = controller.bulk_normalize(books, fields)
                        return batch_id, len({c.book_id for c in controller.batch_changes(batch_id)})

                    with busy(norm_btn):
                        batch, changed = await asyncio.to_thread(_run)
                    if not changed:
                        ui.notify("Nothing to normalize")
                        return
                    notify_with_undo(
                        f"Normalized {changed} book(s)", lambda: controller.undo(batch),
                        _refresh_all_and_details)
                    _clear_selection()

                norm_btn = ui.button("Normalize", icon="text_format").props("outline")
                norm_btn.on_click(single_flight(_normalize))


            with ui.row().classes("q-gutter-sm q-mt-sm"):
                ui.button(
                    "Quick Match", icon="bolt",
                    on_click=lambda: quick_match_dialog(
                        controller, books, clear_selection=_clear_selection),
                ).props("outline")
                ui.button(
                    "Remap", icon="swap_horiz",
                    on_click=lambda: bulk_remap_dialog(
                        controller, books, clear_selection=_clear_selection),
                ).props("outline").tooltip(
                    "Move one field's value to another across the selection")

            with ui.row().classes("q-gutter-sm q-mt-sm"):
                apply_btn = ui.button("Apply to selection", icon="done_all")
                apply_btn.on_click(single_flight(_apply_bulk))
                tags_btn = ui.button("Write tags", icon="sell").props("outline")

                async def _write_tags() -> None:
                    # Held busy across the dialog: planning reads every selected book's files.
                    with busy(tags_btn):
                        await bulk_tag_dialog(
                            controller, books, clear_selection=_clear_selection,
                            apply_pending_bulk=_apply_pending_bulk,
                        )

                tags_btn.on_click(single_flight(_write_tags))

                async def _mark_ready_selection() -> None:
                    with busy(ready_btn):
                        marked = await asyncio.to_thread(controller.mark_ready_books, books)
                    skipped = len(books) - marked
                    if not marked:
                        ui.notify(
                            "Nothing to mark ready — every selected book has a blocking error",
                            type="negative",
                        )
                        return
                    note = f"Marked {marked} book(s) ready"
                    if skipped:
                        note += f" — skipped {skipped} with a blocking error"
                    ui.notify(note)
                    # Repaint so the list badges flip to Ready; the bulk panel rebuilds with them.
                    repaint(nav=True, list=True, status=True)

                ready_btn = ui.button("Mark ready", icon="check").props("outline").tooltip(
                    "Confirm the selection as reviewed; books with a blocking error are skipped"
                )
                ready_btn.on_click(single_flight(_mark_ready_selection))
                rerun_btn = ui.button("Re-run phase", icon="refresh").props("outline")

                async def _rerun_selection(phase: Phase) -> None:
                    _ui_safe(lambda: rerun_btn.props("loading=true"))
                    try:
                        result = await asyncio.to_thread(controller.rerun_book_pipeline, books, phase)
                    finally:
                        _ui_safe(lambda: rerun_btn.props(remove="loading"))
                    _rerun_notify(result)
                    repaint(nav=True, list=True, status=True)

                # Two choices over the selection's grouped files (grouping frozen either way):
                # Re-read goes back to disk; Re-derive re-runs identification from the cached files.
                with rerun_btn, ui.menu():
                    # single_flight, not busy: the menu items are the clickable things here, and a
                    # second pick mid-run would start a second pass over the whole selection.
                    ui.menu_item(
                        "Re-read files", single_flight(lambda: _rerun_selection(Phase.SEARCH)))
                    ui.menu_item(
                        "Re-derive", single_flight(lambda: _rerun_selection(Phase.IDENTIFY)))
                ui.button(
                    "Re-identify…", icon="badge", on_click=lambda: _reidentify_dialog(),
                ).props("outline").tooltip(
                    "Re-read the selection's filenames with a chosen pattern (e.g. $PubYear - $Title)")

                def _remove_selection() -> None:
                    ids = [b.id for b in books]
                    remove_from_library_dialog(
                        controller,
                        ids,
                        label=f"{len(ids)} books",
                        on_done=_clear_selection,  # already repaints nav/list/status
                    )

                ui.button(
                    "Remove from library", icon="delete_outline",
                    on_click=_remove_selection,
                ).props("outline color=negative").tooltip(
                    "Forget the selected books (files stay on disk)"
                )
                ui.button(
                    "Clear selection", icon="clear", on_click=_clear_selection,
                ).props("flat")

    # --- book list ---
    def _select_all(book_ids: list[str]) -> None:
        # Navigator "Select all": all books in the current scope (ignores filter).
        selected_ids.update(book_ids)
        repaint(nav=True, list=True, status=True)
        _update_count()
        _after_select()
        _persist_view()

    def _deselect_all() -> None:
        # _clear_selection already clears + refreshes nav/list/status/count and
        # collapses the detail pane; we only add view persistence on top.
        _clear_selection()
        _persist_view()

    def _select_visible() -> None:
        # Books-header "Select all": additive over the filtered, visible books.
        selected_ids.update(b.id for b in _visible_books())
        repaint(nav=True, list=True, status=True)
        _update_count()
        _after_select()
        _persist_view()

    def _deselect_visible() -> None:
        # Books-header "Deselect all": subtractive over the filtered, visible books;
        # selections outside the current filter are left untouched.
        selected_ids.difference_update(b.id for b in _visible_books())
        repaint(nav=True, list=True, status=True)
        _update_count()
        _after_select()
        _persist_view()

    def _any_visible_selected() -> bool:
        """Whether any currently-visible (filtered) book is selected. Uses the cached visible list
        so it stays cheap on every selection toggle."""
        return any(b.id in selected_ids for b in _list_view["books"])

    def _deselect_smart() -> None:
        # Cycle: clear what's visible first; once nothing visible is selected, clear the rest
        # (books hidden by the current filter). So a user never has to leave the filter, go to All
        # books, and Deselect all just to drop a stray hidden selection.
        if _any_visible_selected():
            _deselect_visible()
        else:
            _deselect_all()

    def _sync_deselect_btn() -> None:
        """Label the Books-header deselect button for what it will do next: 'Deselect visible' while
        visible books are selected, else 'Deselect all' (clears the filtered-out remainder)."""
        btn = refs.get("deselect_btn")
        if btn is not None:
            btn.set_text("Deselect visible" if _any_visible_selected() else "Deselect all")

    _syncing = {"on": False}

    def _toggle_book(book_id: str, on: bool) -> None:
        if _syncing["on"]:
            return  # a copy of this row's checkbox being brought in line, not a user toggle
        if on:
            selected_ids.add(book_id)
        else:
            selected_ids.discard(book_id)
        _syncing["on"] = True
        try:
            for check in row_checks.get(book_id, []):
                if check.value != on:
                    check.set_value(on)
        finally:
            _syncing["on"] = False
        refresh_nav()  # keep navigator node checkboxes in sync
        refresh_status()
        _update_count()
        _after_select()
        _persist_view()

    def _build_row(book, note: str | None = None, actions: Callable[[], None] | None = None) -> None:
        # `note` (the Queue's reason for a lone book) renders as a caption under the byline, and
        # `actions` builds buttons along the bottom of the row.
        # Every book is always individually selectable. The leading checkbox
        # toggles selection; clicking the title section opens the detail view.
        # Rows are keyboard-navigable; the focused row is tinted.
        item = ui.item().classes("book-row")
        item.props["data-row"] = book.id
        row_elements.setdefault(book.id, []).append(item)
        if book.id == focus["id"]:
            item.classes("book-row-focused")
        with item:
            with ui.item_section().props("avatar"):
                row_checks.setdefault(book.id, []).append(name_control(ui.checkbox(
                    value=book.id in selected_ids,
                    on_change=lambda e, bid=book.id: _toggle_book(bid, e.value),
                ).props("dense"), f"Select {book.title or 'untitled book'}"))
            with ui.item_section().props("avatar"):
                _render_cover(book, width=36, height=54, thumb=True)
            with ui.item_section().classes("cursor-pointer").props("data-opens-book").on(
                "click", lambda bid=book.id: (_set_focus(bid), _show_pane("details"))
            ):
                # Line 1 is the title and only the judgements about it (confidence, state,
                # alerts). Duration and quality used to share it and never shrink, so at the default
                # pane width the title collapsed to 0px while "9h 34m" wrapped over two lines: every
                # row showed its bitrate and not its name.
                with ui.row().classes("items-center w-full q-gutter-xs book-row-line1"):
                    # A link, because Enter opens the book and Space selects it. Its click reaches the
                    # section. Focus moved by list_focus.js is already known here, so it is not sent.
                    ui.label(book.title or "(untitled)").classes(
                        "colophon-book-title col ellipsis"
                    ).props("role=link tabindex=0 data-book-title").tooltip(
                        book.title or "(untitled)"
                    ).on("focus", lambda bid=book.id: _mark_focus(bid),
                         js_handler="(e) => { if (!window.colophonMovingFocus) emit(); }")
                    _cval, _ccolor, _ctip = identity_badge(book)
                    ui.badge(_cval).props(f"color={_ccolor}").tooltip(_ctip)
                    _state_badge(book)
                    if has_blocking_error(book):
                        # A hard error: files missing or corrupt/unreadable. Persisted actions are
                        # blocked, so flag it red with the specific cause in the tooltip.
                        ui.badge("Missing" if book.missing else "Error").props(
                            "color=negative"
                        ).tooltip(blocking_reason(book) or "Blocking problem")
                    if findings := controller._active_findings(book):
                        problems = "; ".join(dict.fromkeys(finding_phrase(f) for f in findings))
                        name_control(
                            ui.icon("warning_amber", size="1.125rem").classes("text-warning").props(
                                "role=img aria-hidden=false").tooltip(f"Needs review: {problems}"),
                            f"Needs review: {problems}")
                series = book.series[0].name if book.series else ""
                author = ", ".join(book.authors) or "unknown author"
                line2 = f"{author} · {series}" if series else author
                # A confirmed book has been settled by a person, so where its author came from is no
                # longer a question worth a chip on every row.
                reason = None if book.manually_confirmed else weak_identity_reason(book)
                with ui.row().classes("items-center w-full no-wrap q-gutter-xs"):
                    ui.item_label(line2).props("caption").classes("col ellipsis book-row-byline")
                    if reason is not None:
                        field, prov = reason
                        ui.badge(controller.source_label(prov)).props("outline").classes(
                            "colophon-chip"
                        ).tooltip(f"{field.capitalize()}: {controller.source_tooltip(prov)}")
                if note:
                    # Muted, not text-warning: the warning hue misses AA as text on the dark surface.
                    ui.label(note).classes("text-caption colophon-muted book-row-note")
                # Line 3: the file facts, then genre/tag chips. Kept on one line, never wrapped.
                total = sum(sf.duration_seconds for sf in book.source_files)
                quality = book_quality_summary(book.source_files)
                chip_labels = book.genres + book.tags
                if book.source_files or quality or chip_labels:
                    with ui.row().classes("items-center w-full no-wrap q-gutter-xs q-mt-none"):
                        if book.source_files:
                            ui.label(_fmt_duration(total)).classes(
                                "text-caption colophon-muted colophon-mono text-no-wrap"
                            )
                        if quality:
                            _qcls = ("text-warning" if quality == "Mixed quality"
                                     else "colophon-muted")
                            ui.label(quality).classes(
                                f"text-caption {_qcls} colophon-mono text-no-wrap"
                            ).tooltip("Audio quality across this book's files")
                        for label in chip_labels[:1]:
                            ui.chip(label, color=None).props(
                                "dense square size=sm clickable"
                            ).classes("colophon-tag-chip").tooltip(label).on(
                                "click.stop", lambda lbl=label: _filter_to(lbl)
                            )
                        rest = chip_labels[1:]
                        if rest:
                            ui.chip(f"+{len(rest)}", color=None).props(
                                "dense square size=sm"
                            ).classes("colophon-tag-chip colophon-tag-more").tooltip(
                                " · ".join(rest)
                            )
            if actions is not None:
                item.classes("book-row-wrap")
                with ui.row().classes("book-row-actions"):
                    actions()

    def _update_list_footer() -> None:
        el = _list_footer["el"]
        if el is None:
            return
        n, total = _list_view["rendered"], len(_list_view["books"])
        if n < total:
            el.set_text(f"Showing {n} of {total}; scroll for more")
            el.set_visibility(True)
        else:
            el.set_visibility(False)

    def _keep_edition(book) -> None:
        controller.keep_edition(book)
        ui.notify(f"Kept the edition for {book.title}")
        repaint(list=True, nav=True)

    def _edition_actions(book) -> None:
        name_control(
            ui.button("Find another edition", icon="travel_explore", on_click=lambda: compare_dialog(
                controller, book, show_detail=show_detail, other_editions=True,
                refresh_list=lambda: repaint(list=True, nav=True, status=True),
            )).props("outline dense no-caps"),
            f"Find another edition of {book.title}")
        name_control(
            ui.button("Keep edition", icon="done", on_click=lambda: _keep_edition(book)).props(
                "flat dense no-caps"),
            f"Keep edition for {book.title}")

    def _edition_lookup() -> None:
        """Offer to ask for the lengths not known yet. Asking sends IDs out, so it waits for a click."""
        ids = controller.editions_to_look_up()
        if not ids:
            return
        with ui.column().classes("w-full q-pa-sm gap-2") as box:
            box.props["data-row"] = "edition-lookup"   # focus goes to the first book once it is gone
            ui.label(
                "Compares each book's length with the edition its Audible ID names. A large difference "
                "can mean the ID belongs to another recording. Looking up a length sends the ID to "
                "Audnexus."
            ).classes("text-body2")
            button = ui.button(f"Look up {len(ids)} length{'' if len(ids) == 1 else 's'}",
                               icon="travel_explore").props("outline no-caps")
            status = ui.label().classes("text-caption colophon-muted").props("role=status")

        def _progress(done: int, total: int) -> None:
            if not status.is_deleted:
                status.set_text(f"Looked up {done} of {total}")

        async def _run() -> None:
            with busy(button):
                result = await controller.look_up_editions(progress=_progress)
            if result.unavailable:
                ui.notify(f"{result.unavailable} could not be looked up. Try again in a few minutes.",
                          type="warning")
            repaint(list=True, nav=True)

        button.on_click(single_flight(_run))

    def _render_more(upto: int = 0) -> None:
        books = _list_view["books"]
        start = _list_view["rendered"]
        end = min(max(start + _PAGE, upto), len(books))
        if start >= end or _list_el["el"] is None:
            return
        editions = scope["kind"] == "check_edition"
        notes = controller.edition_notes(books[start:end]) if editions else {}
        with _list_el["el"]:
            for book in books[start:end]:
                if scope["kind"] == "check_quality":
                    notes[book.id] = _mixed_quality(book)
                _build_row(book, note=notes.get(book.id),
                           actions=partial(_edition_actions, book) if editions else None)
        _list_view["rendered"] = end
        _update_list_footer()

    def _ensure_rendered(book_id: str) -> None:
        """Render forward until book_id's row exists (focus/open beyond page 1)."""
        ids = [b.id for b in _list_view["books"]]
        if book_id not in ids:
            return
        idx = ids.index(book_id)
        while _list_view["rendered"] <= idx and _list_view["rendered"] < len(_list_view["books"]):
            _render_more()

    def _on_list_scroll(e) -> None:
        if e.vertical_percentage <= 0.85:
            return
        if _list_view["rendered"] < len(_list_view["books"]):
            _render_more()
        elif _queue_view["rendered"] < len(_queue_view["pending"]):
            _render_queue_more()

    def _on_detail_scroll(e) -> None:
        # Remember where the detail pane is scrolled so book navigation can restore it.
        _detail_view["scroll"] = e.vertical_position

    def _render_nav_more() -> None:
        pending = _nav_view["pending"]
        start = _nav_view["rendered"]
        end = min(start + _NAV_PAGE, len(pending))
        if start >= end or _nav_view["el"] is None:
            return
        with _nav_view["el"]:
            for render in pending[start:end]:
                render()
        _nav_view["rendered"] = end

    def _on_nav_scroll(e) -> None:
        if e.vertical_percentage > 0.85 and _nav_view["rendered"] < len(_nav_view["pending"]):
            _render_nav_more()

    def refresh_list() -> None:
        with span("list render"):
            _refresh_list()
        with list_container:   # the control that asked for this may have been in the old list
            ui.run_javascript("window.colophonRestoreFocus?.()")

    def _refresh_list() -> None:
        list_container.clear()
        row_elements.clear()
        row_checks.clear()
        was_rendered = _queue_view["rendered"]
        _queue_view.update(pending=[], rendered=0, entries=[])
        if not controller.library_tree_warm():
            with list_container:
                skeleton_rows(8)
            _ensure_warm()
            return
        if scope["kind"] == "queue":
            _render_queue(was_rendered)
            return
        _queue_view.update(open=set(), sig=None)
        books = _visible_books()
        # As in the Queue: after an action on the same list, draw as many rows as before (up to a limit)
        # and leave the scroll alone, so the book that gets focus is there and in view.
        sig = (*_list_signature(), view["sort"])
        same_view = sig == _list_view["sig"]
        was_shown = min(_list_view["rendered"], _KEEP_ROWS) if same_view else 0
        _list_view.update(books=books, rendered=0, sig=sig)
        _sync_deselect_btn()   # the visible set changed -> re-label deselect (visible vs all)
        with list_container:
            if scope["kind"] == "check_edition":
                _edition_lookup()
            if not books:
                if scope["kind"] == "check_edition":
                    if not controller.editions_to_look_up():
                        with empty_state("done_all", "No editions to check"):
                            pass
                elif book_filter["text"].strip():
                    with empty_state(
                        "search_off", "No books match your filter",
                        "Try a different term, or clear the filter to see everything in view.",
                    ):
                        pass
                else:
                    with empty_state(
                        "auto_stories", "No books here yet",
                        "Scan a folder and Colophon reads each audiobook's metadata, lines "
                        "them up, and lets you review before anything is written.",
                    ):
                        ui.button("Scan a folder", icon="radar", on_click=_do_scan).props(
                            "unelevated no-caps"
                        )
                _list_el["el"] = None
                _list_footer["el"] = None
                return
            _list_el["el"] = ui.list().props("separator dense").classes("w-full")
            _list_footer["el"] = ui.label().classes("text-caption colophon-muted q-pa-sm")
        _render_more(upto=was_shown)
        if not same_view and list_scroll is not None:
            list_scroll.scroll_to(percent=0.0)

    def _render_queue(was_rendered: int = 0) -> None:
        """The Queue scope: cause groups, not books. A lone book with its own cause is a normal row
        with the reason under its byline; any other group is a collapsed header that lists its
        books as normal rows when opened, so bulk selection works on a cause's books as it does
        anywhere else. A folder cause offers Review folder (the Tree view focused on it).

        A repaint under the same scope and filters (an action: Space, Mark ready, Match) keeps the
        open groups open, as many groups rendered and the scroll where it was; a new scope or filter
        starts closed at the top."""
        queue = controller.review_queue(_queue_candidates())
        sig = _list_signature()
        same_view = sig == _queue_view["sig"]
        if not same_view:
            _queue_view.update(open=set(), sig=sig)
            was_rendered = 0
        # Distinct queued books, for the selection helpers. rendered == len keeps the book-row
        # windowing (_render_more, _ensure_rendered, the scroll handler) out of queue mode; the
        # queue windows its own entries below.
        queued = list({b.id: b for g in queue.groups for b in g.books}.values())
        _list_view.update(books=queued, rendered=len(queued), sig=None)
        _sync_deselect_btn()
        with list_container:
            if not queue.groups:
                if _filters_active():
                    with empty_state(
                        "search_off", "No queued books match your filters",
                        "Clear the filters to see the whole queue.",
                    ):
                        pass
                else:
                    with empty_state(
                        "task_alt", "Nothing needs you",
                        "Every book is settled or waiting on a bulk step: Match, then Persist.",
                    ):
                        pass
                _list_el["el"] = None
                _list_footer["el"] = None
                return
            _list_el["el"] = ui.list().props("separator dense").classes("w-full")
            _list_footer["el"] = ui.label().classes("text-caption colophon-muted q-pa-sm")
        _queue_view["pending"] = [lambda g=g: _render_queue_group(g) for g in queue.groups]
        _render_queue_more(upto=was_rendered)
        if not same_view and list_scroll is not None:
            list_scroll.scroll_to(percent=0.0)

    def _render_queue_more(upto: int = 0) -> None:
        pending = _queue_view["pending"]
        start = _queue_view["rendered"]
        end = min(max(start + _PAGE, upto), len(pending))
        if start >= end or _list_el["el"] is None:
            return
        with _list_el["el"]:
            for render in pending[start:end]:
                render()
        _queue_view["rendered"] = end
        footer = _list_footer["el"]
        if footer is not None:
            footer.set_text(f"Showing {end} of {len(pending)} causes; scroll for more")
            footer.set_visibility(end < len(pending))

    async def _use_group_folder_name(path: Path, button) -> None:
        """The queue group's fix for a folder-name conflict. The open book, if any, may sit under
        the folder, so the detail pane follows it through the re-derive."""
        opened = detail_pane.current().book_id
        follow = controller.get_book(opened) if opened else None
        await _accept_folder_name(
            button, path.name, lambda: controller.accept_folder_name(path), follow)

    def _keep_repeat(group) -> None:
        controller.dismiss_repeat(group.books, group.dismiss_key)
        ui.notify(f"Kept as separate books: {group.books[0].title}")
        repaint(list=True, nav=True, status=True)

    def _group_actions(group) -> None:
        """What settles a group, then a way to look at its folder. Names are set directly: in a props
        string, a quote in a folder name could add a ':prop', which NiceGUI evaluates as JavaScript."""
        if group.dismiss_key:
            title = group.books[0].title
            # Removing a copy is left to the book itself, where its files are in view.
            if group.kind == "parts" and controller.can_combine(group.books):
                name_control(
                    ui.button("Combine", icon="merge", on_click=lambda: combine_folder_dialog(
                        controller, group.cause.path,
                        on_done=lambda: repaint(list=True, nav=True, status=True),
                    )).props("outline dense no-caps"),
                    f"Combine the parts of {title} into one book")
            keep = "Keep both" if len(group.books) == 2 else "Keep all"
            name_control(
                ui.button(keep, icon="done", on_click=lambda: _keep_repeat(group)).props(
                    "flat dense no-caps"),
                f"{keep} entries for {title}")
        if group.cause.kind != "folder":
            return
        path = group.cause.path
        if group.phrase == FOLDER_NAME_PHRASE:
            name_btn = ui.button(f'Use "{path.name}"', icon="drive_file_rename_outline").props(
                "outline dense no-caps")
            name_control(name_btn, f"Use the folder name {path.name} as the author")
            name_btn.on_click(lambda: _use_group_folder_name(path, name_btn))
            name_btn.tooltip("Make the folder's name the author of every book under it")
        name_control(
            ui.button("Review folder", icon="account_tree",
                      on_click=lambda: ui.navigate.to(folder_tree_url(path))).props("flat dense no-caps"),
            f"Review folder {path.name}").tooltip(str(path))

    def _render_queue_group(group) -> None:
        if group.cause.kind == "book" and len(group.books) == 1:
            _queue_view["entries"].append((group, None))
            _build_row(group.books[0], note=group.phrase)
            return
        key = (group.kind, group.phrase, group.cause)
        _queue_view["entries"].append((group, key))
        is_open = key in _queue_view["open"]
        icon, color = _QUEUE_ICON[group.kind]
        # The expansion is only the header. Its buttons and rows sit beside it, because the header is
        # itself a button and a screen reader cannot reach buttons inside one.
        with ui.element("div").classes("w-full colophon-queue-group").props("role=listitem") as box:
            box.props["data-row"] = repr(key)
            exp = ui.expansion(value=is_open).classes("w-full")
            exp.props["toggle-aria-label"] = group.label
            with exp.add_slot("header"):
                ui.icon(icon, color=color, size="1.25rem")
                ui.label(group.label).classes("col queue-group-label")
            if group.dismiss_key or group.cause.kind == "folder":
                with ui.row().classes("queue-group-actions"):
                    _group_actions(group)
            rows = ui.list().props("separator dense").classes("w-full")
        rows.set_visibility(is_open)
        # A group's rows are built on first open, not up front: a big folder cause can hold
        # hundreds of books, and every collapsed row would still cost its DOM.
        built = {"done": False}

        def _fill() -> None:
            if built["done"]:
                return
            built["done"] = True
            notes = repeat_notes(group.books) if group.dismiss_key else [None] * len(group.books)
            with rows:
                for b, note in zip(group.books, notes, strict=True):
                    _build_row(b, note=note)

        def _toggled(e) -> None:
            if e.value:
                _queue_view["open"].add(key)
                _fill()
            else:
                _queue_view["open"].discard(key)
            rows.set_visibility(e.value)

        if is_open:
            _fill()
        exp.on_value_change(_toggled)

    # --- keyboard navigation ---
    def _mark_focus(book_id: str) -> None:
        """Tint a book's row as the one the list shortcuts act on."""
        old = focus["id"]
        focus["id"] = book_id
        for item in row_elements.get(old, []) if old else []:
            item.classes(remove="book-row-focused")
        for item in row_elements.get(book_id, []):
            item.classes(add="book-row-focused")

    def _set_focus(book_id: str) -> None:
        """Move to a book row: tint it, give it the browser's focus, scroll it into view, and open the
        book in Details."""
        _ensure_rendered(book_id)
        _mark_focus(book_id)
        ui.run_javascript(f"window.colophonFocusRow?.({json.dumps(book_id)})")
        # Not `_open_book`: in a narrow window that would swap the list for Details on every j or k.
        # A click and Enter do that.
        _render_pane(detail_pane.open(book_id))

    def _queue_nav_ids() -> list[str]:
        """The Queue's focusable books in display order: rendered lone rows and the rows of open
        groups, each book once. Books in closed or not-yet-rendered groups have no visible row."""
        ids: list[str] = []
        for group, key in _queue_view["entries"]:
            if key is None:
                ids.append(group.books[0].id)
            elif key in _queue_view["open"]:
                ids.extend(b.id for b in group.books)
        return list(dict.fromkeys(ids))

    def _nav_focus(delta: int) -> None:
        if scope["kind"] == "queue":
            ids = _queue_nav_ids()
        else:
            ids = [b.id for b in _visible_books()]
        new = _move_focus(ids, focus["id"], delta)
        if new is not None:
            _set_focus(new)

    def _toggle_focused() -> None:
        book_id = focus["id"]
        if not book_id:
            return
        _toggle_book(book_id, book_id not in selected_ids)

    def _on_key(e) -> None:
        # NiceGUI's `ignore` list keeps these keys from firing while a text
        # field/button is focused.
        key, action, mods = e.key, e.action, e.modifiers
        if mods.ctrl or mods.alt or mods.meta:
            return
        # "/" focuses the filter; act on keyup so the slash isn't typed into it.
        if action.keyup and key.name == "/":
            if refs["filter"] is not None:
                refs["filter"].run_method("focus")
            return
        if not action.keydown:
            return
        if key.arrow_down or key.name == "j":
            _nav_focus(1)
        elif key.arrow_up or key.name == "k":
            _nav_focus(-1)
        elif key.space and not action.repeat:
            _toggle_focused()
        elif key.enter and not action.repeat and focus["id"]:
            _open_book(focus["id"])

    # --- parse from filename ---
    def _parse_dialog() -> None:
        books = _selected_books()
        if not books:
            ui.notify("Select one or more books first")
            return
        initial_pattern = controller.ctx.config.filename_template or "$Author - $Title"
        chosen: dict[str, bool] = {}

        with modal("Parse from filename") as dialog, ui.card().classes("w-full").style("max-width: 720px"):
            ui.label("Parse from filename").classes("text-h6")
            ui.label(f"Applies to {len(books)} selected book(s).").classes(
                "text-caption colophon-muted"
            )

            # Field key: the $Tokens that can appear in a parse pattern.
            with ui.row().classes("items-center q-gutter-xs q-mt-xs"):
                ui.label("Fields:").classes("text-caption colophon-muted")
                for tok in PARSE_TOKENS:
                    badge = outline_badge(f"${tok.name}", "neutral")
                    if tok.field is None:  # $Skip
                        badge.tooltip("Matches and discards a run")

            pattern_input = ui.input("Pattern", value=initial_pattern).props(
                "dense clearable"
            ).classes("w-full q-mt-sm")
            ui.label(
                "[ ... ] conditional groups are only for organize patterns, not parsing."
            ).classes("text-caption colophon-muted")
            # Quick-pick recent patterns from a dropdown; managed (removed) in Settings.
            attach_history_menu(
                pattern_input, controller.ctx.config.recent_filename_templates,
                lambda p: p, lambda p: pattern_input.set_value(p),
                tooltip="Recent patterns",
            )

            fields_row = ui.row().classes("items-center w-full q-gutter-sm q-mt-sm")
            preview_box = ui.column().classes("w-full q-mt-sm")
            apply_btn = ui.button("Apply to selection", icon="done_all")

            def _render_fields(present: list[str]) -> None:
                fields_row.clear()
                with fields_row:
                    if not present:
                        return
                    ui.label("Write:").classes("text-caption colophon-muted self-center")
                    for name in present:
                        chosen.setdefault(name, True)
                        ui.checkbox(name, value=chosen[name]).props("dense").on_value_change(
                            lambda e, n=name: chosen.__setitem__(n, e.value)
                        )

            def _render_preview() -> None:
                preview_box.clear()
                pat = (pattern_input.value or "").strip()
                try:
                    compile_template(pat)
                except ValueError as e:
                    apply_btn.set_enabled(False)
                    with preview_box:
                        ui.label(f"Invalid pattern: {e}").classes("text-caption text-negative")
                    _render_fields([])
                    return
                # Fields the pattern can produce, in pattern order ($Skip excluded).
                present = _placeholder_fields(pat)
                _render_fields(present)
                apply_btn.set_enabled(bool(present))
                matched = 0
                with preview_box:
                    with ui.scroll_area().props("tabindex=0").classes("w-full").style("max-height: 32vh"):
                        with ui.list().props("dense").classes("w-full"):
                            for b in books:
                                parsed = controller.preview_filename_parse(b, pat)
                                if parsed:
                                    matched += 1
                                # What apply would actually write (shares the
                                # controller's logic, so preview cannot mislead).
                                effective = controller.filename_parse_updates(b, pat, set(present))
                                with ui.item():
                                    with ui.item_section():
                                        ui.item_label(controller.book_filename(b)).classes("ellipsis")
                                        if not parsed:
                                            ui.item_label("no match").props("caption").classes(
                                                "colophon-muted"
                                            )
                                        elif effective:
                                            shown = ", ".join(f"{k}={v}" for k, v in effective.items())
                                            ui.item_label(shown).props("caption")
                                        else:
                                            ui.item_label("(no fields to write)").props(
                                                "caption"
                                            ).classes("colophon-muted")
                    ui.label(f"{matched} of {len(books)} filename(s) match").classes(
                        "text-caption colophon-muted"
                    )

            def _on_pattern_change() -> None:
                _render_preview()

            pattern_input.on_value_change(lambda _e: _on_pattern_change())

            def _apply() -> None:
                pat = (pattern_input.value or "").strip()
                fields = {n for n, on in chosen.items() if on}
                if not fields:
                    ui.notify("Select at least one field to write")
                    return
                try:
                    n = controller.apply_filename_parse(books, pat, fields)
                except ValueError as e:
                    ui.notify(f"Invalid pattern: {e}", type="negative")
                    return
                controller.record_filename_template(pat)
                ui.notify(f"Parsed and wrote fields to {n} of {len(books)} book(s)")
                _close()

            def _close() -> None:
                # Defer view refresh until close so rebuilding list_container can't
                # tear down this dialog while it is still open.
                dialog.close()
                repaint(nav=True, middle=True, status=True)
                if selected_ids:
                    _after_select()

            with ui.row().classes("w-full justify-end q-gutter-sm q-mt-md"):
                ui.button("Cancel", on_click=dialog.close).props("flat")
                apply_btn.on_click(_apply)

            _render_preview()
        dialog.open()

    def _reidentify_dialog() -> None:
        """Re-identify the selected books with a chosen filename pattern: clears their
        folder/filename-derived fields and re-derives them from the pattern. Manual edits and
        matched data are kept. A preview shows how the pattern parses each selection filename."""
        books = _selected_books()
        if not books:
            ui.notify("Select one or more books first")
            return
        initial = controller.ctx.config.filename_template or "$Author - $Title"

        with modal("Re-identify from filename") as dialog, ui.card().classes("w-full").style("max-width: 720px"):
            ui.label("Re-identify from filename").classes("text-h6")
            ui.label(
                f"Re-reads {len(books)} selected book(s) with the pattern below. Your manual edits "
                "and matched data are kept."
            ).classes("text-caption colophon-muted")
            with ui.row().classes("items-center q-gutter-xs q-mt-xs"):
                ui.label("Fields:").classes("text-caption colophon-muted")
                for tok in PARSE_TOKENS:
                    badge = outline_badge(f"${tok.name}", "neutral")
                    if tok.field is None:  # $Skip
                        badge.tooltip("Matches and discards a run")

            pattern_input = ui.input("Pattern", value=initial).props(
                "dense clearable").classes("w-full q-mt-sm")
            attach_history_menu(
                pattern_input, controller.ctx.config.recent_filename_templates,
                lambda p: p, lambda p: pattern_input.set_value(p), tooltip="Recent patterns",
            )
            preview_box = ui.column().classes("w-full q-mt-sm")
            apply_btn = ui.button("Re-identify", icon="refresh")

            def _render_preview() -> None:
                preview_box.clear()
                pat = (pattern_input.value or "").strip()
                try:
                    compile_template(pat)
                except ValueError as e:
                    apply_btn.set_enabled(False)
                    with preview_box:
                        ui.label(f"Invalid pattern: {e}").classes("text-caption text-negative")
                    return
                apply_btn.set_enabled(True)
                matched = 0
                with preview_box:
                    with ui.scroll_area().props("tabindex=0").classes("w-full").style("max-height: 32vh"):
                        with ui.list().props("dense").classes("w-full"):
                            for b in books:
                                parsed = controller.preview_filename_parse(b, pat)
                                if parsed:
                                    matched += 1
                                with ui.item(), ui.item_section():
                                    ui.item_label(controller.book_filename(b)).classes("ellipsis")
                                    if parsed:
                                        ui.item_label(
                                            ", ".join(f"{k}={v}" for k, v in parsed.items())
                                        ).props("caption")
                                    else:
                                        ui.item_label("no match").props("caption").classes(
                                            "colophon-muted")
                    ui.label(f"{matched} of {len(books)} filename(s) match").classes(
                        "text-caption colophon-muted")

            pattern_input.on_value_change(lambda _e: _render_preview())

            async def _apply() -> None:
                pat = (pattern_input.value or "").strip()
                try:
                    compile_template(pat)
                except ValueError as e:
                    ui.notify(f"Invalid pattern: {e}", type="negative")
                    return
                apply_btn.props("loading=true")
                try:
                    n = await asyncio.to_thread(controller.reidentify, books, template=pat)
                finally:
                    apply_btn.props(remove="loading")
                ui.notify(f"Re-identified {n} book(s)")
                dialog.close()
                repaint(nav=True, middle=True, status=True)

            with ui.row().classes("w-full justify-end q-gutter-sm q-mt-md"):
                ui.button("Cancel", on_click=dialog.close).props("flat")
                apply_btn.on_click(_apply)
            _render_preview()
        dialog.open()

    # --- navigator ---
    def _nav_item(
        label: str, icon: str, active: bool, on_click, color: str | None = None, *,
        checkbox=None, menu=None,
    ) -> None:
        with ui.item(on_click=on_click).props("clickable" + (" active" if active else "")):
            if checkbox is not None:
                checked, on_change = checkbox
                with ui.item_section().props("avatar"):
                    name_control(
                        ui.checkbox(value=checked, on_change=on_change), f"Select all books in {label}"
                    )
            with ui.item_section().props("avatar"):
                ui.icon(icon, color=color) if color else ui.icon(icon)
            with ui.item_section():
                ui.item_label(label)
            if menu is not None:
                with ui.item_section().props("side"):
                    # Kebab opens its own menu; click.stop keeps the row's
                    # on_click (scope navigation) from also firing. The menu's
                    # contents are built lazily on first open, not up front:
                    # with thousands of author/series rows, eagerly constructing
                    # every (almost never opened) menu dominated nav render time.
                    with ui.button(icon="more_vert").props(
                        'flat dense round size=sm aria-label="Node actions"'
                    ).tooltip("Node actions").on("click.stop", lambda: None):
                        node_menu = ui.menu()
                        built = {"done": False}

                        def _populate(_=None, m=node_menu, build=menu, built=built) -> None:
                            if built["done"]:
                                return
                            built["done"] = True
                            with m:
                                build()

                        node_menu.on("before-show", _populate)

    def _entity_menu(kind: str, name: str, aliases: dict[tuple[str, str], str]) -> None:
        """Populate the kebab menu for an author/series/franchise nav node:
        Rename, Merge into, and (when this node is an alias target) Unmerge entries.
        `aliases` is the live alias map, fetched once per refresh by the caller."""

        def _after_alias(canonical: str | None) -> None:
            # An alias change can move books in/out of the scoped node. If the scoped
            # node was just aliased away (merge/rename), follow it to the canonical so
            # the main pane doesn't strand on a now-missing scope; otherwise just
            # re-render (and refresh the books pane when this kind is in scope).
            if canonical and scope["kind"] == kind and scope["key"] == name:
                _set_scope(kind, canonical)
            elif scope["kind"] == kind:
                repaint(nav=True, middle=True)
            else:
                repaint(nav=True)

        def _apply_alias(value: str | None, dialog) -> None:
            canonical = (value or "").strip()
            if not canonical:  # never write an empty canonical name
                return
            controller.set_entity_alias(kind, name, canonical)
            dialog.close()
            _after_alias(canonical)

        def _clear_alias(source_key: str) -> None:
            controller.clear_entity_alias(kind, source_key)
            _after_alias(None)

        def _rename() -> None:
            with modal("Rename entity") as dlg, ui.card().classes("w-80"):
                ui.label("Rename entity").classes("text-subtitle1")
                name_in = ui.input("Name", value=name).props("dense").classes("w-full")
                with ui.row().classes("w-full justify-end q-gutter-sm q-mt-sm"):
                    ui.button("Cancel", on_click=dlg.close).props("flat")
                    ui.button(
                        "Rename", icon="edit",
                        on_click=lambda: _apply_alias(name_in.value, dlg),
                    )
            dlg.open()

        def _merge() -> None:
            with modal("Merge into") as dlg, ui.card().classes("w-80"):
                ui.label("Merge into").classes("text-subtitle1")
                ui.label(f"Merge '{name}' into another entity.").classes(
                    "text-caption colophon-muted"
                )
                target_in = ui.input("Target name", placeholder="Target name").props(
                    "dense"
                ).classes("w-full")
                with ui.row().classes("w-full justify-end q-gutter-sm q-mt-sm"):
                    ui.button("Cancel", on_click=dlg.close).props("flat")
                    ui.button(
                        "Merge", icon="merge",
                        on_click=lambda: _apply_alias(target_in.value, dlg),
                    )
            dlg.open()

        ui.menu_item("Rename…", on_click=_rename)
        ui.menu_item("Merge into…", on_click=_merge)

        async def _reevaluate() -> None:
            result = await asyncio.to_thread(controller.reevaluate_entity, kind, name)
            ui.notify(f"Re-evaluated: {result.changes.summary()}")
            repaint(nav=True, middle=True)

        ui.menu_item("Re-evaluate", on_click=_reevaluate)
        # Sources currently aliased to THIS node can be reset (unmerged).
        aliased = [
            src_key
            for (k, src_key), canonical in aliases.items()
            if k == kind and _name_key(canonical) == _name_key(name)
        ]
        if aliased:
            ui.separator()
            for src_key in sorted(aliased):
                ui.menu_item(
                    f"Unmerge {src_key}", on_click=lambda s=src_key: _clear_alias(s)
                )

    def refresh_nav() -> None:
        nav_container.clear()
        if not controller.library_tree_warm():
            with nav_container:
                skeleton_rows(6)
            _ensure_warm()
            return
        full = controller.library_tree()
        conditions = parse_query(book_filter["text"])
        if conditions or folder_filter["path"] is not None:
            # Narrow the navigator to the same books the list shows (folder ∧ text), so the two
            # panels never disagree. `visible` is the shared match set; None means no active filter.
            visible = {b.id for b in full.all_books if _in_folder(b) and _matches_filter(b, conditions)}
            tree = controller.navigator_view(visible)
        else:
            tree = full
        nav_aliases = controller.ctx.aliases.all()  # fetched once for every node's kebab
        kind, key = scope["kind"], scope["key"]
        with nav_container:
            ui.switch(
                "Multiselect", value=view["multiselect"], on_change=lambda e: _set_multiselect(e.value)
            ).props("dense").classes("q-mb-sm")
            ui.toggle(
                {"author": "Author", "series": "Series", "franchise": "Franchise", "phase": "Phase"},
                value=view["group_by"],
                on_change=lambda e: _set_group_by(e.value),
            ).props("dense no-caps").classes("w-full q-mb-sm")
            multiselect = bool(view["multiselect"])

            def _node_checkbox(book_ids: list[str]):
                # (checked, on_change) for a navigator entry when multiselect is on;
                # None otherwise. Checked when all of the node's books are selected.
                if not multiselect:
                    return None
                checked = bool(book_ids) and all(i in selected_ids for i in book_ids)
                return (checked, lambda e, ids=book_ids: _toggle_node(ids, e.value))

            if multiselect:
                with ui.row().classes("items-center q-gutter-xs q-pb-xs"):
                    ui.button(
                        "Select all", icon="done_all",
                        on_click=lambda: _select_all([b.id for b in _books_for_scope()]),
                    ).props("flat dense no-caps")
                    ui.button("Deselect all", icon="remove_done", on_click=_deselect_all).props(
                        "flat dense no-caps"
                    ).set_enabled(bool(selected_ids))
            # Authors/series shown are limited to those with books in the active
            # folder filter (when one is set), mirroring the filtered Books list.
            # The header items (All / Queue / Check matches / phase groups) are few and render up
            # front. The author/series/franchise rows can number in the thousands and dominate
            # render time, so each becomes a render closure in `nav_pending`, windowed onto the
            # scroll area exactly like the book list — a slice now, the rest on scroll.
            nav_pending: list = []
            with ui.list().props("dense").classes("w-full") as nav_list:
                all_label = "All books in folder" if folder_filter["path"] else "All books"
                _nav_item(all_label, "library_books", kind == "all", lambda: _set_scope("all", None))
                scoped = _queue_candidates()
                queue = controller.review_queue(scoped)
                if queue.book_count:
                    queued_ids = list(dict.fromkeys(b.id for g in queue.groups for b in g.books))
                    _nav_item(
                        f"Queue ({queue.book_count})", "inbox", kind == "queue",
                        lambda: _set_scope("queue", None),
                        color="negative" if any(g.kind == "blocked" for g in queue.groups) else "warning",
                        checkbox=_node_checkbox(queued_ids),
                    )
                to_check = controller.books_to_check_matches(scoped)
                if to_check:
                    _nav_item(
                        f"Check matches ({len(to_check)})", "rule", kind == "check_matches",
                        lambda: _set_scope("check_matches", None),
                        checkbox=_node_checkbox([b.id for b in to_check]),
                    )
                mixed = controller.books_to_check_quality(scoped)
                if mixed:
                    _nav_item(
                        f"Check audio quality ({len(mixed)})", "graphic_eq", kind == "check_quality",
                        lambda: _set_scope("check_quality", None),
                        checkbox=_node_checkbox([b.id for b in mixed]),
                    )
                other_edition = controller.books_to_check_edition(scoped)
                if other_edition or kind == "check_edition" or controller.editions_to_look_up():
                    _nav_item(
                        f"Check edition ({len(other_edition)})" if other_edition else "Check edition",
                        "record_voice_over", kind == "check_edition",
                        lambda: _set_scope("check_edition", None),
                        checkbox=_node_checkbox([b.id for b in other_edition]) if other_edition else None,
                    )
                if view["group_by"] == "phase":
                    universe = [b for b in tree.all_books if _in_folder(b)]
                    membership = controller.phase_membership(universe)
                    for phase in Phase:
                        group = membership[phase]
                        _nav_item(
                            f"{_PHASE_LABELS[phase]} ({len(group)})",
                            _PHASE_ICONS[phase],
                            kind == "phase" and key == phase.value,
                            lambda p=phase: _set_scope("phase", p.value),
                            checkbox=_node_checkbox([b.id for b in group]),
                        )
                elif view["group_by"] == "series":
                    for s in tree.series:
                        ids = [b.id for b in s.books if _in_folder(b)]
                        if not ids:
                            continue
                        nav_pending.append(
                            lambda s=s, ids=ids: _nav_item(
                                s.name,
                                "collections_bookmark",
                                kind == "series" and key == s.name,
                                lambda n=s.name: _set_scope("series", n),
                                checkbox=_node_checkbox(ids),
                                menu=lambda n=s.name: _entity_menu("series", n, nav_aliases),
                            )
                        )
                elif view["group_by"] == "franchise":
                    for f in tree.franchises:
                        ids = [b.id for b in f.books if _in_folder(b)]
                        if not ids:
                            continue
                        nav_pending.append(
                            lambda f=f, ids=ids: _nav_item(
                                f.name,
                                "hub",
                                kind == "franchise" and key == f.name,
                                lambda n=f.name: _set_scope("franchise", n),
                                checkbox=_node_checkbox(ids),
                                menu=lambda n=f.name: _entity_menu("franchise", n, nav_aliases),
                            )
                        )
                else:
                    for author in tree.authors:
                        aids = list(dict.fromkeys(  # dedup: a book may be in two of this author's series
                            [b.id for s in author.series for b in s.books if _in_folder(b)]
                            + [b.id for b in author.standalone if _in_folder(b)]
                        ))
                        if not aids:
                            continue  # no books from this author in the current folder
                        nav_pending.append(
                            lambda author=author, aids=aids: _nav_item(
                                author.name,
                                "person",
                                kind == "author" and key == author.name,
                                lambda name=author.name: _set_scope("author", name),
                                checkbox=_node_checkbox(aids),
                                menu=lambda n=author.name: _entity_menu("author", n, nav_aliases),
                            )
                        )
                if conditions and view["group_by"] != "phase" and not nav_pending:
                    ui.label("No matches").classes("colophon-muted text-caption q-pa-sm")
            _nav_view["pending"] = nav_pending
            _nav_view["rendered"] = 0
            _nav_view["el"] = nav_list
            _render_nav_more()

    def _update_count() -> None:
        n = len(selected_ids)
        middle_count.text = f"{n} selected" if n else ""
        _sync_deselect_btn()

    def _set_filter(value: str | None) -> None:
        book_filter["text"] = value or ""
        repaint(list=True, nav=True)  # the filter is cross-panel: it narrows the navigator to the same books
        _persist_view()

    def _filter_to(label: str) -> None:
        """Filter the Books list to an exact genre/tag (clicked from a chip)."""
        book_filter["text"] = label
        search = refs.get("filter")
        if search is not None:
            search.set_value(label)
        repaint(list=True, nav=True)
        _render_filter_chips()
        _persist_view()

    def _apply_query(text: str) -> None:
        """Set the filter to `text`, driving the input, the panels, and the chips
        row from the one query string."""
        text = text.strip()
        book_filter["text"] = text
        search = refs.get("filter")
        if search is not None:
            search.set_value(text)  # fires on_value_change -> _set_filter (repaint + persist)
        else:
            _set_filter(text)
        _render_filter_chips()

    def _add_condition(field: str, value: str, *, negated: bool) -> None:
        """Append a builder-produced condition to the current query. Commas in the
        value become OR-alternatives (except for `any`, kept literal); `negated`
        prepends `-`."""
        token = build_token(field, value or "", negated=negated)
        if not token:
            return
        current = book_filter["text"].strip()
        _apply_query(f"{current} {token}" if current else token)

    def _remove_condition(idx: int) -> None:
        """Drop the condition at `idx` (from a chip's remove control) and rewrite the query."""
        conditions = parse_query(book_filter["text"])
        if 0 <= idx < len(conditions):
            del conditions[idx]
            _apply_query(format_query(conditions))

    def _render_filter_chips() -> None:
        """Repaint the removable chip per active condition below the filter input."""
        box = refs.get("filter_chips")
        if box is None:
            return
        box.clear()
        conditions = parse_query(book_filter["text"])
        with box:
            for i, cond in enumerate(conditions):
                value = " or ".join(cond.values)
                text = value if cond.field is None else f"{field_label(cond.field)}: {value}"
                if cond.negated:
                    text = f"not {text}"
                ui.chip(text, removable=True).props("dense outline").classes(
                    "colophon-chip"
                ).on("remove", lambda _e, idx=i: _remove_condition(idx))

    facet_panel: dict = {"open": False}  # the Books toolbar's filter and sort controls

    def _sync_sort() -> None:
        """Name the sort button after the order in force; it has no visible label of its own."""
        name = f"Sort: {_SORT_OPTIONS.get(view['sort'], 'unsorted')}"
        name_control(facet_panel["sort"], name)
        facet_panel["sort_tip"].set_text(name)

    def _sync_facets() -> None:
        """Match the facet panel and its button to the state: the button counts the active facets, so
        a closed panel still says why the list is short."""
        active = sum(1 for value in view["facets"].values() if value)
        button = facet_panel["button"]
        button.set_text(f"Filters ({active})" if active else "Filters")
        button.props["aria-expanded"] = "true" if facet_panel["open"] else "false"
        facet_panel["panel"].set_visibility(facet_panel["open"])

    def _toggle_facets() -> None:
        facet_panel["open"] = not facet_panel["open"]
        _sync_facets()

    def _set_facet(name: str, value) -> None:
        view["facets"][name] = value
        _sync_facets()
        _update_count()
        refresh_list()

    def _set_sort(value: str) -> None:
        view["sort"] = value or "none"
        _sync_sort()
        _update_count()
        refresh_list()

    def _render_middle() -> None:
        middle_title.text = "Books"
        # Show a folder-filter indicator in the Books header.
        middle_filter.clear()
        if folder_filter["path"]:
            folder = Path(str(folder_filter["path"]))
            with middle_filter:
                ui.icon("filter_alt", color="primary")
                ui.label(f"Filtered to {folder.name or folder}").classes(
                    "text-caption text-primary ellipsis"
                ).tooltip(str(folder))
                ui.button(icon="close", on_click=_clear_folder_filter).props(
                    'flat dense round size=sm color=primary aria-label="Clear folder filter"'
                ).tooltip("Clear folder filter")
        # Books toolbar: facet bar + free-text filter + selection controls.
        middle_toolbar.clear()
        with middle_toolbar:
            facet_row = ui.row().classes("items-center w-full q-gutter-xs colophon-facets")
            with facet_row:
                ui.select(
                    _STATE_FILTER_OPTIONS,
                    multiple=True, label="State", value=view["facets"]["state"],
                    on_change=lambda e: _set_facet("state", e.value),
                ).props("dense outlined options-dense").classes("col").style("min-width: 8.5rem")
                ui.select(
                    {"low": "<40", "mid": "40-74", "high": "≥75"},
                    multiple=True, label="Confidence", value=view["facets"]["confidence"],
                    on_change=lambda e: _set_facet("confidence", e.value),
                ).props("dense outlined options-dense").classes("col").style("min-width: 8.5rem")
                id_trust_select = ui.select(
                    {
                        "directory": "Folder (weak)",
                        "filename": "Filename (weak)",
                        "graphing": "Inferred (weak)",
                        "tag": "File tag",
                        "datafile": "Datafile",
                        "manual": "Edited",
                        "match": "Match",
                    },
                    multiple=True, label="ID Trust", value=view["facets"]["id_trust"],
                    on_change=lambda e: _set_facet("id_trust", e.value),
                ).props("dense outlined options-dense").classes("col").style("min-width: 8.5rem")
                with id_trust_select:
                    ui.tooltip(
                        "ID Trust reflects how the book's core identity, its author and "
                        "series, was determined. Everything else builds on it: a match is "
                        "searched using this identity, and manual edits assume it. When the "
                        "identity was only inferred from a folder or file name, the matched "
                        "and edited data resting on it is only as trustworthy as that guess."
                    ).classes("colophon-tip")
                ui.select(
                    {"series": "No series", "cover": "No cover", "ident": "No ASIN/ISBN",
                     "narrator": "No narrator", "year": "No year"},
                    multiple=True, label="Missing", value=view["facets"]["missing"],
                    on_change=lambda e: _set_facet("missing", e.value),
                ).props("dense outlined options-dense").classes("col").style("min-width: 8.5rem")
            with ui.row().classes("items-center w-full no-wrap q-gutter-xs"):
                search = filter_input(
                    _set_filter,
                    placeholder="Filter title, author, series, narrator, or field:value",
                    value=book_filter["text"],
                    aria_label="Filter the library",
                ).classes("col")
                refs["filter"] = search  # so the "/" shortcut can focus it
                with name_control(
                    ui.button(icon="add").props("flat dense round"), "Add a field-scoped filter"
                ) as add_btn:
                    add_btn.classes("colophon-muted").tooltip("Add a field-scoped filter")
                    # A small form, not choices, so it is announced as a dialog and not as a menu.
                    with name_control(ui.menu(), "Add filter").props("role=dialog") as add_menu:
                        with ui.column().classes("q-pa-sm gap-2").style("min-width: 260px"):
                            ui.label("Add filter").classes("text-caption colophon-muted")
                            field_sel = ui.select(
                                {tok: lbl for tok, lbl in FIELDS}, value="title",
                            ).props("dense outlined options-dense").classes("w-full")
                            val_in = ui.input(placeholder="value, or a, b for either").props(
                                "dense outlined"
                            ).classes("w-full")
                            exclude = ui.checkbox("Exclude").props("dense").tooltip(
                                "Match books that do not have this value"
                            )

                            def _submit_condition() -> None:
                                _add_condition(
                                    field_sel.value, val_in.value, negated=bool(exclude.value)
                                )
                                val_in.set_value("")
                                exclude.set_value(False)
                                add_menu.close()

                            val_in.on("keydown.enter", _submit_condition)
                            ui.button("Add", on_click=_submit_condition).props(
                                "dense no-caps unelevated color=primary"
                            ).classes("w-full")
                with ui.icon("help_outline").classes("colophon-muted cursor-pointer"):
                    with ui.tooltip().classes("colophon-tip"):
                        ui.html(
                            "<b>Filter syntax</b><br>"
                            "Type any words to match across the book. Separate rules with "
                            "spaces; every rule must match.<br><br>"
                            "<code>author:sanderson</code> limits a word to one field.<br>"
                            "<code>author:sanderson,jordan</code> matches either value.<br>"
                            "<code>-narrator:kramer</code> excludes matches.<br>"
                            '<code>title:"way of kings"</code> quotes a multi-word value.'
                            "<br><br>"
                            "Fields: title, subtitle, author, narrator, series, franchise, "
                            "publisher, genre, tag, filename, asin, isbn, year, language, "
                            "description."
                        )
            filter_chips = ui.row().classes("items-center w-full q-gutter-xs")
            refs["filter_chips"] = filter_chips
            _render_filter_chips()
            with ui.row().classes("items-center w-full q-gutter-xs"):
                facet_panel["panel"] = facet_row
                facet_panel["button"] = ui.button(
                    "Filters", icon="tune", on_click=_toggle_facets
                ).props("flat dense no-caps").tooltip("Filter by state, confidence, or missing fields")
                _sync_facets()
                sort_button = ui.button(icon="sort").props("flat dense round")
                facet_panel["sort"] = sort_button
                with sort_button:
                    facet_panel["sort_tip"] = ui.tooltip("")
                _sync_sort()
                with sort_button, ui.menu():
                    for sort_key, sort_label in _SORT_OPTIONS.items():
                        ui.menu_item(
                            sort_label, on_click=lambda k=sort_key: _set_sort(k)
                        )
                ui.button("Select all", on_click=_select_visible) \
                    .props("flat dense no-caps").tooltip("Select all books matching the filter")
                refs["deselect_btn"] = ui.button(
                    "Deselect visible", on_click=_deselect_smart
                ).props("flat dense no-caps").tooltip(
                    "Deselect the books matching the filter; once none are visible, deselects all "
                    "(including any hidden by the filter)"
                )
                _sync_deselect_btn()   # label for the current selection
                ui.space()
                ui.button("Parse", icon="data_object", on_click=_parse_dialog) \
                    .props("flat dense no-caps").tooltip(
                        "Parse fields from the selected books' filenames"
                    )
        _update_count()
        refresh_list()

    def _set_group_by(value: str) -> None:
        view["group_by"] = value
        scope["kind"], scope["key"] = "all", None  # reset scope when switching grouping
        refresh_nav()
        _render_middle()
        _persist_view()

    def _set_multiselect(on: bool) -> None:
        # The navigator's Multiselect switch only toggles author/series-node
        # checkboxes; per-book selection in the Books pane is always available, so
        # toggling it must not disturb the current selection.
        view["multiselect"] = on
        refresh_nav()
        _persist_view()

    def _set_scope(kind: str, key) -> None:
        scope["kind"], scope["key"] = kind, key
        refresh_nav()
        _render_middle()
        _show_pane("books")
        _persist_view()

    def _clear_folder_filter() -> None:
        folder_filter["path"] = None
        refresh_nav()  # author/series list returns to the full library
        _render_middle()
        _persist_view()

    def _render_pane(pane: Pane) -> None:
        """Put the Details column into the state the model asked for."""
        if pane.is_bulk:
            show_bulk()
        else:
            show_detail(pane.book_id or "")

    def _after_select() -> None:
        """The selection moved; the pane follows it."""
        _render_pane(detail_pane.selection_changed())

    def _show_pane(name: str) -> None:
        """Choose the pane a narrow window shows. A wide window shows all three and ignores this."""
        narrow["pane"] = name
        row = narrow["row"]
        if row is not None:
            row.classes(remove=" ".join(f"show-{key}" for key in _PANES), add=f"show-{name}")
        for key, button in narrow["buttons"].items():
            button.props["aria-pressed"] = "true" if key == name else "false"

    def _skip_to_books() -> None:
        """Finish the skip link in a narrow window. The link itself cannot focus the list while
        another pane is showing, so focus it again once it is visible."""
        if narrow["pane"] == "books":
            return
        _show_pane("books")
        ui.run_javascript(
            "requestAnimationFrame(() => requestAnimationFrame("
            "() => document.getElementById('colophon-books').focus()))"
        )

    def _open_book(book_id: str) -> None:
        """Explicitly open one book — a row click, a deep link, an action on that book. Outranks a
        live bulk selection, because the user asked for this book."""
        _render_pane(detail_pane.open(book_id))
        _show_pane("details")

    def _toggle_node(book_ids: list[str], on: bool) -> None:
        # Multiselect operates on navigator entries (authors/series): checking a
        # node selects all of its books for bulk actions.
        if on:
            selected_ids.update(book_ids)
        else:
            selected_ids.difference_update(book_ids)
        repaint(list=True, status=True)
        _update_count()
        _after_select()
        _persist_view()

    async def _undo() -> None:
        if await asyncio.to_thread(controller.undo_last):
            ui.notify("Undid last change")
        else:
            ui.notify("Nothing to undo")
        _refresh_all_and_details()

    def refresh_status() -> None:
        status_container.clear()
        stats = controller.dashboard_stats()
        with status_container:
            ui.icon("library_books").classes("colophon-muted")
            ui.label(f"{stats.get('total', 0)} books").classes("text-caption")
            for state, label, color in _STATUS_BADGES:
                count = stats.get(state, 0)
                if count:
                    ui.badge(f"{label} {count}").props(f"color={color}").tooltip(
                        state_description(BookState(state))
                    )
            ui.space()
            if selected_ids:
                ui.label(f"{len(selected_ids)} selected").classes("text-caption colophon-muted")
                ui.button(
                    "Clear all selected", icon="clear_all", on_click=_clear_selection,
                ).props("flat dense").tooltip("Deselect every book, including any outside the current view")
            ui.button("Undo", icon="undo", on_click=single_flight(_undo)).props("flat dense")

    # Set when the header pipeline stepper is built (below); called on every global refresh so the
    # per-stage counts stay current after a scan / match / persist.
    _stepper_refresh: dict[str, object] = {"fn": lambda: None}

    def repaint(
        *, nav: bool = False, middle: bool = False, list: bool = False,
        status: bool = False, detail_book_id: str | None = None,
    ) -> None:
        """The single Library repaint path. Each flag rebuilds exactly one pane, so a
        mutation declares its blast radius and cannot silently skip a pane. Heavy panes
        rebuild through their existing (windowed) functions; a cold derivation renders a
        skeleton and derives off-thread (handled inside the list/nav refreshers)."""
        if nav:
            refresh_nav()
        if middle:
            _render_middle()
        if list:
            refresh_list()
        if status:
            refresh_status()
        if detail_book_id is not None:
            _render_pane(detail_pane.open(detail_book_id))
        _stepper_refresh["fn"]()
        # A repaint refreshes the bulk editor with the mutation's results. It must not stomp a book
        # the user deliberately opened, which is why it asks the model rather than counting.
        if detail_book_id is None and detail_pane.current().is_bulk:
            show_bulk()

    def _rerun_notify(result: RerunResult) -> None:
        """Report a re-run and, crucially, which downstream phases were left stale."""
        msg = f"Re-ran {state_panel.phase_label(result.ran)} for {result.book_count} book(s)"
        if result.staled:
            names = ", ".join(state_panel.phase_label(p) for p in Phase if p in result.staled)
            msg += f" — {names} marked stale"
        ui.notify(msg)
        if result.failed:
            ui.notify(f"{result.failed} failed — see their timeline", type="negative")

    def _refresh_all() -> None:
        with span("refresh_all"):
            repaint(nav=True, middle=True, status=True)

    def _refresh_all_and_details() -> None:
        """Refresh everything after a change that may have reached the open book. Its editor holds
        a copy of the book, so a later save would write the old values back. Text typed but not
        saved yet is put back into the new editor."""
        _refresh_all()
        pane = detail_pane.current()
        if pane.book_id is None:
            return
        unsaved = editor_state["unsaved"]
        typed = unsaved() if unsaved is not None and editor_state["book_id"] == pane.book_id else {}
        _render_pane(pane)
        inputs = editor_state["inputs"]
        if inputs is not None and editor_state["book_id"] == pane.book_id:
            for field, value in typed.items():
                inputs[field].set_value(value)

    # --- async actions ---
    def _ui_safe(fn) -> None:
        """Run a UI update, swallowing the RuntimeError NiceGUI raises when the
        browser client has disconnected (its elements are gone). Without this, a
        long action whose client drops mid-run would dump a traceback from the
        post-action notify/refresh."""
        try:
            fn()
        except RuntimeError:
            logger.info("skipped a UI update; the client appears to have disconnected")

    _warming = {"active": False}

    async def _warm_tree() -> None:
        """Derive library_tree off the event loop, then repaint the heavy panes and the
        toolbar count now that the cache is warm."""
        try:
            await asyncio.to_thread(controller.library_tree)  # under the store lock, off-loop
        finally:
            _warming["active"] = False
        _ui_safe(lambda: repaint(nav=True, middle=True))

    def _ensure_warm() -> None:
        """Schedule the warmer once if the tree is cold and not already warming.

        Uses background_tasks.create rather than ui.timer: a ui.timer is an Element
        bound to the slot active at creation time, and a cold repaint clears the very
        containers whose slot the timer would attach to — so the timer fires into a
        deleted slot ("The parent slot of the element has been deleted"), its body
        never runs, and `_warming` stays wedged True until a full page reload. A
        background task has no parent slot and always runs."""
        if not controller.library_tree_warm() and not _warming["active"]:
            _warming["active"] = True
            background_tasks.create(_warm_tree(), name="library-warm")

    async def _run(button, action, done_msg: str) -> None:
        _ui_safe(lambda: button.props("loading=true"))
        failed = False
        try:
            await action()
        except RuntimeError:
            # The action's own UI calls raised because the client disconnected; the
            # work itself ran. Nothing left to update.
            logger.exception("workspace action ended with RuntimeError (client gone?)")
            return
        except Exception:
            logger.exception("workspace action failed")
            failed = True
        _ui_safe(lambda: button.props(remove="loading"))
        _ui_safe(
            (lambda: ui.notify("Action failed (see logs)", type="negative"))
            if failed
            else (lambda: ui.notify(done_msg))
        )
        _ui_safe(_refresh_all)

    async def _maybe_auto_scan() -> None:
        """First-open bootstrap: if a configured scan path has no graph yet, scan it in the
        background — progress shows in a slim footer chip (the nav/list/detail stay usable).
        A result with no new books is applied silently; a result that discovers new books is
        held for a one-click confirm so a library-size change never lands silently. Guarded
        once per process so reconnects / an unscannable path can't loop."""
        global _auto_scan_attempted
        if _auto_scan_attempted:
            return
        missing = controller.scan_paths_missing_graph()
        if not missing:
            return
        _auto_scan_attempted = True

        prog: dict = {}

        def _show_scanning() -> None:
            scan_status.clear()
            with scan_status:
                ui.spinner(size="sm")
                prog["el"] = ui.label("Scanning library…").props(
                    "role=status aria-live=polite"
                ).classes("text-caption colophon-muted")

        _ui_safe(_show_scanning)

        def _progress(done: int, total: int, label: str) -> None:
            el = prog.get("el")
            if el is not None:
                _ui_safe(lambda: el.set_text(f"Scanning library… {done} / {total}"))

        try:
            plan = await controller.scan_preview_streamed(missing, progress=_progress)
        except Exception:  # log + clear; never block (BLE001 intentional)
            logger.exception("auto-scan on empty graph failed")
            _ui_safe(scan_status.clear)
            return

        if not auto_scan_needs_confirmation(plan):
            await asyncio.to_thread(controller.apply_scan, plan)  # off-thread: DB write + sweep
            _ui_safe(scan_status.clear)
            _ui_safe(_refresh_all)
            return

        async def _do_import() -> None:
            _ui_safe(scan_status.clear)
            await asyncio.to_thread(controller.apply_scan, plan)
            _ui_safe(_refresh_all)

        def _show_notice() -> None:
            scan_status.clear()
            with scan_status:
                ui.icon("library_add", color="primary")
                ui.label(f"Found {plan.new_books} new audiobooks").classes("text-caption")
                ui.button("Import", on_click=_do_import).props("flat dense no-caps color=primary")
                ui.button("Dismiss", on_click=lambda: _ui_safe(scan_status.clear)).props(
                    "flat dense no-caps"
                )

        _ui_safe(_show_notice)

    # --- application shell ---
    # Keyboard navigation for the Books list (ignored while typing in a field).
    ui.keyboard(on_key=_on_key)

    async def _on_save_key(e) -> None:
        if not e.action.keydown or not (e.modifiers.ctrl or e.modifiers.meta):
            return
        if (e.key.name or "").lower() != "s":
            return
        if editor_state["save"] is None:
            return
        if e.modifiers.shift:
            await editor_state["write"]()
        else:
            await editor_state["save"]()

    ui.keyboard(on_key=_on_save_key, ignore=[])
    # Run via run_javascript (not a <script> in add_head_html): on the async index
    # page the head HTML is injected after load, and browsers do not execute script
    # tags inserted that way. The guard keeps it idempotent across reconnects.
    ui.run_javascript(
        "(function(){"
        "if(window.__colophonKeyguardReady)return;window.__colophonKeyguardReady=true;"
        "document.addEventListener('keydown', function(e){"
        " if ((e.ctrlKey || e.metaKey) && (e.key === 's' || e.key === 'S')) e.preventDefault();"
        "}, true);"
        # NiceGUI's shortcut listener (on document) skips only native input/select/button/textarea.
        # A Quasar checkbox, switch, radio or menu item is a div with an ARIA role, so Space on a
        # file's checkbox ALSO fired the page's "select book" shortcut and closed the Details pane.
        # A control that owns the key stops it on body, before it reaches document. Tab and Escape
        # still pass (focus moves; Quasar closes menus on Escape), and so do Ctrl/Cmd combos (save).
        "var owns=['checkbox','switch','radio','menuitem','menuitemcheckbox','menuitemradio',"
        "'option','tab','slider','spinbutton','listbox','combobox'];"
        "['keydown','keyup'].forEach(function(t){document.body.addEventListener(t,function(e){"
        " if (e.ctrlKey || e.metaKey || e.key === 'Tab' || e.key === 'Escape') return;"
        " var el=document.activeElement; var role=el && el.getAttribute && el.getAttribute('role');"
        " if (role && owns.indexOf(role) >= 0) e.stopPropagation();"
        # These own only the keys that press them, so j and k still work from a Queue heading. A book's
        # title is left out: its keys are the list shortcuts.
        " else if ((e.key === 'Enter' || e.key === ' ') && el && el.matches("
        "'a, [role=button], [role=link], .q-item--clickable') && !el.matches('[data-book-title]'))"
        " e.stopPropagation();"
        "});});"
        "window.__colophon_dirty = false;"
        "window.addEventListener('beforeunload', function(e){"
        " if (window.__colophon_dirty) { e.preventDefault(); e.returnValue = ''; }"
        "});"
        "})();"
    )

    async def _do_scan() -> None:
        await scan_dialog(
            controller, refresh_all=_refresh_all,
            folder=Path(folder_filter["path"]) if folder_filter["path"] else None,
            selected_ids=set(selected_ids),
        )

    def _review_weak_identity() -> None:
        # Land on all weakly-inferred books: clear existing filters, then set ID Trust to the three
        # weak tiers. _render_middle rebuilds the facet selects + text filter from this state, so a
        # middle repaint syncs the widgets and re-renders the list.
        view["facets"] = dict(FACET_DEFAULTS)
        view["facets"]["id_trust"] = list(WEAK_ID_TRUST_TIERS)
        book_filter["text"] = ""
        repaint(middle=True)
        _show_pane("books")

    async def _do_match() -> None:
        await match_dialog(
            controller, refresh_all=_refresh_all_and_details, selected_ids=set(selected_ids),
            on_review_weak=_review_weak_identity,
        )

    async def _do_persist() -> None:
        # Use the canonical _clear_selection (repaints + collapses the bulk panel), not the raw
        # set.clear — otherwise a persist that removes books leaves the "Editing N books" panel and
        # the selection UI stale until the next full repaint.
        await persist_dialog(controller, refresh_all=_refresh_all, selected_ids=set(selected_ids),
                             clear_selection=_clear_selection)

    with ui.header(elevated=True).classes("items-center q-px-md"):
        ui.link("Skip to books", "#colophon-books").classes("colophon-skip").on(
            "click", _skip_to_books, args=[])
        brand_mark()
        heading("Colophon", 1).classes("text-h6 q-ml-sm text-weight-medium")
        app_tabs(controller, "library")
        ui.space()

        # The pipeline stepper: Scan -> Match -> Persist. Each stage is an action; the connectors
        # read as the guided path. Match/Persist show a live readiness count.
        _stage_badges: dict[str, object] = {}

        def _stage(label, icon, key, on_click, *, primary=False) -> None:
            btn = ui.button(on_click=on_click).props(
                "no-caps " + ("unelevated" if primary else "flat")
            ).classes("colophon-stage")
            with btn, ui.row().classes("items-center no-wrap q-gutter-xs"):
                ui.icon(icon)
                ui.label(label)
                if key:
                    _stage_badges[key] = ui.badge("").props("color=grey-7 rounded")

        _stage("Scan", "radar", None, _do_scan)
        ui.icon("chevron_right").classes("colophon-muted")
        _stage("Match", "join_inner", "identified", _do_match)
        ui.icon("chevron_right").classes("colophon-muted")
        _stage("Persist", "save", "ready", _do_persist, primary=True)

        def _refresh_stepper() -> None:
            counts = controller.pipeline_counts()
            for key, badge in _stage_badges.items():
                badge.set_text(str(counts.get(key, 0)))

        _refresh_stepper()
        _stepper_refresh["fn"] = _refresh_stepper

        jobs_indicator(controller)
        dark_mode_button(dark)
        name_control(ui.button(
            icon="view_column",
            on_click=lambda: ui.run_javascript("window.colophonResetColumns && colophonResetColumns()"),
        ).props("flat round").classes("colophon-wide-only"), "Reset column widths").tooltip("Reset column widths")

    # The navigator is an in-content card rather than ui.left_drawer: the drawer
    # syncs its open state with a JavaScript round-trip on connect (1.0s timeout)
    # which fails over remote/high-latency connections. A card avoids that.
    # The cards fill the row's height via items-stretch, NOT height:100%. The row's
    # height comes from flex:1, which is not a definite reference for a percentage
    # height, so height:100% would collapse each card to its content and flatten the
    # internal scroll-areas to 0. Stretch sizes them correctly and the scroll-areas
    # absorb any overflow.
    with ui.row().classes("colophon-pane-switch w-full no-wrap").props(
        'role=group aria-label="Show pane"'
    ):
        for pane_key, pane_label in _PANES.items():
            narrow["buttons"][pane_key] = ui.button(
                pane_label, on_click=lambda k=pane_key: _show_pane(k)
            ).props("flat no-caps")
    narrow["row"] = ui.row().classes(
        "colophon-panes w-full no-wrap q-pa-md items-stretch"
    ).style("flex: 1; min-height: 0; gap: 0")
    _show_pane("details" if open_book_id else "books")
    with narrow["row"]:
        with ui.card().classes("column colophon-pane-nav"):
            heading("Library", 2).classes("text-subtitle1")
            ui.separator()
            with ui.scroll_area(on_scroll=_on_nav_scroll).classes("col"):
                nav_container = ui.column().classes("w-full gap-0")
        ui.element("div").classes("colophon-resizer").tooltip("Drag to resize")
        with ui.card().classes("column colophon-pane-mid"):
            with ui.row().classes("items-center w-full no-wrap"):
                middle_title = heading("Books", 2).classes("text-subtitle1")
                middle_filter = ui.row().classes("items-center q-gutter-xs q-ml-sm no-wrap")
                ui.space()
                middle_count = ui.label("").classes("text-caption colophon-muted")
            middle_toolbar = ui.column().classes("w-full gap-1 q-mt-xs")
            ui.separator()
            ui.element("div").props("id=colophon-books tabindex=-1")
            list_scroll = ui.scroll_area(on_scroll=_on_list_scroll).classes("col")
            with list_scroll:
                list_container = ui.column().classes("w-full gap-0").props("data-book-list")
        ui.element("div").classes("colophon-resizer").tooltip("Drag to resize")
        with ui.card().classes("col column colophon-pane-detail"):
            heading("Details", 2).classes("text-subtitle1")
            # Primary save actions live here, OUTSIDE the scroll area, so they stay
            # visible no matter how far the fields scroll. (position:sticky is unreliable
            # inside Quasar's QScrollArea + nested tab panels, so this is structural.)
            detail_actions = ui.row().classes(
                "colophon-actionbar w-full no-wrap items-center q-gutter-sm"
            )
            detail_scroll = ui.scroll_area(on_scroll=_on_detail_scroll).classes("col")
            with detail_scroll:
                detail_container = ui.column().classes("w-full gap-1")

    with ui.footer().classes("q-px-md q-py-xs"):
        with ui.column().classes("w-full gap-0"):
            scan_status = ui.row().classes("items-center no-wrap q-gutter-xs")  # empty unless a scan-on-open is active
            status_container = ui.row().classes("items-center w-full no-wrap q-gutter-sm")

    _refresh_all()
    # A restored multi-selection is a bulk edit, exactly as a live one is; a book is only opened
    # when one was actually asked for. `?open=` is an explicit request, the tab's remembered book
    # only counts when the restored selection does not already imply the bulk editor.
    _open_target = open_book_id or (None if len(selected_ids) >= 2 else _restored.open_book_id)
    if _open_target:
        _ensure_rendered(_open_target)
    _render_pane(detail_pane.open(_open_target))

    # Lazily bootstrap an unscanned library on first open (no-op if already scanned).
    ui.timer(0.1, _maybe_auto_scan, once=True)
