"""Merge suggestions through the controller: confirming one, keeping names separate, and a merge
surviving the next scan."""

from colophon.controller import AppController
from colophon.core.models import BookUnit
from tests.test_controller import _ctx


def _library(tmp_path):
    ctx = _ctx(tmp_path)
    for n, author in enumerate(("Alan Furst", "Furst, Alan", "Furst, Alan")):
        b = BookUnit.new(source_folder=tmp_path / "ingest" / str(n))
        b.title, b.authors, b.provenance = f"T{n}", [author], {"authors": "tag"}
        ctx.books.upsert(b)
    return ctx, AppController(ctx)


def test_merging_a_suggestion_settles_it_and_can_be_undone(tmp_path):
    ctx, ctrl = _library(tmp_path)
    [s] = ctrl.merge_suggestions("author")
    assert (s.target, s.names, s.counts) == ("Alan Furst", ("Alan Furst", "Furst, Alan"), (1, 2))
    result = ctrl.merge_catalog_entries("author", list(s.names), s.target)
    assert result.affected_count == 2
    assert {a for b in ctx.books.list_all() for a in b.authors} == {"Alan Furst"}
    assert ctrl.merge_suggestions("author") == []
    ctrl.undo(result.batch_id)
    assert ctrl.merge_suggestions("author") == [s]
    ctx.close()


def test_keeping_names_separate_is_remembered(tmp_path):
    ctx, ctrl = _library(tmp_path)
    [s] = ctrl.merge_suggestions("author")
    ctrl.dismiss_merge_suggestion(s.key)
    assert ctrl.merge_suggestions("author") == []
    assert AppController(ctx).merge_suggestions("author") == []      # kept in the database
    ctx.close()


def test_a_merged_series_name_survives_a_rescan(tmp_path):
    """The folder still says "Rapp", and a scan refreshes values that came from folders."""
    ctx = _ctx(tmp_path)
    ingest = tmp_path / "ingest"
    for folder in ("Vince Flynn.-.Rapp Bk03.-.The Third Option",
                   "Vince Flynn.-.Mitch Rapp Bk08.-.Consent to Kill"):
        d = ingest / "Vince Flynn" / folder
        d.mkdir(parents=True)
        (d / "01.mp3").write_bytes(b"")
    ctrl = AppController(ctx)
    ctrl.scan([ingest])
    names = {s.name for b in ctx.books.list_all() for s in b.series}
    assert names == {"Rapp", "Mitch Rapp"}
    ctrl.merge_catalog_entries("series", sorted(names), "Mitch Rapp")
    ctrl.scan([ingest])
    ctrl.recompute_all_identity()
    assert {(s.name, s.sequence) for b in ctx.books.list_all() for s in b.series} == {
        ("Mitch Rapp", 3.0), ("Mitch Rapp", 8.0)}
    ctx.close()
