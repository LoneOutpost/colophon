"""What tells the browser whether Escape may close a dialog (see ui/assets/dialog_escape.js).

`data-hold` keeps a dialog open: a job is running, or its results have not been applied. `data-dismiss`
marks the button Escape presses, for dialogs whose Close does more than close."""

import asyncio
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from nicegui.client import Client
from nicegui.events import GenericEventArguments
from nicegui.page import page

import colophon.ui
from colophon.core.models import BookUnit
from colophon.core.sources import SourceResult
from colophon.ui.batch_log import BatchItem, BatchLog
from colophon.ui.dialogs import compare_dialog, modal
from tests.ui.test_workspace_selection import loop_registered  # noqa: F401


def _click(client: Client, text: str) -> None:
    button = next(e for e in client.elements.values() if type(e).__name__ == "Button" and e.text == text)
    for listener in list(button._event_listeners.values()):
        if listener.type == "click":
            listener.handler(GenericEventArguments(sender=button, client=client, args={}))


def _held(client: Client) -> bool:
    return any("data-hold" in e._props for e in client.elements.values())


def _dismiss_buttons(client: Client) -> list[str]:
    return [e.text for e in client.elements.values() if "data-dismiss" in e._props]


def test_a_running_batch_holds_the_dialog_open():
    client = Client(page("/x"))
    with client:
        log = BatchLog([BatchItem("a", "A")])
        assert _held(client)
        log.cancel_action(lambda: None)
    # Cancel stops the job. Escape must not press it.
    assert _held(client)
    assert _dismiss_buttons(client) == []


def test_a_finished_batch_lets_escape_press_close():
    client = Client(page("/x"))
    with client:
        log = BatchLog([BatchItem("a", "A")])
        log.finish("done", on_close=lambda: None)
    assert not _held(client)
    assert _dismiss_buttons(client) == ["Close"]


def test_results_waiting_to_be_applied_hold_the_dialog_open():
    client = Client(page("/x"))
    with client:
        log = BatchLog([BatchItem("a", "A")])
        log.finish("3 matched", on_close=lambda: None, extra=[("Apply", "done_all", lambda: None)])
    assert _held(client)


def test_a_retry_holds_the_dialog_again():
    client = Client(page("/x"))
    with client:
        log = BatchLog([BatchItem("a", "A")])
        log.update("a", "failed", kind="fail")
        log.finish("1 failed", on_close=lambda: None, on_retry=lambda ids: None)
        assert not _held(client)
        log.cancel_action(lambda: None)
    assert _held(client)


def test_an_outside_click_still_never_closes_a_dialog():
    client = Client(page("/x"))
    with client:
        dialog = modal("Test")
    assert dialog._props["persistent"] is True


_PAGES = ["/", "/manage", "/stats", "/franchises", "/graph", "/settings"]
# Prints the pages whose HTML, as the server first sends it, does not load the handler. In its own
# process because starting the app changes NiceGUI's global state.
_FETCH_PAGES = """
import sys
from pathlib import Path
from fastapi import FastAPI
from fastapi.testclient import TestClient
from nicegui import ui
from colophon.adapters.config import Config
from colophon.app_context import AppContext
from colophon.controller import AppController
from colophon.ui import create_app

create_app(AppController(AppContext.create(Config(db_path=Path(sys.argv[1]) / "db.sqlite"))))
app = FastAPI()
ui.run_with(app, storage_secret="test")
with TestClient(app) as client:
    for path in sys.argv[2:]:
        head = client.get(path).raise_for_status().text.split("</head>")[0]
        print(path, all(f"/assets/{s}.js" in head for s in ("dialog_escape", "list_focus")))
"""


def test_every_page_loads_the_shared_scripts(tmp_path):
    # A script tag added after the browser connects never runs, so the tag has to be in this HTML.
    result = subprocess.run([sys.executable, "-c", _FETCH_PAGES, str(tmp_path), *_PAGES],
                            capture_output=True, text=True, timeout=60, cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    assert result.stdout.split("\n")[:-1] == [f"{path} True" for path in _PAGES]


def test_every_dialog_is_built_by_modal():
    # The handler takes Escape over from Quasar and only `modal` listens for its close event, so a
    # plain `ui.dialog()` would stop closing on Escape.
    root = Path(colophon.ui.__file__).parent
    uses = [f"{f.name}:{n}" for f in root.glob("*.py")
            for n, line in enumerate(f.read_text().splitlines(), 1) if "ui.dialog()" in line and "`" not in line]
    assert len(uses) == 1 and uses[0].startswith("dialogs.py:"), uses


def test_the_scripts_are_shipped():
    assets = Path(colophon.ui.__file__).parent / "assets"
    assert (assets / "dialog_escape.js").is_file() and (assets / "list_focus.js").is_file()


async def test_matches_waiting_to_be_applied_hold_the_dialog_open(loop_registered):  # noqa: F811
    book = BookUnit.new(source_folder=Path("/x"))
    match = SourceResult(provider="audnexus", title="Found")
    controller = SimpleNamespace(
        available_sources=lambda: [("audnexus", "Audnexus")], source_label=lambda name: name,
        search_matches=AsyncMock(return_value=[match]),
        unchecked_match_fields=lambda result: set(), match_field_values=lambda result: {"title": "Found"},
    )
    client = Client(page("/x"))
    with client:
        compare_dialog(controller, book, show_detail=lambda _id: None, refresh_list=lambda: None)
    assert not _held(client)
    _click(client, "Search")
    for _ in range(20):
        await asyncio.sleep(0.01)
    assert _held(client)
    # Escape is held here, so the step needs its own way out.
    assert any(type(e).__name__ == "Button" and e.text == "Cancel" for e in client.elements.values())
