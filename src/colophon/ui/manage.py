"""Manage page: list the library-wide vocabulary (authors, narrators, series,
genres, tags) with usage counts and rename / merge / delete entries as undoable
batches."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Sequence
from urllib.parse import quote

from nicegui import ui

from colophon.controller import AppController
from colophon.core.duplicate_check import DuplicateDestination
from colophon.core.name_variants import MergeSuggestion
from colophon.core.perf import span
from colophon.services.cleanup import CleanupCandidate, CleanupReport
from colophon.ui.chrome import name_control, page_body, page_header, page_section, page_toolbar
from colophon.ui.dialogs import busy, modal
from colophon.ui.filter_input import filter_input

logger = logging.getLogger(__name__)

_PAGE = 100  # vocabulary rows rendered per chunk; the rest fill in via "Show more"

_CLEANUP_DETAIL_CAP = 50  # rows shown per category in the clean-up preview before eliding
_CLEANUP_STRONG_CONFIRM_AT = 25  # removals this large need a second, explicit confirmation


def _cleanup_needs_confirm(count: int) -> bool:
    """A removal of this many entries gets a second explicit confirmation step, so a large,
    irreversible clean-up can't run on a single click."""
    return count >= _CLEANUP_STRONG_CONFIRM_AT

_KIND_LABELS = {
    "author": "Authors",
    "narrator": "Narrators",
    "series": "Series",
    "genre": "Genres",
    "tag": "Tags",
    "publisher": "Publisher",
    "language": "Language",
}


def _valid_kind(kind: str | None) -> str:
    """A safe manage vocabulary kind, defaulting to 'author' for anything unrecognized."""
    return kind if kind in _KIND_LABELS else "author"


def _selected_cleanup_ids(report: CleanupReport, checked: set[str]) -> list[str]:
    """The book ids to remove given which category checkboxes are ticked. The two
    categories are disjoint, so this is a simple concatenation in category order."""
    ids: list[str] = []
    if "removed_from_disk" in checked:
        ids += [c.book_id for c in report.removed_from_disk]
    if "outside_scan_paths" in checked:
        ids += [c.book_id for c in report.outside_scan_paths]
    return ids


def _cleanup_dialog(controller: AppController, report: CleanupReport) -> None:
    """Preview modal: per-category counts with expandable detail lists and a
    confirm-to-remove button. Disjoint categories, so counts add up cleanly."""
    groups: list[tuple[str, str, list[CleanupCandidate]]] = [
        ("removed_from_disk", "Entries whose folder was removed from disk",
         report.removed_from_disk),
        ("outside_scan_paths", "Entries no longer under any scan path",
         report.outside_scan_paths),
    ]
    total = sum(len(items) for _key, _label, items in groups)

    with modal("Clean up library") as dialog, ui.card().classes("w-[32rem]"):
        ui.label("Clean up library").classes("text-subtitle1")

        if total == 0:
            ui.label("Nothing to clean up. Every entry is accounted for.").classes(
                "text-caption colophon-muted"
            )
            with ui.row().classes("w-full justify-end q-mt-sm"):
                ui.button("Close", on_click=dialog.close).props("flat")
            dialog.open()
            return

        checks: dict[str, ui.checkbox] = {}
        for key, label, items in groups:
            cb = ui.checkbox(f"{label} ({len(items)})").props("dense")
            if not items:
                cb.props("disable")
            checks[key] = cb
            if items:
                with ui.expansion("Show details").props("dense").classes("w-full q-ml-md"):
                    for c in items[:_CLEANUP_DETAIL_CAP]:
                        ui.label(c.title).classes("text-body2")
                        ui.label(str(c.source_folder)).classes("text-caption colophon-muted")
                    if len(items) > _CLEANUP_DETAIL_CAP:
                        ui.label(
                            f"...and {len(items) - _CLEANUP_DETAIL_CAP} more"
                        ).classes("text-caption colophon-muted")

        ui.label(
            "Removed entries lose data that lives only in the app: manual edits, the "
            "chosen cover, chapter edits. A re-scan cannot restore them."
        ).classes("text-caption colophon-muted q-mt-sm")

        armed = {"value": False}  # a large removal arms on the first click, runs on the second
        running = {"active": False}  # re-entrancy guard so the spinner stays fully visible

        async def _confirm() -> None:
            checked = {key for key, cb in checks.items() if cb.value}
            ids = _selected_cleanup_ids(report, checked)
            if not ids or running["active"]:
                return
            if _cleanup_needs_confirm(len(ids)) and not armed["value"]:
                armed["value"] = True
                remove_btn.set_text(f"Confirm removing {len(ids)} entries")
                confirm_note.set_text(
                    f"This permanently removes {len(ids)} entries and their app-only data. "
                    "Click again to confirm."
                )
                confirm_note.set_visibility(True)
                return
            running["active"] = True
            try:
                # busy() shows the button's spinner (label swaps to a spinner) for the whole
                # delete; the guard above — not disabling the button — is what blocks a re-click,
                # so the spinner renders at full opacity instead of greyed out.
                with busy(remove_btn):
                    removed = await asyncio.to_thread(controller.cleanup_remove, ids)
            except Exception:
                logger.exception("clean-up remove failed")
                ui.notify("Clean-up failed (see logs)", type="negative")
                return
            finally:
                running["active"] = False
            dialog.close()
            ui.notify(f"Removed {removed} " + ("entry" if removed == 1 else "entries"))

        confirm_note = ui.label("").classes("text-caption text-negative q-mt-xs")
        confirm_note.set_visibility(False)
        with ui.row().classes("w-full justify-end q-gutter-sm q-mt-sm"):
            ui.button("Cancel", on_click=dialog.close).props("flat")
            remove_btn = ui.button("Remove", icon="delete", on_click=_confirm).props(
                "unelevated color=negative"
            )

        def _sync_enabled() -> None:
            # Any change to the selection disarms the second-click confirm and restores the button.
            armed["value"] = False
            remove_btn.set_text("Remove")
            confirm_note.set_visibility(False)
            if any(cb.value for cb in checks.values()):
                remove_btn.props(remove="disable")
            else:
                remove_btn.props("disable")

        for cb in checks.values():
            cb.on_value_change(_sync_enabled)
        _sync_enabled()  # start disabled until a box is ticked

    dialog.open()


_DUP_GROUP_CAP = 100  # collision groups shown before eliding, so a pathological run stays responsive


def _duplicates_dialog(groups: list[DuplicateDestination]) -> None:
    """Report modal: each destination that two or more books would organize to, with the colliding
    books (title + source folder, since collisions usually share a title) and a jump to the library."""
    with modal("Duplicate destinations") as dialog, ui.card().classes("w-[34rem]"):
        ui.label("Duplicate destinations").classes("text-subtitle1")
        if not groups:
            ui.label(
                "No duplicates. Every book organizes to its own destination."
            ).classes("text-caption colophon-muted")
            with ui.row().classes("w-full justify-end q-mt-sm"):
                ui.button("Close", on_click=dialog.close).props("flat")
            dialog.open()
            return

        colliding = sum(len(g.books) for g in groups)
        ui.label(
            f"{len(groups)} destination(s) with {colliding} colliding books. Persisting these would "
            "overwrite one book with another."
        ).classes("text-caption colophon-muted q-mb-xs")

        with ui.scroll_area().classes("w-full").style("max-height: 55vh"):
            for g in groups[:_DUP_GROUP_CAP]:
                ui.label(str(g.target)).classes("colophon-mono text-caption q-mt-sm")
                for cb in g.books:
                    with ui.row().classes("items-start w-full no-wrap q-gutter-xs q-ml-sm"):
                        ui.icon("menu_book", size="1rem", color="primary").classes("q-mt-xs")
                        with ui.column().classes("col gap-0"):
                            ui.label(cb.title).classes("text-body2")
                            ui.label(str(cb.source_folder)).classes("text-caption colophon-muted")
                ui.button(
                    "View in Library", icon="filter_alt",
                    on_click=lambda t=g.target: (dialog.close(), ui.navigate.to(f"/?filter={quote(t.stem)}")),
                ).props("flat dense no-caps").classes("q-ml-sm")
                ui.separator().classes("q-my-xs")
            if len(groups) > _DUP_GROUP_CAP:
                ui.label(
                    f"...and {len(groups) - _DUP_GROUP_CAP} more"
                ).classes("text-caption colophon-muted")

        with ui.row().classes("w-full justify-end q-mt-sm"):
            ui.button("Close", on_click=dialog.close).props("flat")
        dialog.open()


def _render_utilities(controller: AppController) -> None:
    """Library-wide maintenance actions (the Utilities tab). One-off repairs run on demand — kept
    apart from the vocabulary editing so an action button never sits next to a form's Save."""
    with page_body("read"):
        with page_section(
            "Durations",
            "Re-read length from disk for books that scanned as 0:00 — for example after a download "
            "that was incomplete at scan time has finished. Files with no readable audio are flagged.",
        ):
            reprobe_btn = ui.button("Re-probe durations", icon="timer").props("unelevated")

            async def _reprobe() -> None:
                reprobe_btn.props("loading")
                try:
                    n = await asyncio.to_thread(controller.reprobe_durations)
                except Exception:
                    logger.exception("re-probe durations failed")
                    ui.notify("Re-probe failed (see logs)", type="negative")
                    return
                finally:
                    reprobe_btn.props(remove="loading")
                ui.notify(
                    f"Re-probed durations: updated {n} book(s)" if n
                    else "All readable files already have a duration"
                )

            reprobe_btn.on_click(_reprobe)
            ui.label(
                "Runs in the background — watch the app-bar jobs indicator for progress."
            ).classes("text-caption colophon-muted")

        with page_section(
            "Clean up",
            "Remove library entries whose files are gone: deleted from disk, or no longer "
            "under any scan path. You review the counts and confirm before anything is removed.",
        ):
            cleanup_btn = ui.button("Review clean-up", icon="cleaning_services").props("unelevated")

            async def _review_cleanup() -> None:
                cleanup_btn.props("loading")
                try:
                    report = await asyncio.to_thread(controller.cleanup_report)
                except Exception:
                    logger.exception("clean-up report failed")
                    ui.notify("Could not compute clean-up (see logs)", type="negative")
                    return
                finally:
                    cleanup_btn.props(remove="loading")
                _cleanup_dialog(controller, report)

            cleanup_btn.on_click(_review_cleanup)

        with page_section(
            "Duplicate destinations",
            "Find books that would organize to the same file under your current settings: two "
            "books that, when persisted, would overwrite each other. Compares the previewed "
            "destinations across the whole library, not what is already on disk.",
        ):
            dup_btn = ui.button("Check for duplicates", icon="content_copy").props("unelevated")

            async def _check_duplicates() -> None:
                dup_btn.props("loading")
                try:
                    groups = await asyncio.to_thread(controller.duplicate_destinations)
                except Exception:
                    logger.exception("duplicate destinations check failed")
                    ui.notify("Could not run the duplicate check (see logs)", type="negative")
                    return
                finally:
                    dup_btn.props(remove="loading")
                _duplicates_dialog(groups)

            dup_btn.on_click(_check_duplicates)

        with page_section(
            "Empty folders",
            "Remove directories under your scan paths that contain no files (left behind by "
            "moves and re-organizes).",
        ):
            empty_btn = ui.button("Find empty folders", icon="folder_delete").props("unelevated")
            empty_out = ui.column().classes("w-full q-gutter-xs")
            armed = {"value": False}
            running = {"active": False}  # a second click while the delete is in flight is ignored

            async def _find_empties() -> None:
                empty_out.clear()
                armed["value"] = False
                with busy(empty_btn):
                    folders = await asyncio.to_thread(controller.empty_folders_under_scan_paths)
                with empty_out:
                    if not folders:
                        ui.label("No empty folders.").classes("text-caption colophon-muted")
                        return
                    for f in folders[:_CLEANUP_DETAIL_CAP]:
                        ui.label(str(f)).classes("text-caption colophon-muted")

                    async def _remove(fs=folders) -> None:
                        if running["active"]:
                            return
                        if _cleanup_needs_confirm(len(fs)) and not armed["value"]:
                            armed["value"] = True
                            remove_btn.set_text(f"Confirm removing {len(fs)} folders")
                            return
                        running["active"] = True
                        try:
                            with busy(remove_btn):
                                removed = await asyncio.to_thread(
                                    lambda: sum(controller.delete_directory_from_disk_path(p) for p in fs)
                                )
                        finally:
                            running["active"] = False
                        if removed == len(fs):
                            ui.notify(f"Removed {removed} empty folder(s)")
                        else:
                            ui.notify(f"Removed {removed} of {len(fs)}; {len(fs) - removed} could not be deleted",
                                      type="warning")
                        armed["value"] = False
                        empty_out.clear()

                    remove_btn = ui.button(
                        "Remove", icon="delete", on_click=_remove,
                    ).props("unelevated color=negative")

            empty_btn.on_click(_find_empties)


def _listed(names: Sequence[str]) -> str:
    """"A and B", or "A; B and C": a name can hold a comma of its own."""
    return " and ".join(["; ".join(names[:-1]), names[-1]])


def _clash_warning(clashes: Sequence[str]) -> None:
    """The books a series merge would leave with one number. A warning only: the merge is allowed."""
    if not clashes:
        return
    with ui.row().classes("items-start no-wrap gap-2 w-full"):
        ui.icon("warning_amber", size="1.125rem").classes("text-warning")
        with ui.column().classes("gap-0 col"):
            ui.label("After merging, these books would share a number:").classes("text-caption")
            for clash in clashes:
                ui.label(clash).classes("text-caption")


def render_manage(controller: AppController, initial_kind: str | None = None,
                  initial_filter: str = "") -> None:
    state: dict[str, object] = {
        "kind": _valid_kind(initial_kind),
        "filter": initial_filter or "",
        "selected": set(),
        "last_batch": None,
    }

    with page_header(controller, "manage"):
        pass

    def _selected() -> set[str]:
        return state["selected"]  # type: ignore[return-value]

    def _on_kind(value: str) -> None:
        state["kind"] = value
        _selected().clear()
        refresh()

    def _on_filter(value: str) -> None:
        state["filter"] = value or ""
        _render_suggestions()
        _render_entries()

    async def _do_undo() -> None:
        batch_id = state["last_batch"]
        if not batch_id:
            return
        state["last_batch"] = None   # before the wait, so a second click does nothing
        await asyncio.to_thread(controller.undo, batch_id)
        _selected().clear()
        ui.notify("Reverted")
        refresh()

    async def _maybe_write_tags(res, do_write: bool) -> None:
        """When the 'update file tags' box was checked, rewrite embedded tags on the
        books the operation changed (best-effort, async)."""
        if not do_write or not res.affected_ids:
            return
        books = [b for b in (controller.get_book(i) for i in res.affected_ids) if b is not None]
        if not books:
            return
        ui.notify(f"Writing tags to {len(books)} book(s)...")
        results = await controller.write_tags_books(books)
        ok = sum(1 for r in results if r.ok)
        ui.notify(f"Updated tags on {ok} of {len(books)} book(s)")

    def _write_tags_checkbox():
        return ui.checkbox("Also update file tags").props("dense").classes("q-mt-sm")

    # --- dialogs ---
    def _edit_dialog(name: str) -> None:
        kind = state["kind"]
        with modal(f"Rename {kind}") as dialog, ui.card().classes("w-96"):
            ui.label(f"Rename {kind}").classes("text-subtitle1")
            new_in = ui.input("New name", value=name).props("dense autofocus").classes("w-full")
            write_tags = _write_tags_checkbox()

            async def _confirm() -> None:
                new = (new_in.value or "").strip()
                if not new:
                    ui.notify("Enter a name", type="warning")
                    return
                res = controller.rename_catalog_entry(kind, name, new)  # type: ignore[arg-type]
                state["last_batch"] = res.batch_id
                ui.notify(f"Renamed in {res.affected_count} book(s)")
                await _maybe_write_tags(res, write_tags.value)
                dialog.close()
                _selected().clear()
                refresh()

            with ui.row().classes("w-full justify-end q-gutter-sm q-mt-sm"):
                ui.button("Cancel", on_click=dialog.close).props("flat")
                ui.button("Rename", icon="edit", on_click=_confirm).props("unelevated")
        dialog.open()

    def _delete_dialog(name: str, count: int) -> None:
        kind = state["kind"]
        with modal(f"Delete {kind}") as dialog, ui.card().classes("w-96"):
            ui.label(f"Delete {kind}").classes("text-subtitle1")
            ui.label(f"Used by {count} books. Remove from all?").classes(
                "text-caption colophon-muted"
            )
            write_tags = _write_tags_checkbox()

            async def _confirm() -> None:
                res = controller.delete_catalog_entry(kind, name)  # type: ignore[arg-type]
                state["last_batch"] = res.batch_id
                ui.notify(f"Removed from {res.affected_count} book(s)")
                await _maybe_write_tags(res, write_tags.value)
                dialog.close()
                _selected().clear()
                refresh()

            with ui.row().classes("w-full justify-end q-gutter-sm q-mt-sm"):
                ui.button("Cancel", on_click=dialog.close).props("flat")
                ui.button("Remove", icon="delete", on_click=_confirm).props(
                    "unelevated color=negative"
                )
        dialog.open()

    def _merge_selected() -> None:
        sources = sorted(_selected())
        if len(sources) < 2:
            ui.notify("Select at least two entries to merge", type="warning")
            return
        _merge_dialog(sources)

    def _merge_dialog(sources: list[str], target: str = "", clashes: tuple[str, ...] = (),
                      on_merged: Callable[[], None] = lambda: None) -> None:
        kind = state["kind"]
        with modal(f"Merge {len(sources)} {kind} entries") as dialog, ui.card().classes("w-96"):
            ui.label(f"Merge {len(sources)} {kind} entries").classes("text-subtitle1")
            # A text box, not a select: a select dropped a typed name unless Enter was pressed first.
            target_in = ui.input("Merge into", value=target).props("dense").classes("w-full")
            with ui.row().classes("items-center gap-1 w-full colophon-merge-names"):
                ui.label("Use:").classes("text-caption colophon-muted")
                for name in sources:
                    name_control(
                        ui.button(name, on_click=lambda n=name: target_in.set_value(n)).props(
                            "flat dense no-caps"),
                        f"Use {name}")
            _clash_warning(clashes)
            write_tags = _write_tags_checkbox()

            async def _confirm() -> None:
                target = (target_in.value or "").strip()
                if not target:
                    ui.notify("Pick or type a target name", type="warning")
                    return
                res = controller.merge_catalog_entries(kind, sources, target)  # type: ignore[arg-type]
                if not res.affected_count:
                    ui.notify("No books were changed", type="warning")
                    return
                state["last_batch"] = res.batch_id
                ui.notify(f"Merged {len(sources)} into {target}")
                await _maybe_write_tags(res, write_tags.value)
                dialog.close()
                _selected().clear()
                refresh()
                on_merged()

            with ui.row().classes("w-full justify-end q-gutter-sm q-mt-sm"):
                ui.button("Cancel", on_click=dialog.close).props("flat")
                ui.button("Merge", icon="merge", on_click=_confirm).props("unelevated")
        dialog.open()

    # --- page body: Catalog (vocabulary) and Utilities (maintenance) as tabs ---
    with ui.tabs().props("no-caps inline-label align=left") as top_tabs:
        ui.tab("catalog", label="Catalog", icon="category")
        ui.tab("utilities", label="Utilities", icon="build")
    with ui.tab_panels(top_tabs, value="catalog").classes("w-full").props("keep-alive"):
        with ui.tab_panel("catalog").classes("q-pa-none"):
            with page_toolbar():
                kind_toggle = ui.toggle(
                    _KIND_LABELS, value=state["kind"], on_change=lambda e: _on_kind(e.value)
                ).props("no-caps").classes("colophon-seg colophon-kinds")
                with ui.row().classes("items-center w-full q-gutter-sm"):
                    filter_box = filter_input(
                        _on_filter, placeholder="Filter", value=str(state["filter"]),
                        aria_label="Filter entries",
                    ).classes("col colophon-catalog-filter")
                    merge_btn = ui.button(
                        "Merge selected", icon="merge", on_click=_merge_selected
                    ).props("flat")
                    undo_btn = ui.button("Undo", icon="undo", on_click=_do_undo).props("flat")
                    ui.button("Franchises", icon="collections_bookmark",
                              on_click=lambda: ui.navigate.to("/franchises")).props("flat no-caps")
            with page_body("full"):
                suggestion_box = ui.column().classes("w-full gap-0")
                list_box = ui.column().classes("w-full gap-0")
        with ui.tab_panel("utilities").classes("q-pa-none"):
            _render_utilities(controller)

    def _sync_buttons() -> None:
        merge_btn.set_enabled(len(_selected()) >= 2)
        undo_btn.set_enabled(state["last_batch"] is not None)

    def _toggle_select(name: str, on: bool) -> None:
        if on:
            _selected().add(name)
        else:
            _selected().discard(name)
        _sync_buttons()

    def refresh() -> None:
        """Show the catalog again after the kind or the library changed."""
        suggestions.update((kind, controller.merge_suggestions(kind)) for kind in _KIND_LABELS)
        _render_suggestions()
        _render_entries()

    def _render_entries() -> None:
        with span("manage list render"):
            _refresh()

    # Found once per change, not on every key typed in the filter.
    suggestions: dict[str, list[MergeSuggestion]] = {}
    merge_buttons: list[ui.button] = []
    kind_links: list[ui.button] = []

    def _render_suggestions() -> None:
        here = _matching(str(state["kind"]))
        elsewhere = {kind: count for kind in suggestions if kind != state["kind"]
                     and (count := len(_matching(kind)))}
        suggestion_box.clear()
        merge_buttons.clear()
        kind_links.clear()
        if not here and not elsewhere:
            return
        with suggestion_box, ui.column().classes("colophon-name-pairs w-full gap-0 q-mb-md"):
            ui.label("Names that may be the same").classes("text-subtitle2").props(
                "role=heading aria-level=2")
            for index, suggestion in enumerate(here):
                _suggestion_row(index, suggestion)
            if elsewhere:
                with ui.row().classes("items-center gap-2 q-mt-sm"):
                    ui.label("Also found:" if here else "Found:").classes(
                        "text-caption colophon-muted")
                    for kind, count in elsewhere.items():
                        kind_links.append(ui.button(
                            f"{count} in {_KIND_LABELS[kind]}", on_click=lambda k=kind: _go_to_kind(k),
                        ).props("flat dense no-caps"))

    def _matching(kind: str) -> list[MergeSuggestion]:
        needle = str(state["filter"]).strip().lower()
        return [s for s in suggestions[kind] if any(needle in name.lower() for name in s.names)]

    def _go_to_kind(kind: str) -> None:
        kind_toggle.set_value(kind)
        _focus_suggestion(0)

    def _focus_suggestion(index: int) -> None:
        """Put keyboard focus on the suggestion now at `index`, or what comes after the last one. The
        control that was pressed is gone, which leaves focus at the top of the page."""
        control = (merge_buttons[min(index, len(merge_buttons) - 1)] if merge_buttons
                   else kind_links[0] if kind_links else filter_box)
        with suggestion_box:
            # Waits for the merge dialog to close, and leaves focus alone if the user has moved it.
            ui.run_javascript(
                "(function go(tries) {"
                f" const el = getHtmlElement({control.id});"
                " if (!el || document.querySelector('.q-dialog')) {"
                "  if (tries) setTimeout(() => go(tries - 1), 50);"
                " } else if (document.activeElement === document.body) {"
                "  (el.querySelector('input') || el).focus();"
                " }})(40)")

    def _suggestion_row(index: int, suggestion: MergeSuggestion) -> None:
        names = _listed(suggestion.names)
        with ui.element("div").classes("colophon-name-pair w-full"):
            with ui.column().classes("gap-1 name-pair-text"):
                ui.label(_listed([
                    f"{name} ({count} {'book' if count == 1 else 'books'})"
                    for name, count in zip(suggestion.names, suggestion.counts, strict=True)]))
                _clash_warning(suggestion.clashes)
            with ui.row().classes("items-center no-wrap gap-2"):
                merge_buttons.append(name_control(
                    ui.button("Merge", icon="merge", on_click=lambda: _merge_dialog(
                        list(suggestion.names), suggestion.target, suggestion.clashes,
                        on_merged=lambda: _focus_suggestion(index),
                    )).props("outline dense no-caps"),
                    f"Merge {names}"))
                name_control(
                    ui.button("Keep separate", icon="close",
                              on_click=lambda: _keep_separate(index, suggestion)).props(
                        "flat dense no-caps"),
                    f"Keep separate: {names}")

    def _keep_separate(index: int, suggestion: MergeSuggestion) -> None:
        controller.dismiss_merge_suggestion(suggestion.key)
        ui.notify(f"Kept separate: {_listed(suggestion.names)}")
        refresh()
        _focus_suggestion(index)

    def _entry_row(entry) -> None:
        with ui.item():
            with ui.item_section().props("avatar"):
                name_control(ui.checkbox(
                    value=entry.name in _selected(),
                    on_change=lambda e, n=entry.name: _toggle_select(n, e.value),
                ).props("dense"), f"Select {entry.name}")
            with ui.item_section():
                ui.item_label(entry.name)
            with ui.item_section().props("side"):
                with ui.row().classes("items-center no-wrap q-gutter-xs"):
                    ui.badge(str(entry.count)).props("outline").classes("colophon-chip")
                    ui.button(
                        icon="arrow_outward",
                        on_click=lambda n=entry.name: ui.navigate.to(f"/?filter={quote(n)}"),
                    ).props('flat dense round aria-label="Show in Library"').tooltip("Show books in the Library")
                    ui.button(
                        icon="edit",
                        on_click=lambda n=entry.name: _edit_dialog(n),
                    ).props('flat dense round aria-label="Rename"').tooltip("Rename")
                    ui.button(
                        icon="delete",
                        on_click=lambda n=entry.name, c=entry.count: _delete_dialog(n, c),
                    ).props('flat dense round color=negative aria-label="Remove from all books"').tooltip(
                        "Remove from all books"
                    )

    def _refresh() -> None:
        kind = state["kind"]
        needle = str(state["filter"]).strip().lower()
        entries = controller.catalog_entries(kind)  # type: ignore[arg-type]
        if needle:
            entries = [e for e in entries if needle in e.name.lower()]
        list_box.clear()
        with list_box:
            if not entries:
                ui.label("No entries match" if needle else "No entries").classes(
                    "colophon-muted q-pa-md"
                )
                _sync_buttons()
                return
            # Authors alone can run to thousands of rows; building them all was the whole
            # cost of a manage render (the data behind them is a few ms). Render a chunk and
            # let "Show more" pull the rest, so the initial paint stays flat.
            lst = ui.list().props("separator dense").classes("w-full colophon-catalog-list")
            more_row = ui.row().classes("w-full justify-center q-my-sm")
            rendered = {"n": 0}

            def _render_more() -> None:
                end = min(rendered["n"] + _PAGE, len(entries))
                with lst:
                    for entry in entries[rendered["n"]:end]:
                        _entry_row(entry)
                rendered["n"] = end
                more_row.clear()
                remaining = len(entries) - end
                if remaining:
                    with more_row:
                        ui.button(
                            f"Show more ({remaining} left)", icon="expand_more",
                            on_click=_render_more,
                        ).props("flat no-caps")

            _render_more()
        _sync_buttons()

    refresh()
