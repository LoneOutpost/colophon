"""The Undo button in the notification after a bulk action.

A notification is drawn by the browser, so its button cannot hold a Python function: passing one
fails when the message is sent, and the notification never appears.
"""

import asyncio
import time

from nicegui import json
from nicegui.client import Client
from nicegui.events import GenericEventArguments, handle_event
from nicegui.page import page

from colophon.core.quickmatch import IdentifyPlan, IdentifySummary
from colophon.ui import dialogs as dlg
from tests.ui.test_workspace_selection import (  # noqa: F401
    _render,
    _restored,
    _Workspace,
    library,
    loop_registered,
)


def _notice(workspace):
    [notice] = workspace._of("Notification")
    return notice


def _press_undo(workspace) -> None:
    notice = _notice(workspace)
    [action] = notice.props["options"]["actions"]
    assert action["label"] == "Undo"
    assert f"getElement({notice.id}).$emit('undo')" in action[":handler"]
    [listener] = [e for e in notice._event_listeners.values() if e.type == "undo"]
    handle_event(listener.handler,
                 GenericEventArguments(sender=notice, client=workspace._client, args={}))


async def test_normalize_can_be_undone_from_its_notification(loop_registered, library, monkeypatch):  # noqa: F811
    controller, ids = library
    for book in controller.ctx.books.list_all():
        book.title = book.title.upper()
        controller.ctx.books.upsert(book)
    before = {b.id: b.title for b in controller.ctx.books.list_all()}
    workspace = await _render(controller, restored=_restored(ids, None), monkeypatch=monkeypatch)
    workspace.click("Normalize")
    await workspace.settle()
    assert {b.id: b.title for b in controller.ctx.books.list_all()} != before
    json.dumps(_notice(workspace).props["options"])

    _press_undo(workspace)
    await workspace.settle()
    assert {b.id: b.title for b in controller.ctx.books.list_all()} == before


async def test_undo_from_a_notification_keeps_the_app_responsive(loop_registered, library, monkeypatch):  # noqa: F811
    controller, ids = library
    workspace = await _render(controller, restored=_restored(ids, None), monkeypatch=monkeypatch)
    done = []
    with workspace._client:
        dlg.notify_with_undo("Changed 2 books", lambda: time.sleep(0.3), lambda: done.append(True))
    _press_undo(workspace)
    beats = 0
    while not done and beats < 500:
        await asyncio.sleep(0.01)
        beats += 1
    assert done and beats >= 8, "the event loop stalled while the undo ran"


async def test_a_match_run_can_be_undone_from_its_notification(loop_registered, library, monkeypatch):  # noqa: F811
    controller, ids = library

    async def _preview(books, *, progress=None):
        return IdentifyPlan(to_apply=len(books))

    undone, refreshed = [], []
    monkeypatch.setattr(controller, "identify_preview", _preview)
    monkeypatch.setattr(controller, "apply_identify",
                        lambda _plan: IdentifySummary(auto_matched=3, batch_id="batch-1"))
    monkeypatch.setattr(controller, "undo", undone.append)
    shown = _Workspace(Client(page("/")))
    with shown._client:
        await dlg.match_dialog(controller, refresh_all=lambda: refreshed.append(True),
                               selected_ids=set(ids), on_review_weak=lambda: None)
    shown.click("Match")
    await shown.settle()
    shown.click("Apply")
    await shown.settle()
    assert undone == [] and len(refreshed) == 1

    _press_undo(shown)
    await shown.settle()
    assert undone == ["batch-1"] and len(refreshed) == 2
