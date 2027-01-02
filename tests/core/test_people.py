from colophon.core.people import author_value, people_disagree, split_people


def test_splits_multiple_full_names_on_comma():
    assert split_people("Brandon Sanderson, Janci Patterson") == [
        "Brandon Sanderson", "Janci Patterson",
    ]


def test_keeps_last_first_single_name():
    assert split_people("Herbert, Frank") == ["Herbert, Frank"]


def test_keeps_suffix_name():
    assert split_people("Smith, Jr.") == ["Smith, Jr."]


def test_splits_on_ampersand_and_and_and_semicolon():
    assert split_people("A & B") == ["A", "B"]
    assert split_people("A and B") == ["A", "B"]
    assert split_people("A; B") == ["A", "B"]


def test_ampersand_then_comma_chunk_kept_when_not_full_names():
    assert split_people("A & B, C") == ["A", "B, C"]


def test_does_not_split_the_word_inside_a_name():
    assert split_people("Anderson") == ["Anderson"]


def test_none_and_blank_give_empty():
    assert split_people(None) == []
    assert split_people("") == []
    assert split_people("   ") == []


def test_documented_tradeoff_multiword_surname_last_first_is_split():
    # Known auto-mode limitation: a lone "Multi Word Surname, First" is wrongly
    # split because both parts contain whitespace. Mitigated by a provider hint.
    assert split_people("Le Guin, Ursula K.") == ["Le Guin", "Ursula K."]


def test_hint_semicolon_keeps_last_first_names():
    assert split_people("Herbert, Frank; King, Stephen", separators=[";"]) == [
        "Herbert, Frank", "King, Stephen",
    ]


def test_hint_comma_splits_unconditionally():
    assert split_people("Brandon Sanderson, Janci Patterson", separators=[","]) == [
        "Brandon Sanderson", "Janci Patterson",
    ]


def test_hint_separator_absent_returns_single_element():
    assert split_people("Frank Herbert", separators=[","]) == ["Frank Herbert"]


def test_hint_multiple_separators():
    assert split_people("A; B & C", separators=[";", "&"]) == ["A", "B", "C"]


def test_looks_like_person_name_accepts_real_author_shapes():
    from colophon.core.people import looks_like_person_name
    for s in ["Kim Stanley Robinson", "AC Crispin", "A D Trosper", "A. Lee Martinez",
              "A Wrighton", "Agatha Christie", "AJ Hartley and David Hewson", "L. Frank Baum"]:
        assert looks_like_person_name(s), s


def test_looks_like_person_name_rejects_non_names():
    from colophon.core.people import looks_like_person_name
    for s in ["1984", "[Ciaphas Cain 13] Dead in the Water", "the collected works",
              "The Complete Works of Someone Big Long", "", None]:
        assert not looks_like_person_name(s), s


def test_split_people_strips_a_byline_prefix():
    # A folder titled "By Bernard Cornwell" names the same author as the bare tag. Leaving the prefix
    # attached made the two compare unequal and raised a false metadata conflict.
    from colophon.core.people import split_people
    assert split_people("By Bernard Cornwell") == ["Bernard Cornwell"]
    assert split_people("Written by Alex Kava") == ["Alex Kava"]
    assert split_people("Author: Anne McCaffrey") == ["Anne McCaffrey"]
    assert split_people("By Clarke & Baxter") == ["Clarke", "Baxter"]


def test_split_people_keeps_names_that_merely_start_with_by():
    from colophon.core.people import split_people
    assert split_people("Byron Preiss") == ["Byron Preiss"]
    assert split_people("Bywater Smith") == ["Bywater Smith"]


def test_names_disagree_when_the_folder_and_its_elected_value_share_nothing():
    from colophon.core.people import names_disagree
    # The three real cases: a bulk-tagger string, a series folder read as a surname, and a series
    # folder whose books' tags elected the author.
    assert names_disagree("Neal Stephenson", "Top 100 Sci-Fi Books")
    assert names_disagree("Jim Stringer", "Martin")
    assert names_disagree("Harry Bosch (series)", "Connelly, Michael")


def test_names_agree_across_format_initials_and_co_authors():
    from colophon.core.people import names_disagree
    assert not names_disagree("Connelly, Michael", "Michael Connelly")
    assert not names_disagree("Tolkien", "J.R.R. Tolkien")
    assert not names_disagree("Clarke, Baxter", "Clarke and Baxter")
    assert not names_disagree("Neal Stephenson", "Neal Stephenson")
    assert not names_disagree("Neal Stephenson", "")   # no elected value, nothing to disagree with


def test_a_narrator_credit_is_not_part_of_the_author():
    assert split_people("Linda Fairstein--Narr: Allison Janney") == ["Linda Fairstein"]
    assert split_people("Lee Smith -- Narrated by A. Reader & B. Reader") == ["Lee Smith"]


def test_a_narrator_credit_alone_is_kept():
    assert split_people("--Narr: Allison Janney") == ["--Narr: Allison Janney"]


def test_people_disagree_only_when_each_side_names_someone_the_other_does_not():
    assert people_disagree("Some Narrator", "Isaac Asimov")
    assert not people_disagree("Linda Fairstein--Narr: Allison Janney", "Linda Fairstein")
    assert not people_disagree("Anne McCaffrey & Elizabeth Scarborough", "Anne McCaffrey")
    assert not people_disagree("", "Isaac Asimov")


def test_a_co_author_after_a_narrator_credit_is_kept():
    assert split_people("Lee Smith--Narr: Linda Stephens; John Roe") == ["Lee Smith", "John Roe"]
    assert split_people("Lee Smith--Narr: Linda Stephens, John Roe", separators=[","]) == [
        "Lee Smith", "John Roe"]


def test_a_narrator_credit_in_its_own_entry_is_not_a_person():
    assert split_people("Lee Smith; --Narr: Linda Stephens") == ["Lee Smith"]


def test_an_author_value_names_each_person_separately():
    assert author_value("Arthur Clarke & Stephen Baxter") == "Arthur Clarke; Stephen Baxter"
    assert author_value("By Bernard Cornwell") == "Bernard Cornwell"
    assert author_value("Lee Smith--Narr: Linda Stephens; John Roe") == "Lee Smith; John Roe"


def test_an_author_value_leaves_commas_alone():
    # "Last, First" and two names look the same, so splitting could cut one author in half.
    assert author_value("Le Guin, Ursula K.") == "Le Guin, Ursula K."
    assert author_value("Le Guin, Ursula K. & Herbert, Frank") == "Le Guin, Ursula K.; Herbert, Frank"
