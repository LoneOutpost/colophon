"""Shared page chrome: the theme preamble plus the standard app header.

`page_header` folds the per-page boilerplate (apply_theme + setup_dark_mode, then
the elevated header with the brand icon, label, nav tabs, spacer, and dark-mode
toggle) into one context manager. The body of the `with` adds any page-specific
action buttons, which land between the spacer and the dark-mode toggle.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager

from nicegui import ui

from colophon.controller import AppController
from colophon.ui.tabs import app_tabs
from colophon.ui.theme import apply_theme, dark_mode_button, setup_dark_mode

# Quasar gives a menu's choices the role of list items, which a menu may not hold.
ui.menu_item.default_props("role=menuitem")


def name_control[E: ui.element](element: E, name: str) -> E:
    """Give a control its accessible name. Assigns the attribute instead of going through `.props()`
    with a string, because names carry tag and folder text and a quote in one could add a prop."""
    element.props["aria-label"] = name
    return element


def pressable[E: ui.element](element: E, on_press: Callable[[], object], *, name: str = "") -> E:
    """Make an element that is not a button work as one: a click, Enter or Space runs `on_press`.
    Without `name`, a screen reader reads the element's own text."""
    if name:
        name_control(element, name)
    element.classes("cursor-pointer").props("role=button tabindex=0")
    for event in ("click", "keydown.enter", "keydown.space.prevent"):
        element.on(event, lambda: on_press(), args=[])
    return element


@contextmanager
def help_button(name: str) -> Iterator[None]:
    """A question-mark button that opens a small panel, filled by the body of the `with`. A tooltip
    would only show on hover, so it could not be read from the keyboard or on a touch screen."""
    with name_control(ui.button(icon="help_outline"), name).props("flat dense round").classes(
        "colophon-muted"
    ):
        # Text, not choices, so it is announced as a dialog and not as a menu.
        with name_control(ui.menu(), name).props("role=dialog"), ui.element("div").classes(
            "colophon-help q-pa-md"
        ):
            yield


def hold_open[E: ui.element](element: E) -> E:
    """While `element` is in a dialog, Escape does not close that dialog. For a running job, or results
    that took a while to get and have not been applied. See ui/assets/dialog_escape.js."""
    return element.props("data-hold")


def escape_presses(button: ui.button) -> ui.button:
    """Make Escape press this button instead of only closing the dialog. For a last step whose Close
    also refreshes the page or clears the selection."""
    return button.props("data-dismiss")


def heading(text: str, level: int) -> ui.label:
    """A label that screen readers list as a heading, so a page can be skimmed by its structure."""
    return ui.label(text).props(f"role=heading aria-level={level}")


def outline_badge(label: str, tone: str) -> ui.badge:
    """An outlined badge in one of the theme's checked text tones (see `BADGE_TEXT_LIGHT`)."""
    return ui.badge(label).props("outline").classes(f"colophon-tone-{tone}")


def tone_icon(name: str, tone: str, *, size: str) -> ui.icon:
    """An icon in one of the same checked tones, which change with light and dark mode."""
    return ui.icon(name, size=size).style(f"color: var(--colophon-tone-{tone})")


def brand_mark() -> None:
    """The Colophon emblem for the app header. Renders both tone variants; CSS shows
    the warm-ink mark on the light header and the warm-paper mark on the dark header
    (via `body--dark`), so one brand mark reads on either surface."""
    # width/height attributes give the mark a sane size immediately, before the
    # stylesheet loads — otherwise a slow page (the Library) briefly paints the SVG at
    # its 1254px natural size. The .colophon-brand CSS then refines to the responsive
    # height once applied.
    ui.html(
        '<img src="/assets/brand/colophon-mark-light.svg" alt="Colophon" width="44" height="44"'
        ' class="colophon-brand colophon-brand-light">'
        '<img src="/assets/brand/colophon-mark-dark.svg" alt="" aria-hidden="true" width="44" height="44"'
        ' class="colophon-brand colophon-brand-dark">'
    )


@contextmanager
def page_header(
    controller: AppController, active: str, *, label: str = "Colophon"
) -> Iterator[None]:
    """Standard page chrome. `active` is the nav tab to highlight; `label` defaults to
    the app name. The header shows the Colophon brand mark (uniform across pages).
    Action buttons added in the `with` body appear between the spacer and the dark-mode
    toggle."""
    apply_theme()
    dark = setup_dark_mode()
    with ui.header(elevated=True).classes("items-center q-px-md"):
        brand_mark()
        heading(label, 1).classes("text-h6 q-ml-sm text-weight-medium")
        app_tabs(controller, active)
        ui.space()
        yield
        jobs_indicator(controller)
        dark_mode_button(dark)


def jobs_indicator(controller: AppController) -> None:
    """A cross-session indicator of running background jobs (scan, re-probe, encode).
    Reads the shared server-side registry, so every open browser shows the same live set. A compact
    spinner + count chip in the app bar, click for a popover with each job's progress; hidden when
    idle. A short poll keeps it live without a websocket push. The button and menu are persistent —
    only the inner list re-renders — so an open popover stays open while its progress updates."""
    btn = ui.button().props("flat dense round").classes("colophon-jobs-chip")
    name_control(btn, "Active jobs")
    with btn:
        ui.spinner(size="sm", color="primary")
        badge = ui.badge("").props("floating color=primary rounded")
        # Progress, not choices, so it is announced as a dialog and not as a menu.
        with name_control(ui.menu(), "Active jobs").props(
            "role=dialog anchor='bottom right' self='top right'"
        ).classes("colophon-jobs-menu"):
            ui.item_label("Active jobs").props("header").classes("text-weight-medium")

            @ui.refreshable
            def job_list() -> None:
                for j in controller.active_jobs():
                    with ui.item(), ui.item_section():
                        ui.item_label(j.label)
                        frac = j.fraction
                        if frac is not None:
                            ui.linear_progress(value=frac, size="0.375rem").props(
                                "instant-feedback rounded color=primary"
                            ).classes("q-mt-xs")
                            tail = f" · {j.detail}" if j.detail else ""
                            ui.item_label(f"{j.done} / {j.total}{tail}").props("caption")
                        elif j.detail:
                            ui.item_label(j.detail).props("caption")

            job_list()

    def tick() -> None:
        jobs = controller.active_jobs()
        btn.set_visibility(bool(jobs))
        badge.set_text(str(len(jobs)))
        job_list.refresh()

    ui.timer(1.5, tick)
    tick()


@contextmanager
def page_toolbar(*, sticky: bool = False) -> Iterator[None]:
    """A recessive sub-header band for a page's controls and state-of-play, set off from
    the body by a surface step and a hairline rule (the page -> surface -> line tonal
    rule). Put the page's control row(s) and any summary/worklist inside the `with` body;
    the page body that follows sits on the warm page background, so the two zones read as
    distinct. Shared so every page gains the same hierarchy in one place.

    `sticky=True` pins the band to the top of the scroll area (just below the app bar) so
    its controls stay reachable while a long body scrolls."""
    classes = "colophon-toolbar w-full q-gutter-xs q-pa-none"
    if sticky:
        classes += " colophon-toolbar-sticky"
    with ui.column().classes(classes):
        yield


@contextmanager
def page_footer() -> Iterator[ui.column]:
    """A sticky bottom band, the mirror of `page_toolbar(sticky=True)`: it pins page-level
    state to the bottom of the scroll area so it stays visible without scrolling past a long
    body. Put the footer content inside the `with` body; the
    yielded column is returned so the caller can show/hide the band with `.set_visibility(...)`
    (it starts hidden) and an idle page reclaims the space."""
    with ui.column().classes("colophon-footer w-full q-gutter-xs q-pa-none") as col:
        col.set_visibility(False)  # revealed by the caller once there is something to show
        yield col


def body_column(measure: str = "full") -> ui.column:
    """The standard page body column, returned for pages that clear and rebuild it
    dynamically (the graph worklist). Most pages use `page_body` instead. One gutter and
    block rhythm everywhere: `measure="full"` fills the width (dense lists, trees, card
    grids); `measure="read"` caps a left-anchored reading column so forms and prose never
    stretch to an unscannable width."""
    col = ui.column().classes("w-full q-pa-md gap-4")
    if measure == "read":
        col.classes("colophon-measure-read")
    return col


@contextmanager
def page_body(measure: str = "full") -> Iterator[None]:
    """The standard page content region below the header (and optional `page_toolbar`).
    See `body_column` for the `measure` options. Use this context-manager form on pages
    whose body is built once; use `body_column` where the body is rebuilt on the fly."""
    with body_column(measure):
        yield


@contextmanager
def empty_state(icon: str, heading: str, body: str | None = None) -> Iterator[None]:
    """A calm empty / first-run state: a muted icon, a bookish (Spectral) heading, an
    optional supporting line, and room for a call-to-action added in the `with` body.
    Teaches what belongs here instead of just stating that it's empty."""
    with ui.column().classes("w-full items-center q-pa-lg gap-2 colophon-empty"):
        ui.icon(icon).classes("colophon-empty-icon")
        ui.label(heading).classes("colophon-empty-head")
        if body:
            ui.label(body).classes("colophon-empty-body")
        yield


@contextmanager
def page_section(title: str, subtitle: str | None = None) -> Iterator[None]:
    """A titled content card: a heading, an optional caption, and a body stack that the
    `with` body fills. Shared so every page groups content the same way (settings panels,
    stats blocks), instead of each page carrying its own near-identical section helper."""
    with ui.card().classes("w-full q-pa-md"):
        heading(title, 2).classes("text-subtitle1 text-weight-medium")
        if subtitle:
            ui.label(subtitle).classes("text-caption colophon-muted q-mb-xs")
        with ui.column().classes("w-full gap-3 q-mt-sm"):
            yield
