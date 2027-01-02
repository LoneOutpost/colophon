"""Names that are probably one person or series written two ways. Suggestions only: a person
confirms each, so the rules may reach, but must not offer names of different things."""

import pytest

from colophon.core.models import BookUnit, SeriesRef
from colophon.core.name_variants import suggest_merges


def _books(tmp_path, *specs):
    """specs: (author, series or None, number, title)."""
    out = []
    for n, (author, series, number, title) in enumerate(specs):
        b = BookUnit.new(source_folder=tmp_path / str(n))
        b.title, b.authors = title, [author]
        if series:
            b.series = [SeriesRef(name=series, sequence=number)]
        out.append(b)
    return out


def _authors(tmp_path, *names):
    return [(s.names, s.target) for s in suggest_merges(
        _books(tmp_path, *((n, None, None, f"T{i}") for i, n in enumerate(names))), "author")]


def test_last_name_first_merges_into_the_natural_order_even_when_rarer(tmp_path):
    assert _authors(tmp_path, "Furst, Alan", "Furst, Alan", "Alan Furst", "Ken Follett") == [
        (("Alan Furst", "Furst, Alan"), "Alan Furst")]


def test_the_more_used_of_two_natural_spellings_is_the_target(tmp_path):
    assert _authors(tmp_path, "JRR Tolkien", "J. R. R. Tolkien", "J. R. R. Tolkien") == [
        (("J. R. R. Tolkien", "JRR Tolkien"), "J. R. R. Tolkien")]


def test_people_who_share_a_surname_are_not_suggested(tmp_path):
    assert _authors(tmp_path, "Jasper Fforde", "Katie Fforde", "David Farland", "Robert Forward") == []


@pytest.mark.parametrize("a,b,target", [
    ("Mitch Rapp", "Rapp", "Mitch Rapp"),
    ("Alex Cooper Series", "Alexandra Cooper", "Alexandra Cooper"),
    ("Bryant and May", "Bryant and May Series", "Bryant and May"),
    ("The Runelords", "Runelords", "The Runelords"),
    ("James Bond (original)", "James Bond: The Collection", "James Bond (original)"),
])
def test_one_series_named_two_ways_by_one_author(tmp_path, a, b, target):
    # The target is used once more, except where the rule picks the cleaner or fuller name itself.
    [s] = suggest_merges(_books(tmp_path, ("X", a, 1.0, "One"), ("X", a, 2.0, "Two"),
                                ("X", b, 3.0, "Three")), "series")
    assert (set(s.names), s.target) == ({a, b}, target)


@pytest.mark.parametrize("a,b", [
    ("Dayworld", "Riverworld"), ("The Dark", "The Dark Tower"), ("Century Trilogy", "Kingsbridge"),
    ("Alex Cooper", "Alan Cooper"), ("Kit Fielding", "Sid Halley"),
])
def test_different_series_are_not_suggested(tmp_path, a, b):
    assert suggest_merges(_books(tmp_path, ("X", a, 1.0, "One"), ("X", b, 2.0, "Two")), "series") == []


def test_a_series_name_shared_by_two_authors_is_not_suggested(tmp_path):
    books = _books(tmp_path, ("X", "Renegade", 1.0, "One"), ("Y", "Renegade Series", 2.0, "Two"))
    assert suggest_merges(books, "series") == []


def test_an_author_written_two_ways_still_shares_their_series(tmp_path):
    books = _books(tmp_path, ("Alan Furst", "Night Soldiers", 1.0, "One"),
                   ("Furst, Alan", "Night Soldiers Series", 2.0, "Two"))
    assert len(suggest_merges(books, "series")) == 1


def test_series_that_number_different_books_alike_are_not_suggested(tmp_path):
    # Publication and chronological order: merging would give two books the same number.
    books = _books(tmp_path, ("X", "Hornblower: Publication Order", 1.0, "The Happy Return"),
                   ("X", "Hornblower: Chronological Order", 1.0, "Mr. Midshipman Hornblower"))
    assert suggest_merges(books, "series") == []


def test_two_copies_of_one_numbered_book_do_not_count_as_a_clash(tmp_path):
    books = _books(tmp_path, ("X", "Bryant and May", 3.0, "Seventy-Seven Clocks"),
                   ("X", "Bryant and May Series", 3.0, "Seventy-Seven Clocks"))
    assert len(suggest_merges(books, "series")) == 1


def test_a_pair_kept_separate_is_not_suggested_until_another_form_appears(tmp_path):
    books = _books(tmp_path, ("Alan Furst", None, None, "a"), ("Furst, Alan", None, None, "b"))
    [s] = suggest_merges(books, "author")
    assert suggest_merges(books, "author", dismissed={s.key}) == []
    more = [*books, *_books(tmp_path, ("ALAN FURST", None, None, "c"))]
    assert len(suggest_merges(more, "author", dismissed={s.key})) == 1


def test_other_kinds_have_no_suggestions(tmp_path):
    assert suggest_merges(_books(tmp_path, ("X", None, None, "a")), "genre") == []


def test_a_clash_between_two_spellings_is_offered_with_the_books_it_would_number_alike(tmp_path):
    # The folder and the source count this series differently, but it is one series.
    books = _books(tmp_path, ("Vince Flynn", "Mitch Rapp", 3.0, "Transfer of Power"),
                   ("Vince Flynn", "Mitch Rapp", 8.0, "Consent to Kill"),
                   ("Vince Flynn", "Rapp", 3.0, "The Third Option"))
    [s] = suggest_merges(books, "series")
    assert s.target == "Mitch Rapp"
    assert s.clashes == ("Book 3: The Third Option, Transfer of Power",)


def test_a_suggestion_without_a_clash_has_none(tmp_path):
    [s] = suggest_merges(_books(tmp_path, ("X", "Rapp", 1.0, "One"), ("X", "Mitch Rapp", 2.0, "Two")),
                         "series")
    assert s.clashes == ()
