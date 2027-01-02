"""A book whose title or author looks wrong is held for review by every path that settles its state,
and released when the value is fixed or the finding is dismissed."""

import pytest

from colophon.controller import AppController
from colophon.core.models import (
    BookState,
    BookUnit,
    EmbeddedTags,
    FindingCode,
    Phase,
    PhaseState,
    SourceFile,
)
from colophon.core.phases import mark
from colophon.core.sources import SourceResult
from tests.test_controller import _ctx


@pytest.fixture
def dayworld(tmp_path):
    """Dayworld as the real library held it: Ready from a Hardcover match that added an author."""
    ctx = _ctx(tmp_path)
    src = tmp_path / "ingest" / "Philip Jose Farmer" / "Dayworld"
    src.mkdir(parents=True)
    f = src / "Dayworld.mp3"
    f.write_bytes(b"")
    book = BookUnit.new(source_folder=src)
    book.title, book.authors = "Dayworld", ["Philip José Farmer", "Don Punchatz"]
    book.provenance = {"title": "hardcover", "authors": "hardcover"}
    book.source_files = [SourceFile(path=f, size=1, duration_seconds=1.0, ext="mp3",
                                    tags=EmbeddedTags(artist="Philip Jose Farmer", album="Dayworld"))]
    book.confidence = 95.0
    for phase in (Phase.SEARCH, Phase.CATEGORIZE, Phase.IDENTIFY, Phase.MATCH):
        mark(book, phase, PhaseState.FRESH)
    book.state = BookState.READY
    ctx.books.upsert(book)
    ctrl = AppController(ctx)
    yield ctrl, book.id
    ctx.close()


def _doubt(book):
    [f] = [f for f in book.findings if f.code is FindingCode.UNBACKED_AUTHOR]
    return f


def test_an_existing_library_is_checked_on_startup(dayworld):
    ctrl, book_id = dayworld
    ctrl.recompute_all_identity()
    book = ctrl.get_book(book_id)
    assert _doubt(book).suggested == "Philip José Farmer"
    assert book.state is BookState.NEEDS_REVIEW


def test_an_upgrade_rebuilds_a_suggestion_stored_by_older_rules(dayworld, monkeypatch):
    # An older version joined the kept authors with a comma, which saves them as one person. The
    # catalog has not changed since, so only the new rules version makes startup look again.
    ctrl, book_id = dayworld
    book = ctrl.get_book(book_id)
    book.authors = ["Philip José Farmer", "Piers Anthony", "Don Punchatz"]
    book.source_files[0].tags.artist = "Philip Jose Farmer & Piers Anthony"
    ctrl.ctx.books.upsert(book)
    with monkeypatch.context() as older:
        older.setattr(AppController, "_IDENTITY_RULES", 1)
        ctrl.recompute_all_identity()
        book = ctrl.get_book(book_id)
        _doubt(book).suggested = "Philip José Farmer, Piers Anthony"
        ctrl.ctx.books.upsert(book)
        ctrl.ctx.state.set(ctrl._IDENTITY_MARKER, ctrl._catalog_fingerprint())
        assert ctrl.recompute_all_identity() == 0
    assert ctrl.recompute_all_identity() == 1
    book = ctrl.get_book(book_id)
    fixed = ctrl.apply_finding_suggestion(book, _doubt(book).key)
    assert fixed.authors == ["Philip José Farmer", "Piers Anthony"]
    assert ctrl.recompute_all_identity(force=True) == 0


def test_dismissing_the_doubt_makes_the_book_ready_again(dayworld):
    ctrl, book_id = dayworld
    ctrl.recompute_all_identity()
    book = ctrl.get_book(book_id)
    ctrl.acknowledge_finding(book, _doubt(book).key)
    assert ctrl.get_book(book_id).state is BookState.READY
    ctrl.recompute_all_identity()
    assert ctrl.get_book(book_id).state is BookState.READY


def test_using_the_backed_authors_removes_the_extra_one_and_keeps_the_score(dayworld):
    ctrl, book_id = dayworld
    ctrl.recompute_all_identity()
    book = ctrl.get_book(book_id)
    before = book.identity_confidence
    fixed = ctrl.apply_finding_suggestion(book, _doubt(book).key)
    assert fixed.authors == ["Philip José Farmer"]
    stored = ctrl.get_book(book_id)
    assert stored.state is BookState.READY
    assert stored.identity_confidence >= before
    assert not any(f.code is FindingCode.UNBACKED_AUTHOR for f in stored.findings)


def test_applying_a_match_that_adds_an_author_does_not_make_the_book_ready(dayworld):
    ctrl, book_id = dayworld
    book = ctrl.get_book(book_id)
    book.authors, book.provenance["authors"] = ["Philip José Farmer"], "tag"
    result = SourceResult(provider="hardcover", title="Dayworld",
                          authors=["Philip José Farmer", "Don Punchatz"])
    ctrl.apply_match_fields(book, result, {"author"})
    stored = ctrl.get_book(book_id)
    assert stored.authors == ["Philip José Farmer", "Don Punchatz"]
    assert stored.state is BookState.NEEDS_REVIEW


def test_rescoring_after_a_match_reports_a_doubted_book_as_not_ready(dayworld):
    ctrl, book_id = dayworld
    ctrl.ctx.config.review_threshold = 40.0
    book = ctrl.get_book(book_id)
    result = SourceResult(provider="hardcover", title="Dayworld", authors=list(book.authors))
    assert ctrl._rescore_after_match(book, [result]) is False
    assert book.confidence >= 40 and book.state is BookState.NEEDS_REVIEW
