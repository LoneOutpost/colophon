"""Looking up listed editions through the controller."""

from colophon.controller import AppController
from colophon.core.models import BookUnit, SourceFile
from colophon.core.sources import SourceResult, SourceUnavailable
from tests.test_controller import _ctx


class _Audible:
    name = "audnexus"

    def __init__(self, lengths, down=()):
        self.lengths, self.down, self.asked = lengths, set(down), []

    async def search(self, query):
        assert query.title is None      # the ID alone: nothing else about the library is sent
        self.asked.append(query.asin)
        if query.asin in self.down:
            raise SourceUnavailable("down")
        if query.asin not in self.lengths:
            return []
        return [SourceResult(provider=self.name, asin=query.asin, narrators=["Nora"],
                             runtime_ms=self.lengths[query.asin] * 60_000)]


def _library(tmp_path, source, *specs):
    ctx = _ctx(tmp_path)
    ctx.sources = [source]
    for title, asin, minutes in specs:
        b = BookUnit.new(source_folder=tmp_path / "ingest" / title)
        b.title, b.authors, b.asin = title, ["A"], asin
        b.source_files = [SourceFile(path=tmp_path / f"{title}.mp3", size=1, ext="mp3",
                                     duration_seconds=minutes * 60)]
        ctx.books.upsert(b)
    return ctx, AppController(ctx)


def _titles(books):
    return [b.title for b in books]


async def test_each_id_is_looked_up_once_and_remembered(tmp_path):
    source = _Audible({"B1": 100, "B2": 100})
    ctx, ctrl = _library(tmp_path, source, ("Short", "B1", 80), ("Right", "B2", 100), ("Unknown", "B3", 50))
    assert ctrl.books_to_check_edition() == []
    progress = []
    result = await ctrl.look_up_editions(progress=lambda done, total: progress.append((done, total)))
    assert (result.looked_up, result.unavailable) == (3, 0)
    assert progress[-1] == (3, 3)
    assert _titles(ctrl.books_to_check_edition()) == ["Short"]      # the memo noticed the lookup
    assert ctrl.editions_to_look_up() == []                         # an unknown ID is not asked again
    again = AppController(ctx)
    await again.look_up_editions()
    assert sorted(source.asked) == ["B1", "B2", "B3"]
    assert _titles(again.books_to_check_edition()) == ["Short"]     # kept in the database
    ctx.close()


async def test_an_id_that_could_not_be_asked_is_tried_again(tmp_path):
    source = _Audible({"B1": 100}, down={"B1"})
    ctx, ctrl = _library(tmp_path, source, ("Short", "B1", 80))
    result = await ctrl.look_up_editions()
    assert (result.looked_up, result.unavailable) == (0, 1)
    assert ctrl.editions_to_look_up() == ["B1"]
    source.down.clear()
    await ctrl.look_up_editions()
    assert _titles(ctrl.books_to_check_edition()) == ["Short"]
    ctx.close()


async def test_keeping_the_edition_settles_the_book_without_changing_it(tmp_path):
    ctx, ctrl = _library(tmp_path, _Audible({"B1": 100}), ("Short", "B1", 80))
    await ctrl.look_up_editions()
    [book] = ctrl.books_to_check_edition()
    before = (book.asin, book.state, book.identity_confidence)
    ctrl.keep_edition(book)
    assert ctrl.books_to_check_edition() == []
    stored = ctx.books.get(book.id)
    assert (stored.asin, stored.state, stored.identity_confidence) == before
    ctx.close()


async def test_choosing_an_edition_of_the_right_length_settles_the_book(tmp_path):
    source = _Audible({"B1": 100})
    ctx, ctrl = _library(tmp_path, source, ("Short", "B1", 80))
    await ctrl.look_up_editions()
    [book] = ctrl.books_to_check_edition()
    ctrl.apply_match(book, SourceResult(provider="audnexus", title="Short", authors=["A"], asin="B9",
                                        runtime_ms=80 * 60_000, narrators=["Ned"]))
    assert ctrl.books_to_check_edition() == []
    assert ctrl.editions_to_look_up() == []      # the match already gave its length
    ctx.close()


async def test_with_audible_turned_off_nothing_is_offered(tmp_path):
    ctx, ctrl = _library(tmp_path, _Audible({}), ("Short", "B1", 80))
    ctx.sources = []
    assert ctrl.editions_to_look_up() == []
    assert (await ctrl.look_up_editions()).looked_up == 0
    ctx.close()
