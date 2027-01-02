"""The open problems on one book, drawn the same way on the Details and At a Glance tabs.

The text comes from the finding and its guidance. This adds what a reader needs on screen: the
source's display name, and buttons that say what they will do to the book."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass

from nicegui import ui

from colophon.core.attention import AttentionItem
from colophon.core.guidance import FixAction
from colophon.core.models import BookUnit, FindingCode, FindingSeverity, Phase
from colophon.core.textlist import split_list
from colophon.ui.chrome import tone_icon


@dataclass(frozen=True)
class AttentionActions:
    """What the buttons do, supplied by the workspace (which owns the dialogs, tab control,
    selection, and navigation)."""

    reprobe: Callable[[], None]
    organize: Callable[[], Awaitable[None]]
    files: Callable[[], None]
    matches: Callable[[], None]
    acknowledge: Callable[[str], None]   # takes a Finding.key, not a bare code
    delete: Callable[[], None]
    rerun_phase: Callable[[BookUnit, Phase], Awaitable[None]]
    fix_extension: Callable[[], None]
    # Writes a conflict item's folder value into its field; gets the button so it can show busy.
    use_suggested: Callable[[AttentionItem, ui.button], Awaitable[None]]
    # Makes a folder-name item's author folder take its own name as author; also gets the button.
    use_folder_name: Callable[[AttentionItem, ui.button], Awaitable[None]]


_SEVERITY_ICON: dict[FindingSeverity, tuple[str, str]] = {
    FindingSeverity.ERROR: ("error", "negative"),
    FindingSeverity.WARN: ("warning", "warning"),
    FindingSeverity.INFO: ("info", "info"),
}
_LABELS: dict[FixAction, tuple[str, str]] = {
    FixAction.REPROBE: ("Re-probe", "timer"),
    FixAction.ORGANIZE: ("Open Persist", "save"),
    FixAction.FILES: ("Files", "folder"),
    FixAction.MATCHES: ("Find matches", "travel_explore"),
    FixAction.ACKNOWLEDGE: ("Dismiss", "close"),
    FixAction.FIX_EXTENSION: ("Fix extension", "edit"),
}
# The one-click fixes, drawn first and outlined.
_FIXES = (FixAction.USE_SUGGESTED, FixAction.USE_FOLDER_NAME)


def _extra_authors(item: AttentionItem, book: BookUnit) -> list[str]:
    """The authors an UNBACKED_AUTHOR fix takes off the book."""
    kept = split_list(item.suggested)
    return [a for a in book.authors if a not in kept]


def headline(item: AttentionItem, book: BookUnit, source_label: Callable[[str], str]) -> str:
    """The problem as a sentence."""
    if item.code is FindingCode.UNBACKED_AUTHOR and item.source and item.suggested:
        names = ", ".join(_extra_authors(item, book))
        return f"Only {source_label(item.source)} lists {names} as an author"
    if item.code in (FindingCode.SUSPECT_TITLE, FindingCode.METADATA_CONFLICT):
        # These start with a word of ours. Others can start with a file name, which keeps its case.
        return item.detail[:1].upper() + item.detail[1:]
    return item.detail


def _fix_label(item: AttentionItem, book: BookUnit) -> str:
    if item.code is FindingCode.SUSPECT_TITLE:
        own = (book.title or "").startswith(item.suggested or "")   # its own title, minus a cut end
        return f'Use {"" if own else "folder "}title "{item.suggested}"'
    if item.code is FindingCode.UNBACKED_AUTHOR:
        extra = _extra_authors(item, book)
        return f"Remove {' and '.join(extra)}" if len(extra) <= 2 else f"Remove {len(extra)} authors"
    return f'Use "{item.suggested}"'


def action_button(
    action: FixAction, actions: AttentionActions, book: BookUnit, item: AttentionItem | None = None,
) -> None:
    """One action's button. Draws nothing for an action that needs a finding's value and has none."""
    if action in _FIXES:
        if item is None or not item.suggested:
            return
        if action is FixAction.USE_SUGGESTED:
            label, icon, run = _fix_label(item, book), "done", actions.use_suggested
        else:
            label = f'Use folder name "{item.suggested}"'
            icon, run = "drive_file_rename_outline", actions.use_folder_name
        button = ui.button(label, icon=icon).props("outline dense no-caps")
        button.on_click(lambda: run(item, button))
        return
    if action is FixAction.ACKNOWLEDGE:
        if item is None or item.key is None:
            return
        handler = lambda key=item.key: actions.acknowledge(key)  # noqa: E731
    else:
        handler = {
            FixAction.REPROBE: actions.reprobe, FixAction.ORGANIZE: actions.organize,
            FixAction.FILES: actions.files, FixAction.MATCHES: actions.matches,
            FixAction.DELETE: actions.delete, FixAction.FIX_EXTENSION: actions.fix_extension,
        }[action]
    if action is FixAction.DELETE:
        # A missing book has no files left, so this only drops its record.
        label, icon = (("Remove", "delete_outline") if book.missing
                       else ("Delete from disk", "delete_forever"))
        ui.button(label, icon=icon, on_click=handler).props("flat dense no-caps color=negative")
        return
    label, icon = _LABELS[action]
    ui.button(label, icon=icon, on_click=handler).props("flat dense no-caps")


def render_items(
    items: Iterable[AttentionItem], book: BookUnit, actions: AttentionActions,
    source_label: Callable[[str], str], *, hide: frozenset[FixAction] = frozenset(),
) -> None:
    """Each problem: what is wrong, what to do about it, and the buttons that do it. `hide` leaves
    out actions that do nothing where this is drawn."""
    for item in items:
        icon, color = _SEVERITY_ICON[item.severity]
        with ui.element("div").classes("colophon-attention-item w-full"):
            tone_icon(icon, color, size="1.125rem")
            with ui.column().classes("gap-1"):
                ui.label(headline(item, book, source_label))
                ui.label(item.suggestion).classes("colophon-muted text-caption")
                with ui.row().classes("gap-2"):
                    for action in sorted((a for a in item.actions if a not in hide),
                                         key=lambda a: a not in _FIXES):
                        action_button(action, actions, book, item)
