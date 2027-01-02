"""Guard: shipped theme tokens must meet WCAG 2.2 AA. Imports the same constants
ui/theme.py uses, so a future token edit that regresses a ratio fails CI."""

from colophon.ui.theme import (
    _CSS,
    ACCENT_DARK,
    ACCENT_LIGHT,
    BADGE_TEXT_LIGHT,
    BORDER_DARK,
    BORDER_LIGHT,
    INFO,
    MUTED_DARK,
    MUTED_LIGHT,
    NEGATIVE,
    PAGE_DARK,
    POSITIVE,
    PRIMARY,
    SURFACE_DARK,
    SURFACE_LIGHT,
    WARNING,
)

WHITE = "#ffffff"


def _lin(c: float) -> float:
    c /= 255
    return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4


def _lum(hex_: str) -> float:
    h = hex_.lstrip("#")
    r, g, b = (int(h[i : i + 2], 16) for i in (0, 2, 4))
    return 0.2126 * _lin(r) + 0.7152 * _lin(g) + 0.0722 * _lin(b)


def _ratio(a: str, b: str) -> float:
    la, lb = _lum(a), _lum(b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def test_status_badge_fills_pass_white_text():
    for fill in (POSITIVE, WARNING, NEGATIVE):
        assert _ratio(WHITE, fill) >= 4.5, f"{fill} fails white-text AA"


def test_notifications_are_white_text_on_a_dark_enough_fill():
    assert _ratio(WHITE, INFO) >= 4.5
    # Quasar gives the warning one dark text, which does not pass on this fill.
    assert ".q-notification.bg-warning { --q-dark: #fff; }" in _CSS


def test_light_accent_passes_as_fill_and_as_text():
    assert _ratio(WHITE, PRIMARY) >= 4.5          # filled button label
    assert _ratio(PRIMARY, SURFACE_LIGHT) >= 4.5  # .text-primary / link
    assert _ratio(ACCENT_LIGHT, SURFACE_LIGHT) >= 4.5  # section caption


def test_dark_accent_passes_as_text_and_with_dark_button_label():
    assert _ratio(ACCENT_DARK, SURFACE_DARK) >= 4.5   # dark caption / .text-primary
    assert _ratio(PAGE_DARK, ACCENT_DARK) >= 4.5       # dark filled button uses ink label


def test_muted_text_passes_both_modes():
    assert _ratio(MUTED_LIGHT, SURFACE_LIGHT) >= 4.5
    assert _ratio(MUTED_DARK, SURFACE_DARK) >= 4.5


def test_control_border_passes_both_modes():
    assert _ratio(BORDER_LIGHT, SURFACE_LIGHT) >= 3.0
    assert _ratio(BORDER_DARK, SURFACE_DARK) >= 3.0


def test_outlined_state_badge_text_passes_both_modes():
    # An outline badge is coloured text on the card, so the fill colours above do not vouch for it.
    from colophon.ui.theme import BADGE_TEXT_DARK, BADGE_TEXT_LIGHT

    assert set(BADGE_TEXT_LIGHT) == set(BADGE_TEXT_DARK) == {
        "neutral", "positive", "warning", "negative", "info"}
    for tone, colour in BADGE_TEXT_LIGHT.items():
        assert _ratio(colour, SURFACE_LIGHT) >= 4.5, f"{tone} fails on the light surface"
    for tone, colour in BADGE_TEXT_DARK.items():
        assert _ratio(colour, SURFACE_DARK) >= 4.5, f"{tone} fails on the dark surface"


def _over(rgba: str, surface: str) -> str:
    """The solid colour a translucent wash makes on `surface`."""
    *rgb, alpha = (float(v) for v in rgba.removeprefix("rgba(").removesuffix(")").split(","))
    base = (int(surface[i : i + 2], 16) for i in (1, 3, 5))
    return "#" + "".join(f"{round(c * alpha + b * (1 - alpha)):02x}" for c, b in zip(rgb, base, strict=True))


def test_outlined_state_badge_text_passes_on_a_selected_row():
    from colophon.ui.theme import _DARK_VARS, _LIGHT_VARS, BADGE_TEXT_DARK, BADGE_TEXT_LIGHT

    for tones, variables, surface in ((BADGE_TEXT_LIGHT, _LIGHT_VARS, SURFACE_LIGHT),
                                      (BADGE_TEXT_DARK, _DARK_VARS, SURFACE_DARK)):
        selected = _over(variables["colophon-sel"], surface)
        for tone, colour in tones.items():
            assert _ratio(colour, selected) >= 4.5, f"{tone} {colour} fails on {selected}"


def test_every_book_state_badge_uses_a_checked_tone():
    from colophon.core.models import BookState
    from colophon.ui.theme import BADGE_TEXT_LIGHT
    from colophon.ui.workspace import _STATE_BADGE

    assert set(_STATE_BADGE) == set(BookState)
    assert {tone for _label, tone in _STATE_BADGE.values()} <= set(BADGE_TEXT_LIGHT)


def test_pipeline_states_and_problem_icons_use_a_checked_tone():
    # The plain palette colours are fills for white text. As text or icons they fail in dark mode.
    from nicegui import Client, ui
    from nicegui.page import page

    from colophon.core.models import PhaseState
    from colophon.ui.attention import _SEVERITY_ICON
    from colophon.ui.chrome import tone_icon
    from colophon.ui.state_panel import _PHASE_STATE_COLOR

    assert set(_PHASE_STATE_COLOR) == set(PhaseState)
    used = {*_PHASE_STATE_COLOR.values(), *(tone for _icon, tone in _SEVERITY_ICON.values())}
    assert used <= set(BADGE_TEXT_LIGHT)
    with Client(page("/")):
        icon = tone_icon("info", "info", size="1rem")
    assert isinstance(icon, ui.icon)
    assert icon._style["color"] == "var(--colophon-tone-info)"
    assert not [c for c in icon._classes if c.startswith("text-")]


def test_no_outlined_badge_takes_a_plain_palette_colour():
    """`outline_badge` and `colophon-chip` have checked text colours. A `color=` prop has none."""
    import re
    from pathlib import Path

    import colophon.ui

    sources = Path(colophon.ui.__file__).parent.glob("*.py")
    found = [f"{path.name}: {line.strip()}" for path in sources for line in path.read_text().splitlines()
             if re.search(r"ui\.badge\(.*color=\S+ outline", line) and "colophon-chip" not in line]
    assert not found


def test_status_bar_counts_pass_white_text():
    from colophon.ui.workspace import _STATUS_BADGES

    grey = {"grey-6": "#9e9e9e", "grey-7": "#757575", "grey-8": "#616161"}  # Quasar's palette
    for _state, label, colour in _STATUS_BADGES:
        if colour in grey:
            assert _ratio(WHITE, grey[colour]) >= 4.5, f"{label} fails white-text AA"


def test_plain_state_colours_used_as_text_become_the_checked_tones():
    for tone in ("positive", "warning", "negative", "info"):
        assert f".text-{tone} {{ color: var(--colophon-tone-{tone}) !important; }}" in _CSS


def test_keyboard_focus_is_outlined_in_a_colour_that_stands_out():
    from colophon.ui.theme import PAGE_LIGHT

    assert ":focus-visible" in _CSS and "outline: 2px solid var(--colophon-accent) !important" in _CSS
    for accent, surfaces in ((ACCENT_LIGHT, (SURFACE_LIGHT, PAGE_LIGHT)),
                             (ACCENT_DARK, (SURFACE_DARK, PAGE_DARK))):
        assert all(_ratio(accent, surface) >= 3.0 for surface in surfaces)
