"""The Library's Check edition list: looking up lengths, what a row says, and its two answers."""

import asyncio

from nicegui import Client, ui
from nicegui.events import GenericEventArguments, handle_event
from nicegui.page import page

from colophon.adapters.config import Config
from colophon.app_context import AppContext
from colophon.controller import AppController
from colophon.core.editions import ListedEdition
from colophon.core.models import BookState, BookUnit, SourceFile
from colophon.core.sources import SourceResult
from colophon.ui.dialogs import compare_dialog
from tests.test_controller_editions import _Audible
from tests.ui.test_workspace_queue import _click_button, _queue_scope
from tests.ui.test_workspace_selection import _render, loop_registered  # noqa: F401


def _library(tmp_path, *, known=True):
    ctx = AppContext.create(Config(
        db_path=tmp_path / "db.sqlite", library_root=tmp_path / "lib", scan_paths=[tmp_path / "ingest"]))
    ctx.sources = [_Audible({"B1": 494})]
    book = BookUnit.new(source_folder=tmp_path / "ingest" / "Moonraker")
    book.title, book.authors, book.asin = "Moonraker", ["Ian Fleming"], "B1"
    book.state, book.identity_confidence = BookState.IDENTIFIED, 70.0
    book.source_files = [SourceFile(path=tmp_path / "m.mp3", size=1, duration_seconds=434 * 60, ext="mp3")]
    ctx.books.upsert(book)
    if known:
        ctx.editions.set("B1", ListedEdition(runtime_ms=494 * 60_000, narrators=["Alex Kingston"]))
    return ctx, AppController(ctx)


def _add_books(ctx, tmp_path, count):
    first = ctx.books.list_all()[0]
    for n in range(count):
        book = first.model_copy(deep=True)
        book.id, book.title, book.source_folder = f"more-{n}", f"More {n:03}", tmp_path / "ingest" / f"m{n}"
        ctx.books.upsert(book)


def _rows(workspace):
    return [e for e in workspace._of("Item") if "data-row" in e._props]


def _nav(workspace):
    return [e.text for e in workspace._of("ItemLabel")]


def _button(workspace, text):
    return next(b for b in workspace._of("Button") if b.text == text)


async def test_a_row_says_how_far_off_it_is_and_can_be_kept(loop_registered, tmp_path, monkeypatch):  # noqa: F811
    ctx, ctrl = _library(tmp_path)
    workspace = await _render(ctrl, restored=_queue_scope("check_edition"), monkeypatch=monkeypatch)
    assert "Check edition (1)" in _nav(workspace)
    assert "Files are 7h 14m, listed edition is 8h 14m, read by Alex Kingston" in workspace.labels()
    keep = _button(workspace, "Keep edition")
    assert keep.props["aria-label"] == "Keep edition for Moonraker"
    _click_button(workspace, keep)
    await workspace.settle()
    assert ctrl.books_to_check_edition() == []
    assert "Check edition" in _nav(workspace)      # stays while it is the open list
    assert "No editions to check" in workspace.labels()
    ctx.close()


async def test_the_answers_are_part_of_the_books_row(loop_registered, tmp_path, monkeypatch):  # noqa: F811
    # Beside the row they broke the list for screen readers, and focus was lost when the row went away.
    ctx, ctrl = _library(tmp_path)
    workspace = await _render(ctrl, restored=_queue_scope("check_edition"), monkeypatch=monkeypatch)
    row = next(e for e in workspace._of("Item") if "data-row" in e._props)
    buttons = [d.text for d in row.descendants() if type(d).__name__ == "Button"]
    assert buttons == ["Find another edition", "Keep edition"]
    opens_book = next(d for d in row.descendants() if "data-opens-book" in d._props)
    assert not [d for d in opens_book.descendants() if type(d).__name__ == "Button"]
    ctx.close()


async def test_keeping_an_edition_leaves_the_list_where_it_was(loop_registered, tmp_path, monkeypatch):  # noqa: F811
    # Going back to the top hid the book that had just been given focus, and drawing only the first
    # page again moved focus to the last book on it.
    ctx, ctrl = _library(tmp_path)
    _add_books(ctx, tmp_path, 69)
    workspace = await _render(ctrl, restored=_queue_scope("check_edition"), monkeypatch=monkeypatch)
    for _ in range(55):
        workspace.focus_next_row()
    await workspace.settle()

    assert len(_rows(workspace)) == 70
    scrolled = []
    monkeypatch.setattr(ui.scroll_area, "scroll_to", lambda self, **kw: scrolled.append(kw))
    _click_button(workspace, [b for b in workspace._of("Button") if b.text == "Keep edition"][54])
    await workspace.settle()
    assert (len(_rows(workspace)), scrolled) == (69, [])
    workspace.choose_nav("All books")          # another list still starts at its top, one page long
    await workspace.settle()
    assert (len(_rows(workspace)), scrolled) == (50, [{"percent": 0.0}])
    ctx.close()


async def test_an_action_after_a_long_scroll_redraws_a_limited_number_of_rows(
    loop_registered, tmp_path, monkeypatch,  # noqa: F811
):
    # Redrawing everything took over five seconds at 1,300 rows, close to where the page is dropped.
    monkeypatch.setattr("colophon.ui.workspace._KEEP_ROWS", 60)
    ctx, ctrl = _library(tmp_path)
    _add_books(ctx, tmp_path, 119)
    workspace = await _render(ctrl, restored=_queue_scope("check_edition"), monkeypatch=monkeypatch)
    for _ in range(105):
        workspace.focus_next_row()
    await workspace.settle()
    assert len(_rows(workspace)) == 120
    _click_button(workspace, _button(workspace, "Keep edition"))
    await workspace.settle()
    assert len(_rows(workspace)) == 60
    assert "Showing 60 of 119; scroll for more" in workspace.labels()
    ctx.close()


async def test_lengths_are_looked_up_only_when_asked(loop_registered, tmp_path, monkeypatch):  # noqa: F811
    ctx, ctrl = _library(tmp_path, known=False)
    workspace = await _render(ctrl, restored=_queue_scope("check_edition"), monkeypatch=monkeypatch)
    assert "Check edition" in _nav(workspace)          # no count: nothing is known yet
    assert ctx.sources[0].asked == []
    _click_button(workspace, _button(workspace, "Look up 1 length"))
    for _ in range(20):
        await workspace.settle()
        if "Check edition (1)" in _nav(workspace):
            break
    assert ctx.sources[0].asked == ["B1"]
    assert "Check edition (1)" in _nav(workspace)
    ctx.close()


async def test_looking_for_another_edition_searches_without_the_current_id(loop_registered, tmp_path):  # noqa: F811
    """A search that carries the ID only ever returns the edition being questioned."""
    ctx, ctrl = _library(tmp_path)
    for other, expected in ((False, "B1"), (True, "")):
        client = Client(page("/"))
        with client:
            compare_dialog(ctrl, ctx.books.list_all()[0], show_detail=lambda _id: None,
                           refresh_list=lambda: None, other_editions=other)
        fields = {e.props["label"]: e.value for e in client.elements.values() if isinstance(e, ui.input)}
        assert (fields["Title"], fields["ASIN"]) == ("Moonraker", expected)
    ctx.close()


async def test_the_search_shows_only_other_editions(loop_registered, tmp_path):  # noqa: F811
    ctx, ctrl = _library(tmp_path)

    async def search(*_args, **_kw):
        return [SourceResult(provider="audnexus", title=t, authors=[a], asin=i) for t, a, i in (
            ("Moonrise", "Erin Hunter", "W1"), ("Moonraker", "Ian Fleming", "B1"))]

    ctrl.search_matches = search
    client = Client(page("/"))
    with client:
        compare_dialog(ctrl, ctx.books.list_all()[0], show_detail=lambda _id: None,
                       refresh_list=lambda: None, other_editions=True)
    button = next(e for e in client.elements.values() if isinstance(e, ui.button) and e.text == "Search")
    listener = next(v for v in button._event_listeners.values() if v.type == "click")
    handle_event(listener.handler, GenericEventArguments(sender=button, client=client, args={}))
    for _ in range(20):
        await asyncio.sleep(0.02)
        texts = [e.text for e in client.elements.values() if isinstance(e, ui.label)]
        if any("No other edition" in t for t in texts):
            break
    assert any("No other edition of this book was found" in t for t in texts)
    assert "Moonrise" not in str([getattr(e, "text", "") for e in client.elements.values()])
    ctx.close()
