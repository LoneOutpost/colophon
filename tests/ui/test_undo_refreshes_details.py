"""Undo repaints the book open in Details.

The editor holds its own copy of the book. Left alone after an Undo, it showed the undone values,
and saving any other field wrote them back.
"""

from tests.ui.test_undo_notification import _press_undo
from tests.ui.test_workspace_selection import (  # noqa: F401
    _render,
    _restored,
    library,
    loop_registered,
)


def _field(workspace, label: str):
    [field] = [e for e in workspace._of("Input") if e.props.get("label") == label]
    return field


async def _edited(controller, book_id: str):
    workspace = await _render(controller, open_book_id=book_id)
    _field(workspace, "title").set_value("Wrong Title")
    workspace.click("Save")
    await workspace.settle()
    assert controller.get_book(book_id).title == "Wrong Title"
    return workspace


async def test_undo_shows_the_restored_values_in_details(loop_registered, library):  # noqa: F811
    controller, ids = library
    title = controller.get_book(ids[0]).title
    workspace = await _edited(controller, ids[0])
    workspace.click("Undo")
    await workspace.settle()
    assert _field(workspace, "title").value == title


async def test_saving_another_field_after_undo_keeps_the_restored_title(loop_registered, library):  # noqa: F811
    controller, ids = library
    title = controller.get_book(ids[0]).title
    workspace = await _edited(controller, ids[0])
    _field(workspace, "publisher").set_value("A Publisher")     # typed, not saved yet
    workspace.click("Undo")
    await workspace.settle()
    assert _field(workspace, "title").value == title
    assert _field(workspace, "publisher").value == "A Publisher"

    workspace.click("Save")
    await workspace.settle()
    saved = controller.get_book(ids[0])
    assert (saved.title, saved.publisher) == (title, "A Publisher")


async def test_undo_from_the_normalize_notification_refreshes_details(loop_registered, library, monkeypatch):  # noqa: F811
    controller, ids = library
    for book in controller.ctx.books.list_all():
        book.title = book.title.upper()
        controller.ctx.books.upsert(book)
    workspace = await _render(controller, restored=_restored(ids, None), monkeypatch=monkeypatch)
    workspace.click("Normalize")
    await workspace.settle()
    workspace.click_row("Book 1")
    await workspace.settle()
    assert _field(workspace, "title").value == "Book 1"
    _press_undo(workspace)
    await workspace.settle()
    assert _field(workspace, "title").value == "BOOK 1"
