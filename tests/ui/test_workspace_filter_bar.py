"""The Books pane gives its height to books: the facet filters stay closed until they are wanted, and
say how many are active so a closed panel never hides why the list is short."""

from nicegui.events import GenericEventArguments, handle_event

from tests.ui.test_workspace_selection import _render, library, loop_registered  # noqa: F401


def _panel(workspace):
    return next(e for e in list(workspace._client.elements.values())
                if "colophon-facets" in e._classes)


def _facet(workspace, label):
    return next(e for e in workspace._of("Select") if e._props.get("label") == label)


async def test_facets_start_closed_and_the_button_opens_them(loop_registered, library):  # noqa: F811
    controller, _ids = library
    workspace = await _render(controller)
    assert _panel(workspace).visible is False
    assert workspace.button("Filters")._props["aria-expanded"] == "false"
    workspace.click("Filters")
    await workspace.settle(5)
    assert _panel(workspace).visible is True
    assert workspace.button("Filters")._props["aria-expanded"] == "true"


async def test_the_button_counts_active_facets_even_when_closed(loop_registered, library):  # noqa: F811
    controller, _ids = library
    workspace = await _render(controller)
    workspace.click("Filters")
    _facet(workspace, "State").set_value(["ready"])
    _facet(workspace, "Missing").set_value(["cover", "year"])
    await workspace.settle(5)
    workspace.click("Filters (2)")
    await workspace.settle(5)
    assert _panel(workspace).visible is False
    assert workspace.button("Filters (2)")


async def test_a_row_shows_one_genre_and_counts_the_rest(loop_registered, library):  # noqa: F811
    # Three chips in the default pane width shrank to empty boxes.
    controller, ids = library
    book = controller.get_book(ids[0])
    book.genres = ["Science Fiction", "Dystopian", "Fantasy"]
    controller.ctx.books.upsert(book)
    workspace = await _render(controller)
    chips = [c.text for c in workspace._of("Chip") if "colophon-tag-chip" in c._classes]
    assert chips == ["Science Fiction", "+2"]


async def test_the_sort_button_is_named_after_the_order_in_force(loop_registered, library):  # noqa: F811
    controller, _ids = library
    workspace = await _render(controller)
    item = next(e for e in workspace._of("MenuItem")
                if any(getattr(d, "text", "") == "Worst first" for d in [e, *e.descendants()]))
    with workspace._client:
        for listener in list(item._event_listeners.values()):
            if listener.type == "click":
                handle_event(listener.handler,
                             GenericEventArguments(sender=item, client=workspace._client, args={}))
    await workspace.settle(5)
    assert any(b._props.get("aria-label") == "Sort: Worst first" for b in workspace._of("Button"))
