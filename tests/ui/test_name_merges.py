"""The Manage page's list of names that are probably one name written two ways."""

from types import SimpleNamespace

import pytest
from nicegui.client import Client
from nicegui.page import page

from colophon.adapters.config import Config
from colophon.app_context import AppContext
from colophon.controller import AppController
from colophon.core.models import BookUnit, SeriesRef
from colophon.ui.manage import render_manage
from colophon.ui.theme import _CSS
from tests.ui.test_workspace_selection import _Workspace, loop_registered  # noqa: F401

_CLASH = "Book 3: The Third Option, Transfer of Power"


@pytest.fixture
def controller(tmp_path):
    ctx = AppContext.create(Config(
        db_path=tmp_path / "db.sqlite", library_root=tmp_path / "lib",
        scan_paths=[tmp_path / "ingest"],
    ))
    for n, (author, series, number, title) in enumerate((
        ("Alan Furst", None, None, "Night Soldiers"),
        ("Furst, Alan", None, None, "Dark Star"),
        ("Furst, Alan", None, None, "Red Gold"),
        ("Vince Flynn", "Mitch Rapp", 3.0, "Transfer of Power"),
        ("Vince Flynn", "Mitch Rapp", 8.0, "Consent to Kill"),
        ("Vince Flynn", "Rapp", 3.0, "The Third Option"),
    )):
        book = BookUnit.new(source_folder=tmp_path / "ingest" / str(n))
        book.title, book.authors = title, [author]
        if series:
            book.series = [SeriesRef(name=series, sequence=number)]
        ctx.books.upsert(book)
    yield AppController(ctx)
    ctx.close()


class _Page(_Workspace):
    def named(self, name: str):
        return next(b for b in self._of("Button") if b._props.get("aria-label") == name)

    def press(self, button) -> None:
        # By text through the shared helper, which takes the first match: single this one out.
        text, button.text = button.text, "__pressed__"
        self.click("__pressed__")
        button.text = text

    async def settle(self) -> None:
        import asyncio
        for _ in range(20):
            await asyncio.sleep(0.01)


def _page(controller, kind: str, needle: str = "") -> _Page:
    client = Client(page("/manage"))
    with client:
        render_manage(controller, kind, needle)
    return _Page(client)


def _authors(controller) -> set[str]:
    return {a for b in controller.ctx.books.list_all() for a in b.authors}


async def test_a_suggestion_shows_each_name_with_its_books(loop_registered, controller):  # noqa: F811
    shown = _page(controller, "author")
    assert "Alan Furst (1 book) and Furst, Alan (2 books)" in shown.labels()
    assert not any("share a number" in t for t in shown.labels())


async def test_the_merge_starts_from_the_suggested_name_and_can_be_undone(loop_registered, controller):  # noqa: F811
    shown = _page(controller, "author")
    shown.press(shown.named("Merge Alan Furst and Furst, Alan"))
    await shown.settle()
    assert _target(shown).value == "Alan Furst"
    shown.press([b for b in shown._of("Button") if b.text == "Merge"][-1])
    await shown.settle()
    assert _authors(controller) == {"Alan Furst", "Vince Flynn"}
    assert not any("Furst, Alan" in (t or "") for t in _visible(shown))
    shown.click("Undo")
    await shown.settle()
    assert "Alan Furst (1 book) and Furst, Alan (2 books)" in shown.labels()


def _visible(shown) -> list[str]:
    """Labels outside dialogs, which stay in the element list after they close."""
    return [e.text for e in shown._of("Label")
            if not any(type(a).__name__ == "Dialog" for a in e.ancestors())]


def _target(shown):
    # A text box, so that what it shows is what is saved. In a select, a typed name counted only
    # after Enter, and pressing Merge used the suggested one instead.
    return next(e for e in shown._of("Input") if e._props.get("label") == "Merge into")


async def test_a_typed_target_is_used(loop_registered, controller):  # noqa: F811
    shown = _page(controller, "author")
    shown.press(shown.named("Merge Alan Furst and Furst, Alan"))
    await shown.settle()
    with shown._client:
        _target(shown).set_value("A. Furst")
    shown.press([b for b in shown._of("Button") if b.text == "Merge"][-1])
    await shown.settle()
    assert _authors(controller) == {"A. Furst", "Vince Flynn"}


async def test_a_merge_that_changes_nothing_says_so(loop_registered, controller, monkeypatch):  # noqa: F811
    said: list[str] = []
    monkeypatch.setattr("colophon.ui.manage.ui.notify", lambda text, **_kw: said.append(text))
    monkeypatch.setattr(controller, "merge_catalog_entries",
                        lambda *_a: SimpleNamespace(batch_id=None, affected_count=0, affected_ids=[]))
    shown = _page(controller, "author")
    shown.press(shown.named("Merge Alan Furst and Furst, Alan"))
    await shown.settle()
    shown.press([b for b in shown._of("Button") if b.text == "Merge"][-1])
    await shown.settle()
    assert said == ["No books were changed"]


async def test_focus_moves_to_the_next_suggestion(loop_registered, controller, monkeypatch):  # noqa: F811
    # The pressed button is rebuilt away, which would leave focus at the top of the page.
    ran: list[str] = []
    monkeypatch.setattr(Client, "run_javascript", lambda _self, code, **_kw: ran.append(code))
    shown = _page(controller, "genre")
    shown.click("1 in Series")
    await shown.settle()
    merge = shown.named("Merge Mitch Rapp and Rapp")
    assert f"getHtmlElement({merge.id})" in ran[-1]
    shown.press(shown.named("Keep separate: Mitch Rapp and Rapp"))
    await shown.settle()
    other = next(b for b in shown._of("Button") if b.text == "1 in Authors")
    assert f"getHtmlElement({other.id})" in ran[-1]


async def test_focus_moves_on_after_a_merge(loop_registered, controller, monkeypatch):  # noqa: F811
    ran: list[str] = []
    monkeypatch.setattr(Client, "run_javascript", lambda _self, code, **_kw: ran.append(code))
    shown = _page(controller, "author")
    shown.press(shown.named("Merge Alan Furst and Furst, Alan"))
    await shown.settle()
    ran.clear()
    shown.press([b for b in shown._of("Button") if b.text == "Merge"][-1])
    await shown.settle()
    other = next(b for b in shown._of("Button") if b.text == "1 in Series")
    assert f"getHtmlElement({other.id})" in ran[-1]


async def test_another_target_can_be_chosen(loop_registered, controller):  # noqa: F811
    shown = _page(controller, "author")
    shown.press(shown.named("Merge Alan Furst and Furst, Alan"))
    await shown.settle()
    shown.press(shown.named("Use Furst, Alan"))
    shown.press([b for b in shown._of("Button") if b.text == "Merge"][-1])
    await shown.settle()
    assert _authors(controller) == {"Furst, Alan", "Vince Flynn"}


async def test_a_long_list_of_names_scrolls_by_itself(loop_registered, controller):  # noqa: F811
    # With 80 names selected, Cancel and Merge were thousands of pixels down.
    shown = _page(controller, "author")
    shown.press(shown.named("Merge Alan Furst and Furst, Alan"))
    await shown.settle()
    names = shown.named("Use Furst, Alan").parent_slot.parent
    assert "colophon-merge-names" in names._classes
    assert ".colophon-merge-names { max-height: 10rem; overflow-y: auto; }" in _CSS
    assert "Merge" not in [getattr(e, "text", "") for e in names.descendants()]


async def test_books_that_would_share_a_number_are_named_in_the_list_and_before_the_merge(
    loop_registered, controller,  # noqa: F811
):
    shown = _page(controller, "series")
    assert _visible(shown).count(_CLASH) == 1
    shown.press(shown.named("Merge Mitch Rapp and Rapp"))
    await shown.settle()
    assert shown.labels().count(_CLASH) == 2
    shown.press([b for b in shown._of("Button") if b.text == "Merge"][-1])   # a warning, not a block
    await shown.settle()
    assert {s.name for b in controller.ctx.books.list_all() for s in b.series} == {"Mitch Rapp"}


async def test_keep_separate_removes_the_suggestion_for_good(loop_registered, controller):  # noqa: F811
    shown = _page(controller, "author")
    shown.press(shown.named("Keep separate: Alan Furst and Furst, Alan"))
    await shown.settle()
    assert not any("(2 books)" in (t or "") for t in _visible(shown))
    assert _authors(controller) == {"Alan Furst", "Furst, Alan", "Vince Flynn"}
    assert not any("(2 books)" in (t or "") for t in _visible(_page(controller, "author")))


async def test_suggestions_for_other_kinds_are_one_press_away(loop_registered, controller):  # noqa: F811
    shown = _page(controller, "genre")
    shown.click("1 in Series")
    await shown.settle()
    assert "Mitch Rapp (2 books) and Rapp (1 book)" in _visible(shown)


async def test_the_filter_narrows_the_suggestions(loop_registered, controller):  # noqa: F811
    shown = _page(controller, "author")
    box = next(e for e in shown._of("Input") if e._props.get("aria-label") == "Filter entries")
    with shown._client:
        box.set_value("rapp")
    await shown.settle()
    assert not any("(2 books)" in (t or "") for t in _visible(shown))
    assert any(b.text == "1 in Series" for b in shown._of("Button"))
    with shown._client:
        box.set_value("furst")
    await shown.settle()
    assert any("(2 books)" in (t or "") for t in _visible(shown))
    assert not any(b.text == "1 in Series" for b in shown._of("Button"))
