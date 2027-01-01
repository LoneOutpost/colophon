"""Every control on the Library page that a keyboard or screen-reader user can reach has a name, the
panes are headings, and the book list can be reached without tabbing through the navigator."""

from pathlib import Path

import pytest
from nicegui import ui
from nicegui.client import Client
from nicegui.page import page

from colophon.adapters.config import Config
from colophon.app_context import AppContext
from colophon.controller import AppController
from colophon.core.models import BookUnit, SourceFile
from colophon.ui.chrome import name_control
from colophon.ui.manage import render_manage
from colophon.ui.settings import render_settings
from tests.ui.test_workspace_selection import _render, _restored, loop_registered  # noqa: F401

_TITLE = 'The "Quoted" Book :onclick=alert(1)'


@pytest.fixture
def controller(tmp_path: Path):
    ctx = AppContext.create(Config(
        db_path=tmp_path / "db.sqlite", library_root=tmp_path / "lib",
        scan_paths=[tmp_path / "ingest"], genre_mapping={"SciFi": "Science Fiction"},
    ))
    src = tmp_path / "ingest" / "Author A" / "Book"
    src.mkdir(parents=True)
    (src / "a.mp3").write_bytes(b"")
    book = BookUnit.new(source_folder=src)
    book.title, book.authors = _TITLE, ["Author A"]
    book.source_files = [SourceFile(path=src / "a.mp3", size=1, duration_seconds=1.0, ext="mp3")]
    ctx.books.upsert(book)
    yield AppController(ctx)
    ctx.close()


def _elements(client: Client) -> list:
    return list(client.elements.values())


def _unnamed(client: Client) -> list[str]:
    """Checkboxes and icon-only buttons with neither visible text nor an aria-label."""
    found = []
    for e in _elements(client):
        kind = type(e).__name__
        if kind not in ("Checkbox", "Button") or e._props.get("aria-label"):
            continue
        has_child_text = any(type(d).__name__ == "Label" and d.text for d in e.descendants())
        if not getattr(e, "text", "") and not has_child_text:
            found.append(f"{kind} {dict(e._props)}")
    return found


def _headings(client: Client) -> list[tuple[int, str]]:
    return [(int(e._props["aria-level"]), e.text) for e in _elements(client)
            if e._props.get("role") == "heading"]


async def test_every_library_control_has_a_name(loop_registered, controller, monkeypatch):  # noqa: F811
    # Multiselect on, so the navigator's own checkboxes render too.
    workspace = await _render(controller, restored=_restored([], None), monkeypatch=monkeypatch)
    assert _unnamed(workspace._client) == []


async def test_a_row_checkbox_is_named_after_its_book_verbatim(loop_registered, controller):  # noqa: F811
    # The title is tag text. It must arrive as one attribute value, never be parsed as props.
    workspace = await _render(controller)
    boxes = [e for e in workspace._of("Checkbox") if e._props.get("aria-label") == f"Select {_TITLE}"]
    assert len(boxes) == 1
    assert not any(key.startswith(":") for key in boxes[0]._props)


async def test_the_library_panes_are_headings(loop_registered, controller):  # noqa: F811
    workspace = await _render(controller)
    assert _headings(workspace._client) == [
        (1, "Colophon"), (2, "Library"), (2, "Books"), (2, "Details"),
    ]


async def test_a_skip_link_targets_the_book_list(loop_registered, controller):  # noqa: F811
    workspace = await _render(controller)
    link = next(e for e in _elements(workspace._client) if "colophon-skip" in e._classes)
    target = next(e for e in _elements(workspace._client) if e._props.get("id") == "colophon-books")
    assert link._props["href"] == "#colophon-books"
    assert str(target._props["tabindex"]) == "-1"


@pytest.mark.parametrize("render", [render_manage, render_settings])
async def test_other_pages_have_named_controls_and_one_top_heading(loop_registered, controller, render):  # noqa: F811
    client = Client(page("/x"))
    with client:
        render(controller)
    assert _unnamed(client) == []
    assert [level for level, _text in _headings(client)].count(1) == 1


def test_a_control_name_keeps_quotes():
    client = Client(page("/x"))
    with client:
        box = name_control(ui.checkbox(), 'Select a"b')
    assert box._props["aria-label"] == 'Select a"b'
