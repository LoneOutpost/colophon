"""A source outage must not be recorded as "this book has no match"."""

from pathlib import Path

import pytest

from colophon.controller import AppController
from colophon.core.models import BookState, BookUnit, Phase, PhaseState
from colophon.core.phases import state_of
from colophon.core.quickmatch import QuickMatchProposal
from colophon.core.sources import SourceResult, SourceUnavailable
from colophon.ui.dialogs import miss_caption
from tests.test_controller import _ctx, _StubSource


class _Down:
    def __init__(self, name="audnexus"):
        self.name = name

    async def search(self, query):
        raise SourceUnavailable("HTTP 503")


def _add(ctx, tmp_path, title="Dune", **fields):
    book = BookUnit.new(source_folder=tmp_path / title)
    book.title, book.authors = title, ["Frank Herbert"]
    for name, value in fields.items():
        setattr(book, name, value)
    ctx.books.upsert(book)
    return book


async def test_outage_leaves_the_book_eligible_for_the_next_identify(tmp_path):
    ctx = _ctx(tmp_path, sources=[_Down()])
    book = _add(ctx, tmp_path)
    ctrl = AppController(ctx)
    plan = await ctrl.identify_preview()
    summary = ctrl.apply_identify(plan)

    assert (plan.to_apply, plan.to_review, plan.unchecked) == (0, 0, 1)
    assert (summary.auto_matched, summary.routed_to_review, summary.unchecked) == (0, 0, 1)
    assert [b.id for b in ctrl.identify_candidates()] == [book.id]
    ctx.close()


async def test_outage_does_not_lower_an_earlier_score(tmp_path):
    ctx = _ctx(tmp_path, sources=[_Down()])
    book = _add(ctx, tmp_path, confidence=88.0)
    ctrl = AppController(ctx)
    ctrl.apply_identify(await ctrl.identify_preview([book]))
    assert ctx.books.get(book.id).confidence == 88.0
    ctx.close()


async def test_weak_answer_during_an_outage_is_retried_not_settled(tmp_path):
    weak = _StubSource("openlibrary", [SourceResult(provider="openlibrary", title="Other", authors=["X"])])
    ctx = _ctx(tmp_path, sources=[_Down(), weak])
    book = _add(ctx, tmp_path)
    ctrl = AppController(ctx)
    plan = await ctrl.identify_preview()
    ctrl.apply_identify(plan)
    assert plan.unchecked == 1
    assert state_of(ctx.books.get(book.id), Phase.MATCH) is not PhaseState.FRESH
    ctx.close()


async def test_confident_answer_is_applied_despite_another_source_being_down(tmp_path):
    good = _StubSource("openlibrary", [SourceResult(
        provider="openlibrary", title="Dune", authors=["Frank Herbert"], isbn="9780441172719")])
    ctx = _ctx(tmp_path, sources=[_Down(), good])
    book = _add(ctx, tmp_path, isbn="9780441172719")
    ctrl = AppController(ctx)
    plan = await ctrl.identify_preview()
    ctrl.apply_identify(plan)
    assert (plan.to_apply, plan.unchecked) == (1, 0)
    assert ctx.books.get(book.id).state is BookState.READY
    assert state_of(ctx.books.get(book.id), Phase.MATCH) is PhaseState.FRESH
    ctx.close()


async def test_progress_distinguishes_an_outage_from_no_match(tmp_path):
    events = []
    ctx = _ctx(tmp_path, sources=[_Down()])
    book = _add(ctx, tmp_path)
    await AppController(ctx).identify_preview(progress=lambda i, kind: events.append((i, kind)))
    assert events == [(book.id, "unavailable")]
    ctx.close()


async def test_recheck_during_an_outage_keeps_the_book_eligible(tmp_path):
    ctx = _ctx(tmp_path, sources=[_Down()])
    book = _add(ctx, tmp_path)
    await AppController(ctx).recheck_confidence(book)
    assert state_of(ctx.books.get(book.id), Phase.MATCH) is not PhaseState.FRESH
    ctx.close()


async def test_single_source_search_reports_an_outage(tmp_path):
    ctx = _ctx(tmp_path, sources=[_Down()])
    book = _add(ctx, tmp_path)
    with pytest.raises(SourceUnavailable):
        await AppController(ctx).search_matches(
            book, title="Dune", author=None, series=None, asin=None, source_name="audnexus")
    ctx.close()


def test_miss_caption_names_the_sources_that_were_down():
    book = BookUnit.new(source_folder=Path("/x"))
    label = str.title
    assert miss_caption(QuickMatchProposal(book=book), label) == "no match"
    down = QuickMatchProposal(book=book, unavailable=["audnexus", "openlibrary"])
    assert miss_caption(down, label) == "not checked (Audnexus, Openlibrary unavailable)"


async def test_recheck_reports_the_sources_that_were_down(tmp_path):
    ctx = _ctx(tmp_path, sources=[_Down()])
    assert await AppController(ctx).recheck_confidence(_add(ctx, tmp_path)) == ["audnexus"]
    ctx.close()
