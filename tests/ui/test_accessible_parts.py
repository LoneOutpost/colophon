"""What an accessibility scan of the loaded pages does not see: dialogs, menus, expandable headers and
items that only reacted to a mouse. Found by scanning each of them opened in a browser."""

import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from nicegui import ui
from nicegui.client import Client
from nicegui.page import page

import colophon.ui
from colophon.core.chapters import Chapter
from colophon.core.graph_view import FolderRow
from colophon.core.models import BookUnit
from colophon.ui.batch_log import BatchItem, BatchLog
from colophon.ui.chrome import help_button, pressable
from colophon.ui.dialogs import chapter_edit_dialog, modal
from colophon.ui.graph_view import _render_folder
from tests.ui.test_workspace_queue import _queue_scope, library  # noqa: F401
from tests.ui.test_workspace_selection import _render, loop_registered  # noqa: F401

_NAME = 'The "Quoted" Folder :onclick=alert(1)'
_SOURCES = sorted(Path(colophon.ui.__file__).parent.glob("*.py"))


@pytest.fixture
def client() -> Client:
    return Client(page("/"))


def _of(client: Client, kind: str) -> list:
    return [e for e in client.elements.values() if type(e).__name__ == kind]


def test_a_dialog_is_named_verbatim(client):
    with client:
        dialog = modal(_NAME)
    assert dialog._props["aria-label"] == _NAME
    assert not any(key.startswith(":") for key in dialog._props)


def test_a_dialog_cannot_be_built_without_a_name(client):
    with client, pytest.raises(TypeError):
        modal()


def test_menu_choices_are_menu_items(client):
    with client, ui.menu():
        item = ui.menu_item("Rename")
    assert item._props["role"] == "menuitem"


def test_every_chapter_field_has_a_name(client):
    chapters = [Chapter(title=f"Part {n}", start_ms=n, end_ms=n + 1) for n in range(2)]
    with client:
        chapter_edit_dialog(SimpleNamespace(), BookUnit.new(source_folder=Path("/x")), chapters,
                            show_detail=lambda _id: None)
    names = [e._props.get("aria-label") for e in _of(client, "Input")]
    assert names == ["Title of chapter 1", "Start time of chapter 1",
                     "Title of chapter 2", "Start time of chapter 2"]


def _folder(**changes) -> FolderRow:
    child = FolderRow(node_kind="dir", label="Child", path=Path("/x/a/b"))
    return FolderRow(**{"node_kind": "dir", "label": _NAME, "path": Path("/x/a"), "book_count": 2,
                        "attention_count": 1, "multi_book": True, "children": [child], **changes})


def _draw(client: Client, row: FolderRow) -> None:
    with client:
        _render_folder(row, on_classify=lambda r: ui.button("Classify"), on_combine=lambda p: None,
                       on_attention=lambda p: None)


def test_a_folder_header_says_which_folder_it_opens(client):
    _draw(client, _folder())
    [header] = _of(client, "Expansion")
    name = header._props["toggle-aria-label"]
    assert name.startswith(_NAME) and "2 books" in name


def test_a_folder_header_has_no_buttons_inside_it(client):
    _draw(client, _folder())
    [header] = _of(client, "Expansion")
    assert not [e for e in header.descendants() if type(e).__name__ == "Button"]
    names = {e._props.get("aria-label") or e.text for e in _of(client, "Button")}
    assert {"Combine into one book", "Show the 1 book here that needs attention", "Classify"} <= names


def test_opening_a_folder_shows_its_subfolders_and_closing_hides_them(client):
    _draw(client, _folder())
    [header] = _of(client, "Expansion")
    assert "Child" not in [e.text for e in _of(client, "Label")]
    header.set_value(True)
    [child] = [e for e in _of(client, "Label") if e.text == "Child"]
    assert all(a.visible for a in child.ancestors())
    assert any("q-pl-md" in a.classes for a in child.ancestors()), "sub-folders are not indented"
    header.set_value(False)
    assert not all(a.visible for a in child.ancestors())


def test_folders_at_one_level_line_up_with_or_without_subfolders(client):
    # An expandable folder's header is a Quasar item, which has 16px (`md`) of padding.
    _draw(client, _folder(children=[]))
    [row] = [e for e in _of(client, "Row") if "colophon-tree-folder" in e.classes]
    assert "q-pl-md" in row.classes
    facts, *_actions = row.default_slot.children
    assert "col" in facts.classes, "the buttons are not pushed to the right-hand edge"


def test_a_folders_details_wrap_instead_of_running_under_its_buttons(client):
    _draw(client, _folder(children=[], badges=["AUTHOR"]))
    [name] = [e for e in _of(client, "Label") if e.text == _NAME]
    details = name.parent_slot.parent
    assert "col" in details.classes and "no-wrap" not in details.classes
    [badge] = [e for e in details.default_slot.children if getattr(e, "text", "") == "AUTHOR"]
    assert badge._props["multi-line"] is True


def test_help_opens_from_a_button_and_not_only_on_hover(client):
    with client:
        with help_button("Filter syntax"):
            ui.label("Type any words")
    [button] = _of(client, "Button")
    [panel] = _of(client, "Menu")
    assert button._props["aria-label"] == panel._props["aria-label"] == "Filter syntax"
    assert panel._props["role"] == "dialog" and panel in button.descendants()
    assert _of(client, "Label")[0] in panel.descendants()
    assert not _of(client, "Tooltip")


def test_every_help_icon_is_a_help_button():
    found = [p.name for p in _SOURCES if re.search(r'icon(\(|=)"help_outline"', p.read_text())]
    assert found == ["chrome.py"]


async def test_a_queue_group_header_says_which_group_it_opens(
    loop_registered, library, monkeypatch,  # noqa: F811
):
    controller, _folder_path = library
    workspace = await _render(controller, restored=_queue_scope(), monkeypatch=monkeypatch)
    names = [e._props.get("toggle-aria-label") for e in workspace._of("Expansion")]
    assert "2 books under Author A: files missing from disk" in names
    assert None not in names


def test_every_expandable_header_is_named():
    # A custom header leaves Quasar's own name, which is only "Expand".
    text = "\n".join(p.read_text() for p in _SOURCES)
    assert text.count("ui.expansion(") - text.count('ui.expansion("') == text.count('"toggle-aria-label"]')


def test_a_results_list_can_be_scrolled_from_the_keyboard(client):
    with client:
        BatchLog([BatchItem("a", "A")])
    assert str(_of(client, "ScrollArea")[0]._props["tabindex"]) == "0"


def test_a_pressable_item_works_from_the_keyboard(client):
    with client:
        row = pressable(ui.row(), lambda: None, name=_NAME)
    assert row._props["role"] == "button" and str(row._props["tabindex"]) == "0"
    assert row._props["aria-label"] == _NAME
    events = {listener.type for listener in row._event_listeners.values()}
    assert {"click", "keydown.enter", "keydown.space.prevent"} <= events


def test_nothing_reacts_only_to_the_mouse():
    # `cursor-pointer` marks something to click. A control is a button, or goes through `pressable`.
    # A book row may have it too, because the title inside the row opens the book from the keyboard.
    allowed = re.compile(r"role=button tabindex=0|data-opens-book")
    found = [f"{p.name}: {line.strip()}" for p in _SOURCES for line in p.read_text().splitlines()
             if "cursor-pointer" in line and not allowed.search(line)]
    assert not found


def test_covers_beside_a_title_are_skipped_by_a_screen_reader(client):
    from colophon.ui.dialogs import _cover_thumb
    from colophon.ui.workspace import _render_cover

    book = BookUnit.new(source_folder=Path("/x"))
    book.cover_path = Path("/x/cover.jpg")
    with client:
        _cover_thumb("https://covers.test/a.jpg")
        _render_cover(book, width=36, height=54)
    images = _of(client, "Image")
    assert len(images) == 2
    assert all(e._props.get("aria-hidden") == "true" for e in images)
