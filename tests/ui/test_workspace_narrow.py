"""Below the three-pane width the Library shows one pane at a time. The server decides which; the CSS
only applies it on a narrow window, so a wide one is unaffected."""

from nicegui.events import GenericEventArguments, handle_event

from tests.ui.test_workspace_selection import _render, library, loop_registered  # noqa: F401


def _shown(workspace) -> str:
    row = next(e for e in list(workspace._client.elements.values()) if "colophon-panes" in e._classes)
    (shown,) = [c.removeprefix("show-") for c in row._classes if c.startswith("show-")]
    return shown


def _pressed(workspace) -> list[str]:
    return [b.text for b in workspace._of("Button") if b._props.get("aria-pressed") == "true"]


async def test_it_starts_on_the_books(loop_registered, library):  # noqa: F811
    controller, _ids = library
    workspace = await _render(controller)
    assert _shown(workspace) == "books"
    assert _pressed(workspace) == ["Books"]


async def test_opening_a_book_shows_its_details(loop_registered, library):  # noqa: F811
    controller, _ids = library
    workspace = await _render(controller)
    workspace.click_row("Book 1")
    await workspace.settle(10)
    assert _shown(workspace) == "details"
    workspace.click("Books")
    assert _shown(workspace) == "books"


async def test_ticking_a_book_stays_on_the_list(loop_registered, library):  # noqa: F811
    # Selecting several books means ticking one after another; jumping to Details would lose the list.
    controller, _ids = library
    workspace = await _render(controller)
    workspace.select_row(0)
    await workspace.settle(10)
    assert _shown(workspace) == "books"


async def test_choosing_a_navigator_entry_shows_its_books(loop_registered, library):  # noqa: F811
    controller, _ids = library
    workspace = await _render(controller)
    workspace.click("Browse")
    assert _shown(workspace) == "browse"
    workspace.choose_nav("Queue (3)")
    await workspace.settle(10)
    assert _shown(workspace) == "books"


async def test_a_deep_link_opens_on_the_details(loop_registered, library):  # noqa: F811
    controller, ids = library
    workspace = await _render(controller, open_book_id=ids[0])
    assert _shown(workspace) == "details"


async def test_stepping_through_the_list_keeps_it_in_view(loop_registered, library):  # noqa: F811
    controller, _ids = library
    workspace = await _render(controller)
    workspace.press("j", "KeyJ")
    await workspace.settle(10)
    assert _shown(workspace) == "books"
    workspace.press("Enter", "Enter")
    await workspace.settle(10)
    assert _shown(workspace) == "details"


async def test_the_skip_link_brings_the_books_into_view(loop_registered, library):  # noqa: F811
    controller, _ids = library
    workspace = await _render(controller)
    workspace.click("Details")
    link = next(e for e in list(workspace._client.elements.values()) if "colophon-skip" in e._classes)
    for listener in link._event_listeners.values():
        handle_event(listener.handler, GenericEventArguments(sender=link, client=workspace._client, args={}))
    assert _shown(workspace) == "books"


async def test_reviewing_weak_books_from_match_shows_the_list(loop_registered, library, monkeypatch):  # noqa: F811
    controller, _ids = library
    review = {}

    async def _match_dialog(_controller, *, on_review_weak, **_kwargs) -> None:
        review["run"] = on_review_weak

    monkeypatch.setattr("colophon.ui.workspace.match_dialog", _match_dialog)
    workspace = await _render(controller)
    workspace.click("Details")
    match = [b for b in workspace._of("Button") if "colophon-stage" in b._classes][1]
    for listener in match._event_listeners.values():
        handle_event(listener.handler, GenericEventArguments(sender=match, client=workspace._client, args={}))
    await workspace.settle(10)
    review["run"]()
    assert _shown(workspace) == "books"
