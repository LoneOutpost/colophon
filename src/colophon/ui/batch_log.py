"""A streamed per-item status list with an end-of-run summary + Retry failed.

Shared by long-running batch dialogs (encode/organize, identify): render rows for a list
of items, stream status updates per item, then show a summary line with optional Retry
failed plus injected extra actions and Close."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from nicegui import ui

from colophon.ui.chrome import escape_presses, hold_open


@dataclass(frozen=True)
class BatchItem:
    id: str
    label: str


# kind -> caption colour class. kinds: queued | running | ok | warn | skip | fail
_KIND_CLASS = {
    "queued": "colophon-muted",
    "running": "text-primary",
    "ok": "text-positive",
    "warn": "colophon-muted",
    "skip": "colophon-muted",
    "fail": "text-negative",
}


class BatchLog:
    """Render a per-item status list and own the action row. The caller drives the run and
    calls `update` per item, then `finish` with a summary it computes from `counts`."""

    ROW_CAP = 200
    """Rows rendered before the list elides. 3,000 items built 12,010 elements and an ~821 KB
    single websocket push — near socket.io's 1 MB cap, and more than the browser can render while
    still answering the ping, which costs it the page. Every item still has an outcome: only the
    widgets are capped, so counts, the summary and Retry failed cover the whole run."""

    def __init__(self, items: Sequence[BatchItem]) -> None:
        self._kinds: dict[str, str] = {it.id: "queued" for it in items}
        self._captions: dict[str, ui.item_label] = {}
        with ui.scroll_area().props("tabindex=0").classes("w-full").style("max-height: 50vh"):
            with ui.list().props("dense").classes("w-full"):
                for it in items[: self.ROW_CAP]:
                    with ui.item(), ui.item_section():
                        ui.item_label(it.label)
                        cap = ui.item_label("queued").props("caption").classes("colophon-muted")
                        self._captions[it.id] = cap
            hidden = len(items) - self.ROW_CAP
            if hidden > 0:
                ui.label(
                    f"…and {hidden} more — progress and the summary below cover every book"
                ).classes("text-caption colophon-muted q-pa-sm")
        with ui.row().classes("w-full items-center q-gutter-xs q-mt-xs") as self._progress_row:
            self._progress = ui.label("").classes("text-caption colophon-muted")
            self._progress_fail = ui.label("").classes("text-caption text-negative")
        self._progress_row.set_visibility(False)
        self._actions = hold_open(ui.row().classes("w-full items-center q-gutter-sm q-mt-sm"))

    def update(self, item_id: str, status: str, *, kind: str) -> None:
        if item_id not in self._kinds:
            return  # not part of this run
        # Record the outcome first: an item past ROW_CAP has no widget but still counts.
        self._kinds[item_id] = kind
        cap = self._captions.get(item_id)
        if cap is None:
            return
        cap.set_text(status)
        cap.classes(replace=_KIND_CLASS.get(kind, "colophon-muted"))

    def set_progress(self, done: int, total: int, *, failed: int = 0) -> None:
        """Show a live 'Processing job X of Y · Z failed' line while the run is in flight.
        The caller drives this as items reach a terminal state; `finish` hides it."""
        self._progress.set_text(f"Processing job {done} of {total}")
        self._progress_fail.set_text(f"·  {failed} failed" if failed else "")
        self._progress_row.set_visibility(True)

    def failed_ids(self) -> list[str]:
        return [i for i, k in self._kinds.items() if k == "fail"]

    def counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for k in self._kinds.values():
            out[k] = out.get(k, 0) + 1
        return out

    def cancel_action(self, on_cancel: Callable[[], None]) -> None:
        hold_open(self._actions)
        self._actions.clear()
        with self._actions:
            ui.button("Cancel", icon="stop", on_click=on_cancel).props("flat")

    def finish(
        self,
        summary: str,
        *,
        on_close: Callable[[], None],
        on_retry: Callable[[list[str]], object] | None = None,
        retry_label: str = "Retry failed",
        extra: Sequence[tuple[str, str, Callable[[], object]]] = (),
    ) -> None:
        """Replace the action row: summary + each `extra` (label, icon, on_click) button +
        Retry failed (when on_retry is set and there are failed items) + Close. Handlers may
        be async (NiceGUI awaits a returned coroutine). Escape then presses Close, unless an
        `extra` button is there: those act on results that closing would throw away."""
        self._progress_row.set_visibility(False)  # the summary below supersedes the live line
        if not extra:
            self._actions.props(remove="data-hold")
        self._actions.clear()
        with self._actions:
            ui.label(summary).classes("text-body2 q-mr-auto self-center")
            for label, icon, cb in extra:
                ui.button(label, icon=icon, on_click=cb).props("unelevated")
            failed = self.failed_ids()
            if on_retry is not None and failed:
                ui.button(retry_label, icon="replay", on_click=lambda f=failed: on_retry(f))
            escape_presses(ui.button("Close", on_click=on_close).props("flat"))
