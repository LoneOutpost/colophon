import pytest

from colophon.controller import AppController
from colophon.core.guidance import album_conflict
from colophon.core.identity_doubts import refresh_identity_doubts
from colophon.core.models import (
    BookState,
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

# Reuse the existing test context helper pattern from tests/test_controller.py.
from tests.test_controller import _ctx


def test_acknowledge_finding_persists(tmp_path):
    ctx = _ctx(tmp_path)
    d = tmp_path / "ingest" / "Legion"
    d.mkdir(parents=True)
    (d / "Legion.mp3").write_bytes(b"")
    ctrl = AppController(ctx)
    ctrl.scan([d])
    book = ctx.books.get(BookUnit.id_for(d))
    ctrl.acknowledge_finding(book, FindingCode.DUP_FORMAT)
    reloaded = ctx.books.get(BookUnit.id_for(d))
    assert FindingCode.DUP_FORMAT in reloaded.acknowledged_findings


def test_delete_corrupt_files_removes_bad_file_keeps_book(tmp_path):
    ctx = _ctx(tmp_path)
    ctrl = AppController(ctx)

    folder = tmp_path / "Author" / "Book"
    folder.mkdir(parents=True)
    good = folder / "01.mp3"
    good.write_bytes(b"g")
    bad = folder / "02.mp3"
    bad.write_bytes(b"b")

    book = BookUnit.new(source_folder=folder)
    book.source_files = [
        SourceFile(path=good, size=5_000_000, duration_seconds=1200.0, ext="mp3"),
        SourceFile(path=bad, size=5_000_000, duration_seconds=0.0, ext="mp3"),
    ]
    book.findings = [Finding(code=FindingCode.EMPTY_AUDIO, severity=FindingSeverity.ERROR, detail="corrupt")]
    ctx.books.upsert(book)

    result = ctrl.delete_corrupt_files(book)

    assert result.files_deleted == 1 and result.book_removed is False
    assert not bad.exists() and good.exists()
    reloaded = ctx.books.get(book.id)
    assert [sf.path for sf in reloaded.source_files] == [good]
    assert all(f.code is not FindingCode.EMPTY_AUDIO for f in reloaded.findings)


def test_delete_corrupt_files_keeps_file_and_reports_when_unlink_fails(tmp_path, monkeypatch):
    ctx = _ctx(tmp_path)
    ctrl = AppController(ctx)
    import colophon.services.files as files_mod
    from colophon.core.models import FindingCode

    folder = tmp_path / "Author" / "Book"
    folder.mkdir(parents=True)
    bad = folder / "01.mp3"
    bad.write_bytes(b"b")

    book = BookUnit.new(source_folder=folder)
    book.source_files = [SourceFile(path=bad, size=5_000_000, duration_seconds=0.0, ext="mp3")]
    book.findings = [Finding(code=FindingCode.EMPTY_AUDIO, severity=FindingSeverity.ERROR, detail="corrupt")]
    ctx.books.upsert(book)

    monkeypatch.setattr(files_mod, "delete_files_from_disk", lambda paths: [])  # simulate unlink failure

    result = ctrl.delete_corrupt_files(book)

    assert result.files_deleted == 0
    assert result.book_removed is False
    assert result.errors  # a failure was reported
    reloaded = ctx.books.get(book.id)
    assert [sf.path for sf in reloaded.source_files] == [bad]  # file kept
    assert any(f.code is FindingCode.EMPTY_AUDIO for f in reloaded.findings)  # finding retained


def test_delete_corrupt_files_removes_book_when_all_bad(tmp_path):
    ctx = _ctx(tmp_path)
    ctrl = AppController(ctx)

    folder = tmp_path / "Author" / "Book"
    folder.mkdir(parents=True)
    bad = folder / "01.mp3"
    bad.write_bytes(b"b")

    book = BookUnit.new(source_folder=folder)
    book.source_files = [SourceFile(path=bad, size=5_000_000, duration_seconds=0.0, ext="mp3")]
    book.findings = [Finding(code=FindingCode.EMPTY_AUDIO, severity=FindingSeverity.ERROR, detail="corrupt")]
    ctx.books.upsert(book)

    result = ctrl.delete_corrupt_files(book)

    assert result.book_removed is True and not bad.exists()
    assert ctx.books.get(book.id) is None


def _conflicted(ctx, tmp_path, *, field="title", current="Ph1", suggested="Porterhouse Blue",
                source="album tag", detail='folder "Porterhouse Blue" vs title "Ph1" (from the album tag)'):
    from colophon.core.models import Provenance

    book = BookUnit.new(source_folder=tmp_path / "Tom Sharpe" / "Porterhouse Blue")
    book.title = "Ph1"
    book.authors = ["Some Narrator"]
    book.provenance["title"] = Provenance.TAG.value
    book.provenance["authors"] = Provenance.TAG.value
    book.findings = [Finding(code=FindingCode.METADATA_CONFLICT, severity=FindingSeverity.WARN,
                             detail=detail, field=field, current=current, suggested=suggested,
                             source=source)]
    ctx.books.upsert(book)
    return book


def _queued_for_conflict(ctrl, book) -> bool:
    return any(book.id in {b.id for b in g.books} and "disagree" in g.phrase
               for g in ctrl.review_queue().groups)


def test_apply_finding_suggestion_writes_the_folders_title_as_a_manual_edit(tmp_path):
    from colophon.core.models import Provenance

    ctx = _ctx(tmp_path)
    ctrl = AppController(ctx)
    book = _conflicted(ctx, tmp_path)
    assert _queued_for_conflict(ctrl, book)

    updated = ctrl.apply_finding_suggestion(book, book.findings[0].key)

    stored = ctx.books.get(updated.id)
    assert stored.title == "Porterhouse Blue"
    assert stored.provenance["title"] == Provenance.MANUAL.value
    # The album check compares the file's raw tag, which a book edit does not change, so the
    # finding is settled by acknowledging it rather than left standing until Write tags.
    assert ctrl._active_findings(stored) == []
    assert not _queued_for_conflict(ctrl, stored)
    ctx.close()


def test_apply_finding_suggestion_is_undoable(tmp_path):
    ctx = _ctx(tmp_path)
    ctrl = AppController(ctx)
    book = _conflicted(ctx, tmp_path)
    ctrl.apply_finding_suggestion(book, book.findings[0].key)
    assert ctrl.undo_last() is True
    assert ctx.books.get(book.id).title == "Ph1"
    ctx.close()


def test_apply_finding_suggestion_writes_authors(tmp_path):
    from colophon.core.models import Provenance

    ctx = _ctx(tmp_path)
    ctrl = AppController(ctx)
    book = _conflicted(ctx, tmp_path, field="authors", current="Some Narrator",
                       suggested="Tom Sharpe", source="tag",
                       detail="author: tag 'Some Narrator' vs folder 'Tom Sharpe'")
    updated = ctrl.apply_finding_suggestion(book, book.findings[0].key)
    stored = ctx.books.get(updated.id)
    assert stored.authors == ["Tom Sharpe"]
    assert stored.provenance["authors"] == Provenance.MANUAL.value
    # The applied author conflict is settled. The fixture's title ('Ph1' in a 'Porterhouse Blue'
    # folder) is a separate, real conflict that the re-derive now carries onto the stored book.
    remaining = ctrl._active_findings(stored)
    assert not any(f.field == "authors" for f in remaining)
    assert [f.field for f in remaining] == ["title"]
    ctx.close()


@pytest.mark.parametrize("folder", ["Arthur Clarke & Stephen Baxter", "By Bernard Cornwell"])
def test_an_applied_author_settles_however_the_folder_spells_it(tmp_path, folder):
    ctx = _ctx(tmp_path)
    ctrl = AppController(ctx)
    book = _conflicted(ctx, tmp_path, field="authors", current="Zed Quill", suggested=folder,
                       source="tag", detail=f"author: tag 'Zed Quill' vs folder '{folder}'")
    updated = ctrl.apply_finding_suggestion(book, book.findings[0].key)
    assert not any(f.field == "authors" for f in ctrl._active_findings(ctx.books.get(updated.id)))
    ctx.close()


@pytest.mark.parametrize(("folder", "authors"), [
    ("Arthur Clarke & Stephen Baxter", ["Arthur Clarke", "Stephen Baxter"]),
    ("By Bernard Cornwell", ["Bernard Cornwell"]),
    ("Le Guin, Ursula K.", ["Le Guin, Ursula K."]),
])
def test_a_folder_author_is_saved_as_separate_clean_names(tmp_path, folder, authors):
    """From a warning stored with the folder's own wording, as an existing library has it."""
    ctx = _ctx(tmp_path)
    ctrl = AppController(ctx)
    book = _conflicted(ctx, tmp_path, field="authors", current="Zed Quill", suggested=folder,
                       source="tag", detail=f"author: tag 'Zed Quill' vs folder '{folder}'")
    key = book.findings[0].key
    ctrl.upgrade_legacy_findings()
    book = ctx.books.get(book.id)
    assert book.findings[0].key == key      # a dismissal of it still applies
    updated = ctrl.apply_finding_suggestion(book, key)
    stored = ctx.books.get(updated.id)
    assert stored.authors == authors
    assert not any(f.field == "authors" for f in ctrl._active_findings(stored))
    ctx.close()


def test_apply_finding_suggestion_refuses_a_finding_without_a_value(tmp_path):
    import pytest

    ctx = _ctx(tmp_path)
    ctrl = AppController(ctx)
    book = _conflicted(ctx, tmp_path, field=None, current=None, suggested=None, source=None,
                       detail='folder "Porterhouse Blue" vs tag "Ph1"')
    with pytest.raises(ValueError):
        ctrl.apply_finding_suggestion(book, book.findings[0].key)
    with pytest.raises(ValueError):
        ctrl.apply_finding_suggestion(book, "metadata_conflict:no such finding")
    assert ctx.books.get(book.id).title == "Ph1"
    ctx.close()


def test_upgrading_legacy_findings_structures_them_and_carries_the_dismissal(tmp_path):
    ctx = _ctx(tmp_path)
    ctrl = AppController(ctx)
    old_album = Finding(code=FindingCode.METADATA_CONFLICT, severity=FindingSeverity.WARN,
                        detail='folder "Porterhouse Blue" vs tag "Ph1"')
    retired = Finding(code=FindingCode.METADATA_CONFLICT, severity=FindingSeverity.WARN,
                      detail='author "Tom Sharpe" not in the folder path')
    book = BookUnit.new(source_folder=tmp_path / "Tom Sharpe.-.Porterhouse Blue")
    book.title = "Ph1"
    book.findings = [old_album, retired]
    book.acknowledged_findings = [old_album.key, retired.key]
    ctx.books.upsert(book)

    assert ctrl.upgrade_legacy_findings() == 1
    stored = ctx.books.get(book.id)
    [album] = stored.findings                       # the retired-check finding is gone
    assert album.detail == 'folder "Porterhouse Blue" vs title "Ph1" (from the album tag)'
    assert album.suggested == "Porterhouse Blue"
    assert stored.acknowledged_findings == [album.key]   # the dismissal followed the new wording
    assert ctrl.upgrade_legacy_findings() == 0           # idempotent


def _suspect_and_conflicted(ctx, tmp_path):
    """Dark Curse as the real library held it: one wrong title, questioned by two checks."""
    from colophon.core.models import Provenance

    folder = tmp_path / "ingest" / "Christine Feehan.-.Dark Curse"
    folder.mkdir(parents=True)
    (folder / "01.mp3").write_bytes(b"")
    book = BookUnit.new(source_folder=folder)
    book.source_files = [SourceFile(path=folder / "01.mp3", size=1, duration_seconds=1.0, ext="mp3",
                                    tags=EmbeddedTags(album="Carpathian Series Book 19", artist="Christine Feehan"))]
    book.title = "Carpathian Series Book 19"
    book.authors = ["Christine Feehan"]
    book.provenance = {"title": Provenance.TAG.value, "authors": Provenance.TAG.value}
    refresh_identity_doubts(book)
    for phase in (Phase.SEARCH, Phase.CATEGORIZE, Phase.IDENTIFY):
        mark(book, phase, PhaseState.FRESH)
    book.findings.append(album_conflict("Dark Curse", "Carpathian Series Book 19"))
    ctx.books.upsert(book)
    return book


def _typed(ctrl, book):
    ctrl.save_fields(book, {"title": "Dark Curse"})


def _by_button(ctrl, book):
    [doubt] = [f for f in book.findings if f.code is FindingCode.SUSPECT_TITLE]
    ctrl.apply_finding_suggestion(book, doubt.key)


@pytest.mark.parametrize("fix", [_typed, _by_button])
def test_fixing_the_title_settles_every_warning_that_asked_for_it(tmp_path, fix):
    ctx = _ctx(tmp_path)
    ctrl = AppController(ctx)
    book = _suspect_and_conflicted(ctx, tmp_path)
    before = {f.key for f in ctrl._active_findings(book)}
    assert {k.split(":")[0] for k in before} == {"suspect_title", "metadata_conflict"}

    fix(ctrl, book)
    assert ctrl._active_findings(ctx.books.get(book.id)) == []

    # Undo puts the wrong title back, so its warnings have to come back too.
    assert ctrl.undo_last() is True
    restored = ctx.books.get(book.id)
    assert restored.title == "Carpathian Series Book 19"
    assert restored.provenance["title"] == "tag"
    assert before <= {f.key for f in ctrl._active_findings(restored)}
    assert restored.state is BookState.NEEDS_REVIEW
    ctx.close()


def test_typing_some_other_title_leaves_the_conflict_open(tmp_path):
    ctx = _ctx(tmp_path)
    ctrl = AppController(ctx)
    book = _suspect_and_conflicted(ctx, tmp_path)
    ctrl.save_fields(book, {"title": "Something Else"})
    assert any(f.source == "album tag" for f in ctrl._active_findings(ctx.books.get(book.id)))
    ctx.close()


def test_a_stored_author_conflict_that_was_only_a_narrator_credit_is_dropped(tmp_path):
    ctx = _ctx(tmp_path)
    ctrl = AppController(ctx)
    false_alarm = Finding(
        code=FindingCode.METADATA_CONFLICT, severity=FindingSeverity.WARN, field="authors",
        detail="author: tag 'Linda Fairstein--Narr: Allison Janney' vs folder 'Linda Fairstein'",
        current="Linda Fairstein--Narr: Allison Janney", suggested="Linda Fairstein", source="tag")
    real = Finding(
        code=FindingCode.METADATA_CONFLICT, severity=FindingSeverity.WARN, field="authors",
        detail="author: tag 'Some Narrator' vs folder 'Isaac Asimov'",
        current="Some Narrator", suggested="Isaac Asimov", source="tag")
    book = BookUnit.new(source_folder=tmp_path / "Linda Fairstein" / "Cold Hit")
    book.findings = [false_alarm, real]
    ctx.books.upsert(book)
    assert ctrl.upgrade_legacy_findings() == 1
    assert ctx.books.get(book.id).findings == [real]
    ctx.close()


def test_combining_the_parts_of_a_split_book_leaves_one_whole_book(tmp_path):
    """Cold Mountain as the real library held it: files 01-15 and 16-30 in one folder, two books."""
    ctx = _ctx(tmp_path)
    ctrl = AppController(ctx)
    folder = tmp_path / "ingest" / "Charles Frazier" / "Cold Mountain"
    folder.mkdir(parents=True)
    for part, numbers in enumerate((range(1, 16), range(16, 31)), 1):
        book = BookUnit.new(source_folder=folder)
        book.id = f"part-{part}"
        book.title, book.authors = "Cold Mountain", ["Charles Frazier"]
        book.source_files = []
        for n in numbers:
            path = folder / f"Cold Mountain {n:02}.mp3"
            path.write_bytes(b"")
            book.source_files.append(
                SourceFile(path=path, size=n, duration_seconds=1800.0, ext="mp3"))
        ctx.books.upsert(book)
    [group] = [g for g in ctrl.review_queue().groups if g.kind == "parts"]
    assert ctrl.can_combine(group.books)

    ctrl.combine_folder(group.cause.path)

    [whole] = ctrl.folder_books(folder)
    assert whole.title == "Cold Mountain"
    assert [sf.path.stem[-2:] for sf in whole.source_files] == [f"{n:02}" for n in range(1, 31)]
    assert not any(g.kind in ("parts", "copies") for g in ctrl.review_queue().groups)
    ctx.close()
