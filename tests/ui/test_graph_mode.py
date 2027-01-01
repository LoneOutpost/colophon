"""/graph takes its view from the URL, so a stale or mistyped `mode` must still open a page."""

import pytest

from colophon.ui.graph_view import graph_mode


@pytest.mark.parametrize("mode", ["explorer", "classic"])
def test_a_known_mode_is_kept(mode):
    assert graph_mode(mode) == mode


@pytest.mark.parametrize("mode", ["tree", "", None])
def test_an_unknown_mode_opens_the_default_view(mode):
    assert graph_mode(mode) == "explorer"
