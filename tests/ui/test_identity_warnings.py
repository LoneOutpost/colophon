"""How a doubted title or author is shown: the same message and fixes on both tabs, worded so the
button says what it will do, and a list icon that names the problem."""

from pathlib import Path
from types import SimpleNamespace

import pytest
from nicegui.client import Client
from nicegui.page import page

from colophon.adapters.config import Config
from colophon.app_context import AppContext
from colophon.controller import AppController
from colophon.core.attention import attention_items
from colophon.core.guidance import FixAction
from colophon.core.identity_doubts import refresh_identity_doubts
from colophon.core.models import (
    BookUnit,
    EmbeddedTags,
    Finding,
    FindingCode,
    FindingSeverity,
    Phase,
    PhaseState,
    SourceFile,
)
from colophon.core.phases import mark
from colophon.ui.attention import _fix_label, action_button
from tests.ui.test_workspace_selection import _render, loop_registered  # noqa: F401


@pytest.fixture
def make_book(tmp_path: Path):
    ctx = AppContext.create(Config(
        db_path=tmp_path / "db.sqlite", library_root=tmp_path / "lib", scan_paths=[tmp_path / "ingest"]))
    controller = AppController(ctx)

    def _make(folder: str, title: str, authors: list[str], *, artist: str, prov: dict[str, str]) -> BookUnit:
        src = tmp_path / "ingest" / folder
        src.mkdir(parents=True)
        (src / "a.mp3").write_bytes(b"")
        book = BookUnit.new(source_folder=src)
        book.title, book.authors = title, authors
        book.provenance.update(prov)
        book.source_files = [SourceFile(path=src / "a.mp3", size=1, duration_seconds=1.0, ext="mp3",
                                        tags=EmbeddedTags(artist=artist))]
        refresh_identity_doubts(book)
        ctx.books.upsert(book)
        return book

    yield controller, _make
    ctx.close()


def _cut_title(make):
    return make("Jules Verne/Twenty Thousand Leagues Under the Sea", "Twenty Thousand Lea", ["Jules Verne"],
                artist="Jules Verne", prov={"title": "tag"})


def _extra_author(make):
    return make("Terry Pratchett/Good Omens", "Good Omens", ["Terry Pratchett", "Neil Gaiman", "Don Punchatz"],
                artist="Terry Pratchett; Neil Gaiman", prov={"authors": "audnexus"})


def _warning_buttons(workspace) -> list:
    boxes = [e for e in list(workspace._client.elements.values()) if "colophon-attention-item" in e._classes]
    return [[d for d in box.descendants() if type(d).__name__ == "Button"] for box in boxes]


async def test_a_doubted_title_reads_the_same_on_both_tabs(loop_registered, make_book):  # noqa: F811
    controller, make = make_book
    workspace = await _render(controller, open_book_id=_cut_title(make).id)
    assert workspace.labels().count('Title "Twenty Thousand Lea" looks cut off at the end') == 2
    details, glance = _warning_buttons(workspace)
    assert [b.text for b in details] == [b.text for b in glance] == [
        'Use folder title "Twenty Thousand Leagues Under the Sea"', "Find matches", "Dismiss"]
    # Quasar capitalises button text by default, which hides how the title will be written.
    assert all("no-caps" in b._props for b in details + glance)


async def test_an_extra_author_is_named_on_the_button_that_removes_them(loop_registered, make_book):  # noqa: F811
    controller, make = make_book
    book = _extra_author(make)
    workspace = await _render(controller, open_book_id=book.id)
    label = controller.source_label("audnexus")
    assert label != "audnexus"
    assert f"Only {label} lists Don Punchatz as an author" in workspace.labels()

    workspace.click("Remove Don Punchatz")
    await workspace.settle()
    assert controller.get_book(book.id).authors == ["Terry Pratchett", "Neil Gaiman"]
    assert _warning_buttons(workspace) == []


async def test_dismissing_keeps_the_value(loop_registered, make_book):  # noqa: F811
    controller, make = make_book
    book = _cut_title(make)
    workspace = await _render(controller, open_book_id=book.id)
    workspace.click("Dismiss")
    await workspace.settle()
    assert controller.get_book(book.id).title == "Twenty Thousand Lea"
    assert _warning_buttons(workspace) == []


async def test_the_list_icon_says_what_is_wrong(loop_registered, make_book):  # noqa: F811
    controller, make = make_book
    _cut_title(make)
    workspace = await _render(controller)
    [icon] = [e for e in workspace._of("Icon") if e._props.get("name") == "warning_amber"]
    assert icon._props["role"] == "img"
    assert icon._props["aria-hidden"] == "false"  # Quasar hides every icon from screen readers
    assert icon._props["aria-label"] == "Needs review: the title looks wrong"


async def test_details_has_no_files_button_that_goes_nowhere(loop_registered, make_book):  # noqa: F811
    # "Files" opens the Details tab, so it is only useful on At a Glance.
    controller, make = make_book
    book = make("Agatha Christie/Mixed", "Mixed", ["Agatha Christie"], artist="Agatha Christie", prov={})
    book.findings = [Finding(code=FindingCode.DUP_FORMAT, severity=FindingSeverity.WARN, detail="mp3 and m4b")]
    controller.ctx.books.upsert(book)
    workspace = await _render(controller, open_book_id=book.id)
    details, glance = _warning_buttons(workspace)
    assert [b.text for b in details] == ["Dismiss"]
    assert [b.text for b in glance] == ["Files", "Dismiss"]


@pytest.mark.parametrize(("missing", "label"), [(True, "Remove"), (False, "Delete from disk")])
def test_the_delete_button_says_whether_files_will_go(missing, label):
    book = BookUnit.new(source_folder=Path("/x"))
    book.missing = missing
    client = Client(page("/x"))
    with client:
        action_button(FixAction.DELETE, SimpleNamespace(**dict.fromkeys(
            ("reprobe", "organize", "files", "matches", "delete", "fix_extension"))), book)
    assert [e.text for e in client.elements.values() if type(e).__name__ == "Button"] == [label]


async def test_the_bottom_bar_counts_follow_a_saved_title_and_its_undo(loop_registered, make_book):  # noqa: F811
    controller, make = make_book
    book = _cut_title(make)
    for phase in (Phase.SEARCH, Phase.CATEGORIZE, Phase.IDENTIFY):
        mark(book, phase, PhaseState.FRESH)
    controller.ctx.books.upsert(book)
    controller.recompute_all_identity(force=True)
    workspace = await _render(controller, open_book_id=book.id)

    def counts() -> list[str]:
        return [e.text for e in workspace._client.elements.values()
                if type(e).__name__ == "Badge" and e.text.startswith(("Unsure ", "Identified "))]

    assert counts() == ["Unsure 1"]
    [title] = [e for e in workspace._client.elements.values()
               if type(e).__name__ == "Input" and e.value == "Twenty Thousand Lea"]
    title.set_value("Twenty Thousand Leagues Under the Sea")
    workspace.click("Save")
    await workspace.settle()
    assert counts() == ["Identified 1"]

    workspace.click("Undo")
    await workspace.settle()
    assert controller.get_book(book.id).title == "Twenty Thousand Lea"
    assert counts() == ["Unsure 1"]


def test_a_title_that_only_loses_its_cut_end_is_not_called_the_folders(make_book):
    _, make = make_book
    book = make("Jasper Fforde.-.Song of the QuarkBeast", "The Song of the Quarkbeast (Un",
                ["Jasper Fforde"], artist="Jasper Fforde", prov={"title": "tag"})
    [finding] = book.findings
    [item] = attention_items(book, [finding])
    assert _fix_label(item, book) == 'Use title "The Song of the Quarkbeast"'
