"""Two entries with one title: copies of a book, or parts of one book that was split. The five real
pairs these came from held both kinds, and deleting a "duplicate" that is half a book loses it."""

from pathlib import Path

import pytest

from colophon.core.duplicates import find_repeats
from colophon.core.models import BookUnit, SourceFile

ROOT = Path("/lib")


def _book(title, folder, files, *, author="A. Writer", narrators=()) -> BookUnit:
    """`files` is [(stem, seconds, size)]."""
    b = BookUnit.new(source_folder=ROOT / folder)
    b.id = f"{folder}/{files[0][0] if files else ''}"
    b.title, b.authors, b.narrators = title, [author] if author else [], list(narrators)
    b.source_files = [SourceFile(path=ROOT / folder / f"{stem}.opus", size=size,
                                 duration_seconds=seconds, ext="opus") for stem, seconds, size in files]
    return b


def _run(pattern, numbers, seconds=1800.0, size=5_000_000):
    return [(pattern.format(n), seconds, size + n) for n in numbers]


def _one(*books):
    [r] = find_repeats(books)
    assert {b.id for b in r.books} == {b.id for b in books}
    return r


def test_files_that_continue_each_others_numbering_are_parts_of_one_book():
    cold = [_book("Cold Mountain", "Cold Mountain", _run("Cold Mountain {:02}", ns))
            for ns in (range(1, 16), range(16, 31))]
    assert _one(*cold).kind == "parts"
    clocks = [_book("Seventy-Seven Clocks", "77 Clocks", _run("B&M03 77 Clocks {:02}of14", ns))
              for ns in ((1, 2, 3, 4, 5, 6, 7, 10, 13, 14), (8, 9, 11, 12))]
    r = _one(*clocks)
    assert r.kind == "parts" and r.summary == "one book listed in 2 parts"


def test_disc_folders_are_parts_of_one_book():
    discs = [_book("Dune", f"Dune/Dune CD{n}", _run("{:02}", range(1, 9), size=n * 1_000_000))
             for n in (1, 2)]
    assert _one(*discs).kind == "parts"


def test_the_same_files_twice_are_identical_copies():
    files = _run("{:02} Devil May Care", range(1, 8))
    r = _one(_book("Devil May Care", "James Bond - Devil May Care", files),
             _book("Devil May Care", "James Bond series.-.Devil May Care", files))
    assert (r.kind, r.summary) == ("copies", "2 copies with identical files")


def test_one_recording_cut_into_different_files_is_a_copy_of_equal_length():
    r = _one(_book("Brotherhood of the Wolf", "a", _run("{:03} of 133", range(1, 134), 614.0)),
             _book("Brotherhood of the Wolf", "b", _run("{:02}-20", range(1, 21), 4085.0)))
    assert (r.kind, r.summary) == ("copies", "2 copies of the same length")


def test_copies_of_different_lengths_say_so():
    r = _one(_book("The Pillars of the Earth", "a", [("1", 149_400.0, 9)]),
             _book("The Pillars Of The Earth", "b", [("1", 120_720.0, 8)]))
    assert r.kind == "copies"
    assert r.summary == "2 copies, lengths differ (41h 30m and 33h 32m)"


def test_different_narrators_are_named_as_the_difference():
    r = _one(_book("Dune", "a", [("1", 1000.0, 9)], narrators=["Simon Vance"]),
             _book("Dune", "b", [("1", 1000.0, 8)], narrators=["Scott Brick"]))
    assert r.summary == "2 recordings by different narrators (Simon Vance; Scott Brick)"


def test_an_author_written_last_name_first_is_the_same_author():
    _one(_book("Dark Star", "a", [("1", 10.0, 9)], author="Furst, Alan"),
         _book("Dark Star", "b", [("1", 10.0, 8)], author="Alan Furst"))


def test_three_copies_are_one_set():
    assert len(_one(*(_book("Dune", f, [("1", 1000.0, 9)]) for f in "abc")).books) == 3


@pytest.mark.parametrize("a,b", [
    (("Dark Star", "Alan Furst"), ("Dark Slayer", "Christine Feehan")),
    (("Legion", "Brandon Sanderson"), ("Legion", "William Peter Blatty")),
    (("Mistborn Book 1", "X"), ("Mistborn Book 2", "X")),
    (("Dune", "X"), ("Dune", "")),               # an unknown author is not evidence of the same one
    (("Track 01", "X"), ("Track 01", "X")),      # a placeholder title names no book
])
def test_different_books_are_not_repeats(a, b):
    books = [_book(t, f, [("1", 10.0, 9)], author=w) for f, (t, w) in zip("ab", (a, b), strict=True)]
    assert find_repeats(books) == []


def test_a_missing_book_is_not_a_copy():
    a, b = (_book("Dune", f, [("1", 1000.0, 9)]) for f in "ab")
    b.missing = True
    assert find_repeats([a, b]) == []


def test_a_dismissed_set_stays_dismissed_until_another_copy_appears():
    a, b, c = (_book("Dune", f, [("1", 1000.0, 9)]) for f in "abc")
    key = _one(a, b).key
    for book in (a, b):
        book.acknowledged_findings = [key]
    assert find_repeats([a, b]) == []
    assert len(_one(a, b, c).books) == 3
