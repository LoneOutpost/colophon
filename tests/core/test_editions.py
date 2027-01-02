"""Books whose length disagrees with the edition their Audible ID names."""

import pytest

from colophon.core.editions import (
    ListedEdition,
    check_editions,
    edition_key,
    edition_note,
    ids_to_look_up,
    other_editions,
)
from colophon.core.models import BookUnit, Finding, FindingCode, FindingSeverity, SourceFile
from colophon.core.sources import SourceResult


def _book(tmp_path, title, minutes, asin="B1", files=1):
    b = BookUnit.new(source_folder=tmp_path / title)
    b.title, b.authors, b.asin = title, ["A"], asin
    b.source_files = [SourceFile(path=tmp_path / title / f"{n}.mp3", size=1, ext="mp3",
                                 duration_seconds=minutes * 60 / files) for n in range(files)]
    return b


def _listed(minutes, *narrators, asin="B1"):
    return {asin: ListedEdition(runtime_ms=None if minutes is None else minutes * 60_000,
                                narrators=list(narrators))}


@pytest.mark.parametrize("minutes,listed,expected", [
    (100, 100, False), (96, 100, False), (104, 100, False),
    (94, 100, True), (106, 100, True), (100, None, False),
])
def test_a_book_more_than_five_percent_off_is_listed(tmp_path, minutes, listed, expected):
    b = _book(tmp_path, "T", minutes)
    assert check_editions([b], _listed(listed)) == ([b] if expected else [])


def test_the_furthest_off_come_first(tmp_path):
    near, far = _book(tmp_path, "Near", 90), _book(tmp_path, "Far", 150)
    assert check_editions([near, far], _listed(100)) == [far, near]


def test_a_book_that_is_not_all_there_is_left_to_the_queue(tmp_path):
    gap = _book(tmp_path, "Gap", 80)
    gap.findings = [Finding(code=FindingCode.MISSING_TRACKS, severity=FindingSeverity.WARN, detail="3")]
    half = _book(tmp_path, "Half", 50)
    unreadable = _book(tmp_path, "Unreadable", 80, files=2)
    unreadable.source_files[1].duration_seconds = 0.0
    gone = _book(tmp_path, "Gone", 80)
    gone.missing = True
    assert check_editions([gap, half, unreadable, gone], _listed(100), partial={half.id}) == []


def test_keeping_an_edition_settles_it_until_the_id_changes(tmp_path):
    b = _book(tmp_path, "T", 80)
    b.acknowledged_findings = [edition_key(b)]
    assert check_editions([b], _listed(100)) == []
    b.asin = "B2"
    assert check_editions([b], _listed(100, asin="B2")) == [b]


def test_the_note_gives_both_lengths_and_the_listed_narrator(tmp_path):
    b = _book(tmp_path, "T", 434)
    assert edition_note(b, _listed(494, "Alex Kingston")["B1"]) == (
        "Files are 7h 14m, listed edition is 8h 14m, read by Alex Kingston")
    assert edition_note(b, _listed(494)["B1"]) == "Files are 7h 14m, listed edition is 8h 14m"


def test_only_ids_without_an_answer_are_looked_up(tmp_path):
    books = [_book(tmp_path, "A", 9, "B1"), _book(tmp_path, "B", 9, "B2"), _book(tmp_path, "C", 9, "B2"),
             _book(tmp_path, "D", 9, None)]
    assert ids_to_look_up(books, _listed(None, asin="B1")) == ["B2"]   # B1: asked, not found


def test_other_editions_are_the_same_book_under_another_id(tmp_path):
    b = _book(tmp_path, "Moonraker", 434)
    b.authors = ["Ian Fleming"]

    def found(title, author, asin):
        return SourceResult(provider="audnexus", title=title, authors=[author], asin=asin)

    results = [found("Warriors: The New Prophecy #2: Moonrise", "Erin Hunter", "W1"),
               found("Moonraker", "Ian Fleming", "B1"),                  # the edition in question
               found("The Original James Bond Collection, Vol 1", "Ian Fleming", "C1"),
               found("Ian Fleming", "Nicholas Shakespeare", "N1"),
               found("Moonraker", "Ian Fleming", "B2"),
               found("Moonraker (Unabridged)", "Fleming, Ian", "B3")]
    assert [r.asin for r in other_editions(b, results)] == ["B2", "B3"]
