import asyncio

from colophon.core.models import BookUnit, SeriesRef
from colophon.core.sources import SourceQuery, SourceResult, SourceUnavailable
from colophon.services.matching import SourceBreaker, gather_matches, query_for_book


class _OkSource:
    def __init__(self, name, results):
        self.name = name
        self._results = results

    async def search(self, query):
        return self._results


class _BoomSource:
    name = "boom"

    async def search(self, query):
        raise RuntimeError("source down")


def test_query_for_book_uses_first_author_and_series(tmp_path):
    b = BookUnit.new(source_folder=tmp_path / "x")
    b.title = "Dune"
    b.authors = ["Frank Herbert", "Someone Else"]
    b.series = [SeriesRef(name="Dune")]
    b.asin = "B002V1A0WE"
    b.isbn = "9780306406157"
    q = query_for_book(b)
    assert q.title == "Dune"
    assert q.author == "Frank Herbert"
    assert q.series == "Dune"
    assert q.asin == "B002V1A0WE"
    assert q.isbn == "9780306406157"


def test_query_for_book_none_when_fields_absent(tmp_path):
    b = BookUnit.new(source_folder=tmp_path / "x")
    q = query_for_book(b)
    assert q.title is None
    assert q.author is None
    assert q.series is None


def test_gather_matches_skips_failing_source():
    ok = _OkSource("ok", [SourceResult(provider="ok", title="Dune")])
    gathered = asyncio.run(gather_matches([_BoomSource(), ok], SourceQuery(title="Dune")))
    assert [r.provider for r in gathered.results] == ["ok"]
    assert gathered.unavailable == ["boom"]


def test_gather_matches_flattens_all_sources():
    a = _OkSource("a", [SourceResult(provider="a", title="A")])
    b = _OkSource("b", [SourceResult(provider="b", title="B1"), SourceResult(provider="b", title="B2")])
    results = asyncio.run(gather_matches([a, b], SourceQuery(title="x"))).results
    assert {r.provider for r in results} == {"a", "b"}
    assert len(results) == 3


def test_gather_matches_empty_when_no_sources():
    results = asyncio.run(gather_matches([], SourceQuery(title="x"))).results
    assert results == []


def test_query_for_book_filters_to_selected_fields(tmp_path):
    b = BookUnit.new(source_folder=tmp_path / "x")
    b.title = "Dune"
    b.authors = ["Frank Herbert"]
    b.series = [SeriesRef(name="Dune")]
    b.asin = "B002V1A0WE"
    q = query_for_book(b, {"title"})
    assert q.title == "Dune"
    assert q.author is None
    assert q.series is None
    assert q.asin is None
    assert q.isbn is None


def test_query_for_book_includes_isbn_when_selected(tmp_path):
    b = BookUnit.new(source_folder=tmp_path / "x")
    b.title = "Dune"
    b.authors = ["Frank Herbert"]
    b.series = [SeriesRef(name="Dune")]
    b.asin = "B002V1A0WE"
    b.isbn = "9780306406157"
    q = query_for_book(b, {"isbn"})
    assert q.isbn == "9780306406157"
    assert q.title is None
    assert q.author is None
    assert q.series is None
    assert q.asin is None


def test_query_for_book_empty_fields_yields_all_none(tmp_path):
    b = BookUnit.new(source_folder=tmp_path / "x")
    b.title = "Dune"
    b.authors = ["Frank Herbert"]
    q = query_for_book(b, set())
    assert q.title is None
    assert q.author is None
    assert q.series is None
    assert q.asin is None


def test_query_for_book_none_filter_keeps_all(tmp_path):
    b = BookUnit.new(source_folder=tmp_path / "x")
    b.title = "Dune"
    b.authors = ["Frank Herbert"]
    b.asin = "B002V1A0WE"
    q = query_for_book(b, None)
    assert q.title == "Dune"
    assert q.author == "Frank Herbert"
    assert q.asin == "B002V1A0WE"


def test_query_for_book_cleans_title(tmp_path):
    b = BookUnit.new(source_folder=tmp_path / "x")
    b.title = "1982 - The Gunslinger (DT1 - original edition)"
    b.authors = ["Stephen King"]
    q = query_for_book(b)
    assert q.title == "The Gunslinger"


class _DownSource:
    def __init__(self, name="down"):
        self.name = name
        self.calls = 0
        self.down = True

    async def search(self, query):
        self.calls += 1
        if self.down:
            raise SourceUnavailable("HTTP 503")
        return []


async def _ask(source, breaker, times):
    return [await gather_matches([source], SourceQuery(title="x"), breaker=breaker) for _ in range(times)]


async def test_breaker_stops_asking_a_source_after_three_outages_in_a_row():
    src, breaker = _DownSource(), SourceBreaker()
    answers = await _ask(src, breaker, 5)
    assert src.calls == 3
    assert all(a.unavailable == ["down"] for a in answers)   # a skipped source is still reported


async def test_breaker_resets_when_the_source_answers():
    src, breaker = _DownSource(), SourceBreaker()
    await _ask(src, breaker, 2)
    src.down = False
    await _ask(src, breaker, 1)
    src.down = True
    await _ask(src, breaker, 2)
    assert src.calls == 5


async def test_breaker_leaves_other_sources_alone():
    down, ok, breaker = _DownSource(), _OkSource("ok", [SourceResult(provider="ok")]), SourceBreaker()
    for _ in range(5):
        gathered = await gather_matches([down, ok], SourceQuery(title="x"), breaker=breaker)
    assert len(gathered.results) == 1
