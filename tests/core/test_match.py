import pytest

from colophon.core.match import clean_match_title, ratio, title_author_score, title_similarity


def test_ratio_is_case_and_space_insensitive():
    assert ratio("The Way of Kings", "the way of kings") == 1.0
    assert ratio("Dune", "Dune ") == 1.0


def test_ratio_partial():
    assert 0.0 < ratio("Dune", "Dune Messiah") < 1.0


def test_ratio_empty_inputs_are_zero():
    assert ratio("", "x") == 0.0
    assert ratio(None, "x") == 0.0


def test_title_author_score_combines_both():
    perfect = title_author_score("Dune", ["Frank Herbert"], "Dune", ["Frank Herbert"])
    assert perfect == 1.0
    title_only = title_author_score("Dune", ["Frank Herbert"], "Dune", ["Someone Else"])
    assert 0.0 < title_only < 1.0


def test_ratio_token_aware_handles_word_reordering():
    # char-sequence ratio is low for reordered words; token overlap rescues it
    assert ratio("Sanderson Brandon", "Brandon Sanderson") >= 0.9


def test_clean_match_title_strips_year_prefix_and_edition_paren():
    assert clean_match_title("1982 - The Gunslinger (DT1 - original edition)") == "The Gunslinger"


def test_clean_match_title_keeps_numeric_title_before_colon():
    # A leading number before a colon is subtitle punctuation, not a year prefix, so it stays.
    assert clean_match_title("2001: A Space Odyssey") == "2001: A Space Odyssey"


def test_clean_match_title_strip_year_false_keeps_year_prefix():
    # The stored-title path (strip_year=False) keeps a leading year but still cleans format cruft.
    assert clean_match_title("1982 - The Gunslinger (Unabridged)", strip_year=False) == "1982 - The Gunslinger"


def test_clean_match_title_keeps_series_paren():
    assert clean_match_title("The Gunslinger (The Dark Tower #1)") == "The Gunslinger (The Dark Tower #1)"


def test_clean_match_title_leaves_clean_title_untouched():
    assert clean_match_title("Elantris") == "Elantris"


def test_clean_match_title_strips_genre_qualifier_paren():
    # A genre qualifier left in the title (e.g. from a "(Nonfiction - read by X)" folder name after
    # the narrator is extracted) is folder noise, not part of the title.
    assert clean_match_title("Danse Macabre (Nonfiction)") == "Danse Macabre"
    assert clean_match_title("Danse Macabre (Non-Fiction)") == "Danse Macabre"
    assert clean_match_title("Foundation (Science Fiction)") == "Foundation"


def test_clean_match_title_keeps_inline_genre_word():
    # Only a parenthetical/bracket qualifier is stripped; a real title word is kept.
    assert clean_match_title("The History of Fiction") == "The History of Fiction"


def test_clean_match_title_strips_unabridged_paren():
    assert clean_match_title("Mistborn (Unabridged)") == "Mistborn"


def test_clean_match_title_strips_trailing_format_word():
    assert clean_match_title("The Way of Kings - Unabridged") == "The Way of Kings"


def test_clean_match_title_none_is_empty():
    assert clean_match_title(None) == ""


def test_clean_match_title_falls_back_when_cleaning_empties():
    assert clean_match_title("(Unabridged)") == "(Unabridged)"


@pytest.mark.parametrize(("a", "b"), [
    ("The Stand", "Stand, The"),
    ("The Stand", "Stand"),
    ("The Martian", "The Martian: A Novel"),
    ("The Martian", "The Martian (A Novel)"),
    ("Sharpe's Siege", "Sharpes Siege"),
    ("Les Misérables", "Les Miserables"),
    ("The Expanse Book 2", "The Expanse, Book Two"),
    ("Dune Part II", "Dune Part 2"),
    ("Apollo 13: The Story", "Apollo 13 - The Story"),
])
def test_title_similarity_ignores_spelling_differences(a, b):
    assert title_similarity(a, b) == 1.0
    assert title_similarity(b, a) == 1.0


@pytest.mark.parametrize(("a", "b"), [
    ("Foundation 1", "Foundation 2"),
    ("The Expanse Book 1", "The Expanse Book 2"),
    ("Dungeon Crawler Carl Book One", "Dungeon Crawler Carl Book Two"),
    ("What If?", "What If? 2"),
    ("The Long Running Saga Book 1: Dawn", "The Long Running Saga Book 2: Dawn"),
])
def test_title_similarity_never_agrees_across_volumes(a, b):
    # Even with a perfect author match the blend must stay under the 0.85 agreement threshold.
    assert title_author_score(a, ["Same Author"], b, ["Same Author"]) < 0.85
    assert title_author_score(b, ["Same Author"], a, ["Same Author"]) < 0.85


def test_title_similarity_treats_unnumbered_as_volume_one():
    assert title_similarity("Mistborn", "Mistborn 1") >= 0.8


def test_title_similarity_does_not_equate_a_real_subtitle_with_its_absence():
    # 'Mistborn' could be any Mistborn book, so a specific subtitle is not agreement.
    assert title_author_score(
        "Mistborn", ["Brandon Sanderson"], "Mistborn: Secret History", ["Brandon Sanderson"]
    ) < 0.85


def test_title_similarity_number_only_title_is_not_a_volume():
    assert title_similarity("1984", "1984: A Novel") == 1.0


def test_title_similarity_keeps_non_latin_titles_apart():
    assert title_similarity("ノルウェイの森", "ノルウェイの森") == 1.0
    assert title_similarity("ノルウェイの森", "海辺のカフカ") < 0.5


def test_title_similarity_empty_and_symbol_only():
    assert title_similarity("", "Dune") == 0.0
    assert title_similarity(None, "Dune") == 0.0
    assert title_similarity("???", "???") == 1.0
    assert title_similarity("???", "!!!") < 0.5


def test_title_author_score_matches_inverted_and_reinitialed_authors():
    assert title_author_score("The Stand", ["King, Stephen"], "The Stand", ["Stephen King"]) == 1.0
    assert title_author_score("The Hobbit", ["JRR Tolkien"], "The Hobbit", ["J. R. R. Tolkien"]) == 1.0
