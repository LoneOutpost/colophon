"""Keyboard focus in the Books list. The browser half is ui/assets/list_focus.js."""

import json
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from nicegui import Client
from nicegui.events import GenericEventArguments, handle_event

import colophon.ui
from colophon.adapters.config import Config
from colophon.app_context import AppContext
from colophon.controller import AppController
from colophon.core.models import BookState, BookUnit
from tests.ui.test_workspace_queue import _checkbox, _queue_scope, _repeated, _rows
from tests.ui.test_workspace_selection import _render, loop_registered  # noqa: F401


def _library(tmp_path) -> AppController:
    ctx = AppContext.create(Config(
        db_path=tmp_path / "db.sqlite", library_root=tmp_path / "lib",
        scan_paths=[tmp_path / "ingest"],
    ))
    for title in ("Alpha", "Bravo"):
        book = BookUnit.new(source_folder=tmp_path / "ingest" / title)
        book.title, book.authors, book.identity_confidence = title, ["Author A"], 70.0
        book.state = BookState.IDENTIFIED
        ctx.books.upsert(book)
    return AppController(ctx)


def _title(row):
    return next(d for d in row.descendants() if "colophon-book-title" in d._classes)


def _key(workspace, name: str) -> None:
    """Press a key the way the page's list shortcuts receive it."""
    key = SimpleNamespace(name=name, space=name == " ", enter=name == "Enter",
                          arrow_down=False, arrow_up=False)
    event = SimpleNamespace(
        key=key, action=SimpleNamespace(keydown=True, keyup=False, repeat=False),
        modifiers=SimpleNamespace(ctrl=False, alt=False, meta=False, shift=False))
    shortcuts = workspace._of("Keyboard")[0]
    with workspace._client:
        shortcuts._key_handlers[0](event)


def _scripts(monkeypatch) -> list[str]:
    """What the page is told to run. Recorded at the client, so that finding the client from a button
    the rebuild deleted still fails here as it does in the app."""
    ran: list[str] = []
    monkeypatch.setattr(Client, "run_javascript", lambda _self, code, **_kw: ran.append(code))
    return ran


async def test_a_book_title_can_take_keyboard_focus(loop_registered, tmp_path):  # noqa: F811
    controller = _library(tmp_path)
    workspace = await _render(controller)
    row = _rows(workspace, "Alpha")[0]
    assert (_title(row)._props["role"], _title(row)._props["tabindex"]) == ("link", "0")
    book = next(b for b in controller.ctx.books.list_all() if b.title == "Alpha")
    assert row._props["data-row"] == book.id


async def test_j_moves_the_browsers_focus_to_the_book(loop_registered, tmp_path, monkeypatch):  # noqa: F811
    controller = _library(tmp_path)
    workspace = await _render(controller)
    ran = _scripts(monkeypatch)
    _key(workspace, "j")
    await workspace.settle()
    book = next(b for b in controller.ctx.books.list_all() if b.title == "Alpha")
    assert any(f'colophonFocusRow?.("{book.id}")' in code for code in ran)


async def test_tabbing_to_a_title_moves_the_highlight_without_opening_the_book(
    loop_registered, tmp_path,  # noqa: F811
):
    workspace = await _render(_library(tmp_path))
    row = _rows(workspace, "Bravo")[0]
    title = _title(row)
    listener = next(v for v in title._event_listeners.values() if v.type == "focus")
    handle_event(listener.handler,
                 GenericEventArguments(sender=title, client=workspace._client, args={}))
    await workspace.settle()
    assert "book-row-focused" in row._classes
    assert workspace.detail_pane() == "empty"


async def test_space_selects_the_focused_book_without_rebuilding_the_list(
    loop_registered, tmp_path,  # noqa: F811
):
    # A rebuild takes the focused row away and scrolls back to the top.
    workspace = await _render(_library(tmp_path))
    _key(workspace, "j")
    before = _rows(workspace, "Alpha")[0]
    _key(workspace, " ")
    await workspace.settle()
    assert _rows(workspace, "Alpha")[0] is before
    assert _checkbox(before).value is True
    _key(workspace, " ")
    await workspace.settle()
    assert _checkbox(before).value is False


async def test_a_rebuilt_list_puts_focus_back(loop_registered, tmp_path, monkeypatch):  # noqa: F811
    ctx = _repeated(tmp_path, ("Dune", "Dune again"), ("Dune", "Dune"))
    workspace = await _render(AppController(ctx), restored=_queue_scope(), monkeypatch=monkeypatch)
    ran = _scripts(monkeypatch)
    keep = workspace.button("Keep both")
    assert any("data-row" in a._props for a in keep.ancestors())
    listener = next(v for v in keep._event_listeners.values() if v.type == "click")
    handle_event(listener.handler,
                 GenericEventArguments(sender=keep, client=workspace._client, args={}))
    await workspace.settle()
    assert any("colophonRestoreFocus" in code for code in ran)
    ctx.close()


@pytest.mark.skipif(shutil.which("node") is None, reason="runs the page script in Node")
@pytest.mark.parametrize("scenario,focus,told", [
    ("j moves focus quietly", "b title", []),            # the server chose these rows itself
    ("two quick presses", "b title", []),
    # The browser chose this row, so the server has to hear of it: Space and Enter act on its answer.
    ("the row is gone after a rebuild", "b title", ["b title"]),
    ("the row is still there after a rebuild", "b button", []),
    ("the user moved to the filter before the reply", "filter", []),
    ("the user typed in the filter before the reply", "filter", []),
    ("the user ticked a checkbox before the reply", "c button", []),
    ("the user tabbed on before the reply", "a button", []),
    ("a dialog is open", "dialog", []),
    ("the second copy is clicked", "second title", []),
])
def test_the_page_script_moves_focus(scenario, focus, told):
    script = Path(colophon.ui.__file__).parent / "assets" / "list_focus.js"
    result = subprocess.run(["node", str(Path(__file__).with_name("list_focus_page.js")), str(script), scenario],
                            capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"focus": focus, "told": told}
