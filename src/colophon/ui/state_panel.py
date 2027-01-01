"""The detail panel's read-only State tab: a per-book diagnostics view of the
pipeline phases, identification scoring, classification signals, and findings.

`phase_rows` is the pure data shape (unit-tested); `render` builds the UI.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import NamedTuple

from nicegui import ui

from colophon.core.attention import AttentionItem, attention_items
from colophon.core.guidance import FixAction, review_guidance
from colophon.core.models import (
    BookState,
    BookUnit,
    EmbeddedTags,
    Phase,
    PhaseState,
)
from colophon.core.phases import state_of
from colophon.core.provenance import provenance_label, provenance_tooltip
from colophon.core.review import review_reasons
from colophon.core.state_labels import phase_state_description, state_description
from colophon.ui.chrome import outline_badge

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class AttentionActions:
    """Behaviors the At-a-Glance Attention section triggers, supplied by the workspace
    (which owns the dialogs, tab control, selection, and navigation)."""

    reprobe: Callable[[], None]
    organize: Callable[[], None]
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


_PHASE_LABELS: dict[Phase, str] = {
    Phase.SEARCH: "Search",
    Phase.CATEGORIZE: "Categorize",
    Phase.IDENTIFY: "Identify",
    Phase.MATCH: "Match",
    Phase.TAG: "Tag",
    Phase.ORGANIZE: "Organize",
    Phase.ENCODE: "Encode",
}


def phase_label(phase: Phase) -> str:
    """The display label for a phase (public: reused by the workspace re-run controls)."""
    return _PHASE_LABELS[phase]


# Static, non-status icons reused by the nav phase mode and the timeline.
_PHASE_ICONS: dict[Phase, str] = {
    Phase.SEARCH: "radar",
    Phase.CATEGORIZE: "category",
    Phase.IDENTIFY: "fingerprint",
    Phase.MATCH: "join_inner",
    Phase.TAG: "sell",
    Phase.ORGANIZE: "drive_file_move",
    Phase.ENCODE: "equalizer",
}

_PHASE_STATE_COLOR: dict[PhaseState, str] = {
    PhaseState.PENDING: "grey-5",
    PhaseState.FRESH: "positive",
    PhaseState.STALE: "warning",
    PhaseState.RUNNING: "info",
    PhaseState.FAILED: "negative",
}


class PhaseRow(NamedTuple):
    phase: Phase
    label: str
    icon: str
    state: PhaseState
    color: str
    updated_at: datetime | None
    detail: str | None


def phase_rows(book: BookUnit) -> list[PhaseRow]:
    """One row per phase, in pipeline order, describing its current state for display."""
    rows: list[PhaseRow] = []
    for phase in Phase:
        record = book.phases.get(phase)
        st = state_of(book, phase)
        rows.append(PhaseRow(
            phase=phase,
            label=_PHASE_LABELS[phase],
            icon=_PHASE_ICONS[phase],
            state=st,
            color=_PHASE_STATE_COLOR[st],
            updated_at=record.updated_at if record is not None else None,
            detail=record.detail if record is not None else None,
        ))
    return rows


def _render_review_reasons(book: BookUnit) -> None:
    """Why this book reads uncertain — the book-level analogue of a node's kind_evidence. Shown only
    when there are reasons and the book isn't already source-verified/done."""
    if book.state in (BookState.READY, BookState.ORGANIZED, BookState.ENCODED):
        return
    reasons = review_reasons(book)
    if not reasons:
        return
    ui.label("Unsure because").classes("colophon-seccap")
    with ui.column().classes("w-full q-gutter-xs"):
        for reason in reasons:
            with ui.row().classes("items-start no-wrap q-gutter-xs"):
                ui.icon("error_outline", size="1rem", color="warning").classes("q-mt-xs")
                ui.label(reason).classes("col text-caption")


def _render_identification(book: BookUnit) -> None:
    """The live local-identification evidence: what we think each identity field is, and where that
    value came from (its provenance tier). This is what the identity confidence is rolled up from."""
    rows: list[tuple[str, str, str | None]] = [
        ("Title", book.title or "—", book.provenance.get("title")),
        ("Author", ", ".join(book.authors) or "—", book.provenance.get("authors")),
        ("Series", "; ".join(s.name for s in book.series) or "—", book.provenance.get("series")),
    ]
    ui.label("Identification").classes("colophon-seccap")
    with ui.column().classes("w-full q-gutter-xs"):
        for field, value, prov in rows:
            with ui.row().classes("items-center w-full no-wrap q-gutter-sm"):
                ui.label(field).classes("colophon-muted text-caption").style("width: 3.5rem")
                ui.label(value).classes("col ellipsis")
                plabel = provenance_label(prov)
                if plabel:
                    badge = ui.badge(plabel).props("color=grey-7 outline")
                    ptip = provenance_tooltip(prov)
                    if ptip:
                        badge.tooltip(ptip)


def _fmt_sequence(value: float) -> str:
    """Render a series sequence without a needless `.0` (1.0 → "1", 1.5 → "1.5")."""
    return str(int(value)) if value == int(value) else str(value)


def embedded_tag_rows(tags: EmbeddedTags) -> list[tuple[str, str]]:
    """The (label, value) pairs to display for a file's embedded tags, in a fixed order and
    omitting any tag the file doesn't carry. Pure so it can be unit-tested."""
    ordered: list[tuple[str, str | None]] = [
        ("Title", tags.title),
        ("Album", tags.album),
        ("Artist", tags.artist),
        ("Narrator", tags.narrator),
        ("Series", tags.series),
        ("Sequence", _fmt_sequence(tags.sequence) if tags.sequence is not None else None),
        ("Year", str(tags.year) if tags.year is not None else None),
        ("Genre", tags.genre),
        ("ASIN", tags.asin),
        ("ISBN", tags.isbn),
        ("Track", str(tags.track) if tags.track is not None else None),
        ("Description", tags.description),
    ]
    return [(label, value) for label, value in ordered if value]


def _render_embedded_tags(controller, book: BookUnit) -> None:
    """The raw tags the audio file itself carries — shown next to Identification so the user can
    compare what the files claim against what we detected and chose."""
    tags = controller.embedded_tags(book)
    caption = "Embedded tags" + (" (first file)" if len(book.source_files) > 1 else "")
    ui.label(caption).classes("colophon-seccap")
    rows = embedded_tag_rows(tags) if tags is not None else []
    if not rows:
        ui.label(
            "No embedded tags in this file — identity comes from the folder or filename."
        ).classes("colophon-muted text-caption")
        return
    with ui.column().classes("w-full q-gutter-xs"):
        for field, value in rows:
            with ui.row().classes("items-start w-full no-wrap q-gutter-sm"):
                ui.label(field).classes("colophon-muted text-caption").style("width: 4.5rem")
                ui.label(value).classes("col")


_ACTION_META: dict[FixAction, tuple[str, str]] = {
    FixAction.REPROBE: ("Re-probe", "timer"),
    FixAction.ORGANIZE: ("Open Persist", "save"),
    FixAction.FILES: ("Files", "folder"),
    FixAction.MATCHES: ("Find matches", "travel_explore"),
    FixAction.ACKNOWLEDGE: ("Acknowledge", "check"),
    FixAction.DELETE: ("Delete", "delete"),
    FixAction.FIX_EXTENSION: ("Fix extension", "edit"),
    FixAction.USE_SUGGESTED: ("Use the folder's value", "done"),  # labelled with the value itself
    FixAction.USE_FOLDER_NAME: ("Use folder name", "drive_file_rename_outline"),  # and the name
}


def render(controller, book: BookUnit, *, actions: AttentionActions) -> None:
    """Read-only At-a-Glance tab for one book: derived state + confidence header, the phase
    timeline (with reserved, disabled per-phase re-run buttons), the confidence-signal
    breakdown, classification signals, and the Attention section (findings + a suggested
    next action each)."""
    from colophon.ui.workspace import (  # local: avoid import cycle
        _STATE_BADGE,
        _confidence_color,
        identity_badge,
    )

    logger.debug(f"rendering At a Glance tab for book {book.id}")

    def _action_button(action: FixAction, item: AttentionItem | None = None) -> None:
        text, icon = _ACTION_META[action]
        if action is FixAction.USE_SUGGESTED:
            if item is None or not item.suggested:
                return
            button = ui.button(f'Use "{item.suggested}"', icon=icon).props("flat dense no-caps")
            button.on_click(lambda i=item, btn=button: actions.use_suggested(i, btn))
            return
        if action is FixAction.USE_FOLDER_NAME:
            if item is None or not item.suggested:
                return
            button = ui.button(f'{text} "{item.suggested}"', icon=icon).props("flat dense no-caps")
            button.on_click(lambda i=item, btn=button: actions.use_folder_name(i, btn))
            return
        ack_key = item.key if item is not None else None
        handlers: dict[FixAction, Callable[[], None]] = {
            FixAction.REPROBE: actions.reprobe,
            FixAction.ORGANIZE: actions.organize,
            FixAction.FILES: actions.files,
            FixAction.MATCHES: actions.matches,
            FixAction.ACKNOWLEDGE: ((lambda k=ack_key: actions.acknowledge(k)) if ack_key
                                    else (lambda: None)),
            FixAction.DELETE: actions.delete,
            FixAction.FIX_EXTENSION: actions.fix_extension,
        }
        ui.button(text, icon=icon, on_click=handlers[action]).props("flat dense no-caps")

    with ui.column().classes("w-full q-gutter-xs q-pa-sm"):
        with ui.row().classes("items-center q-gutter-sm"):
            label, tone = _STATE_BADGE.get(book.state, (book.state.value, "neutral"))
            outline_badge(label, tone).tooltip(state_description(book.state))
            # The two confidences are distinct and both shown here, labelled: identity is how well all
            # the evidence (a match included) backs the book; match is the one source record's fit.
            # Identity carries its ceiling because it is a score out of what its class of evidence
            # can prove (70 locally, 95 matched, 100 confirmed), never out of 100.
            _ilabel, _icolor, _itip = identity_badge(book)
            ui.badge(f"Identity {_ilabel}").props(f"color={_icolor}").tooltip(_itip)
            # The match score measures how closely one source record fitted, so a book no source has
            # been matched against has no score: "Match 0" in red read as a failed match.
            if book.confidence > 0:
                ui.badge(f"Match {book.confidence:.0f}").props(
                    f"color={_confidence_color(book.confidence)}"
                ).tooltip(
                    "How closely the matched source record fits this book. At or above "
                    f"{controller.review_threshold():.0f}, a match marks the book Ready on its own."
                )
            else:
                ui.badge("Not matched").props("color=grey-8 outline").tooltip(
                    "No source has been matched against this book yet.")

        _render_review_reasons(book)
        if review_reasons(book) and book.state not in (
            BookState.READY, BookState.ORGANIZED, BookState.ENCODED
        ):
            with ui.row().classes("q-pl-lg q-gutter-xs"):
                ui.label(review_guidance().suggestion).classes("colophon-muted text-caption")
            with ui.row().classes("q-pl-lg q-gutter-xs q-mb-sm"):
                _action_button(FixAction.MATCHES)
        _render_identification(book)
        _render_embedded_tags(controller, book)

        ui.label("Pipeline").classes("colophon-seccap")
        with ui.column().classes("w-full q-gutter-none"):
            for row in phase_rows(book):
                with ui.row().classes("items-center w-full no-wrap q-gutter-sm q-py-xs").style(
                    "border-bottom: 1px solid var(--colophon-hairline, rgba(0,0,0,0.08))"
                ):
                    ui.icon("circle", color=row.color, size="0.625rem")
                    ui.icon(row.icon, size="1.125rem").classes("colophon-muted")
                    ui.label(row.label).classes("col")
                    ui.badge(row.state.value).props(f"color={row.color} outline").tooltip(
                        phase_state_description(row.state)
                    )
                    if row.updated_at is not None:
                        ui.label(row.updated_at.strftime("%Y-%m-%d %H:%M")).classes(
                            "colophon-muted text-caption"
                        )
                if row.detail:
                    ui.label(row.detail).classes("colophon-muted text-caption q-pl-lg")

        # Two re-run choices over THIS title's grouped files (the grouping is frozen either way, so
        # nothing re-clusters). Re-read files goes back to disk; Re-derive re-runs identification from
        # the cached files. Both run the full classify + identify flow, just with or without a disk read.
        with ui.row().classes("items-center q-gutter-sm q-mt-xs"):
            ui.label("Re-run:").classes("colophon-muted text-caption")
            reread_btn = ui.button("Re-read files", icon="sync").props("flat dense no-caps")
            reread_btn.tooltip(
                "Re-read this title's files from disk, then re-classify and re-identify. "
                "The grouping stays frozen."
            )
            rederive_btn = ui.button("Re-derive", icon="autorenew").props("flat dense no-caps")
            rederive_btn.tooltip(
                "Re-run classification and identification from the cached files, no disk read. "
                "The grouping stays frozen."
            )

            async def _reread(b=book, btn=reread_btn) -> None:
                # The action's repaint rebuilds this panel (and button), so the spinner clears itself.
                btn.props("loading=true")
                await actions.rerun_phase(b, Phase.SEARCH)

            async def _rederive(b=book, btn=rederive_btn) -> None:
                btn.props("loading=true")
                await actions.rerun_phase(b, Phase.IDENTIFY)

            reread_btn.on("click", _reread)
            rederive_btn.on("click", _rederive)

        ui.label("Confidence").classes("colophon-seccap")
        if book.confidence_signals:
            with ui.column().classes("w-full q-gutter-xs"):
                for sig in book.confidence_signals:
                    c = "positive" if sig.points >= 0 else "negative"
                    with ui.row().classes("items-center w-full no-wrap q-gutter-sm"):
                        ui.badge(f"{sig.points:+d}").props(f"color={c} outline")
                        ui.label(sig.name.replace("_", " ")).classes("col")
                        if sig.detail:
                            ui.label(sig.detail).classes("colophon-muted text-caption")
        else:
            ui.label("No confidence signals yet.").classes("colophon-muted text-caption")

        ui.label("Structure").classes("colophon-seccap")
        with ui.column().classes("w-full q-gutter-xs"):
            ui.label(
                f"Folder: {book.folder_kind.value} · Content: {book.content_kind.value} "
                f"· Structure confidence: {book.classification_confidence:.0f}"
            ).classes("text-caption")
            if book.detected_works:
                ui.label(f"Detected works ({len(book.detected_works)}):").classes("text-caption")
                for w in book.detected_works:
                    ui.label(f"• {w.label}").classes("colophon-muted text-caption q-pl-sm")
            for sig in book.classification_signals:
                sign = "+" if sig.points >= 0 else ""
                ui.label(
                    f"• {sig.name.replace('_', ' ')} ({sign}{sig.points})"
                ).classes("colophon-muted text-caption q-pl-sm")

        # A failed persist step (Organize/Encode) is surfaced here, prominently, with its recorded
        # reason and a way back to Persist to retry — not just as a muted caption in the timeline.
        failed_steps = [
            r for r in phase_rows(book)
            if r.state is PhaseState.FAILED and r.phase in (Phase.ENCODE, Phase.ORGANIZE)
        ]
        findings = controller._active_findings(book)
        if failed_steps or findings or book.missing:
            ui.label("Attention").classes("colophon-seccap")
            for r in failed_steps:
                with ui.column().classes("w-full q-gutter-none q-mb-sm"):
                    with ui.row().classes("items-center w-full no-wrap q-gutter-sm"):
                        ui.icon("error", color="negative", size="1rem")
                        ui.label(f"{r.label} failed").classes("col text-caption text-negative")
                    ui.label(r.detail or "No reason was recorded.").classes(
                        "colophon-muted text-caption q-pl-lg"
                    )
                    with ui.row().classes("q-pl-lg q-gutter-xs"):
                        _action_button(FixAction.ORGANIZE)
            for item in attention_items(book, findings):
                fc = {"error": "negative", "warn": "warning", "info": "info"}.get(
                    item.severity.value, "grey-6"
                )
                with ui.column().classes("w-full q-gutter-none q-mb-sm"):
                    with ui.row().classes("items-center w-full no-wrap q-gutter-sm"):
                        ui.icon("flag", color=fc, size="1rem")
                        ui.label(item.detail).classes("col text-caption")
                    ui.label(item.suggestion).classes("colophon-muted text-caption q-pl-lg")
                    with ui.row().classes("q-pl-lg q-gutter-xs"):
                        for action in item.actions:
                            _action_button(action, item)
