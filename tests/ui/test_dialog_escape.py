"""What tells the browser whether Escape may close a dialog (see ui/assets/dialog_escape.js).

`data-hold` keeps a dialog open: a job is running, or its results have not been applied. `data-dismiss`
marks the button Escape presses, for dialogs whose Close does more than close."""

from pathlib import Path

from nicegui.client import Client
from nicegui.page import page

from colophon.ui.batch_log import BatchItem, BatchLog
from colophon.ui.dialogs import modal
from colophon.ui.theme import apply_theme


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
        dialog = modal()
    assert dialog._props["persistent"] is True


def test_every_page_loads_the_escape_handler():
    client = Client(page("/x"))
    with client:
        apply_theme()
    assert "/assets/dialog_escape.js" in client.head_html
    assert (Path("src/colophon/ui/assets") / "dialog_escape.js").is_file()
