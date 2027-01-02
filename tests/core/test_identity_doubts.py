"""Identity values that look wrong on their own evidence: a cut-off title, the author's name or a
series position in place of a title, and an author only the matched source names."""

from pathlib import Path

import pytest

from colophon.core.identity_doubts import identity_doubts, refresh_identity_doubts
from colophon.core.models import (
    BookState,
    BookUnit,
    EmbeddedTags,
    FindingCode,
    Phase,
    PhaseState,
    SeriesRef,
    SourceFile,
)
from colophon.core.phases import mark, resync_state
from colophon.core.triage import confidence_bucket


def _book(title="Dayworld", authors=("Philip José Farmer",), *, folder=None, stem="01", artist=None,
          album=None, series=None, title_prov="tag", author_prov="tag") -> BookUnit:
    src = Path("/lib") / (folder or f"Someone/{title}")
    b = BookUnit.new(source_folder=src)
    b.title, b.authors = title, list(authors)
    b.provenance = {"title": title_prov, "authors": author_prov}
    if series:
        b.series = [SeriesRef(name=series)]
    b.source_files = [SourceFile(path=src / f"{stem}.mp3", size=1, duration_seconds=1.0, ext="mp3",
                                 tags=EmbeddedTags(artist=artist, album=album))]
    return b


def _codes(book):
    return [f.code for f in identity_doubts(book)]


@pytest.mark.parametrize("title,authors,series", [
    ("The Song of the Quarkbeast (Un", ("Jasper Fforde",), None),   # ID3v1 cut it at 30 characters
    ("rides a Dread Legion", ("Raymond E. Feist",), None),          # its start is missing
    ("Fanny Flagg", ("Fanny Flagg",), None),
    ("Flagg, Fanny", ("Fanny Flagg",), None),
    ("Fanny Flagg", ("Fannie Flagg",), None),                       # a misspelled author
    ("Lost Regiment Series", ("William R. Forstchen",), "The Lost Regiment"),
    ("Dark Series Book 7", ("Christine Feehan",), None),
    ("Book 7", ("Christine Feehan",), None),
    ("Mitch Rapp, Book 3", ("Vince Flynn",), "Mitch Rapp"),
])
def test_a_suspicious_title_is_flagged(title, authors, series):
    [f] = identity_doubts(_book(title, authors, series=series))
    assert (f.code, f.field, f.current) == (FindingCode.SUSPECT_TITLE, "title", title)


@pytest.mark.parametrize("title,authors,series", [
    ("Dayworld", ("Philip José Farmer",), None),
    ("1984", ("George Orwell",), None),
    ("What If? (Second Edition)", ("Randall Munroe",), None),
    ("the martian", ("Andy Weir",), None),                    # lowercase throughout is only styling
    ("iPhone Secrets", ("A. Writer",), None),
    ("The Book of Lost Things", ("John Connolly",), None),
    ("Slaughterhouse 5", ("Kurt Vonnegut",), None),
    ("Mistborn Book 1", ("Brandon Sanderson",), None),        # no series says this is not its name
    ("Steve Jobs", ("Walter Isaacson",), None),
    ("Steve Jobs", ("Karen Blumenthal", "Lisa Jobs"), None),  # a shared surname is not the same name
    ("The Lost Regiment", ("William R. Forstchen",), "The Lost Regiment"),   # book one often is
    ("The Jungle Book 2", ("A. Writer",), None),
])
def test_an_ordinary_title_is_not_flagged(title, authors, series):
    assert _codes(_book(title, authors, series=series)) == []


def test_a_title_cut_mid_word_offers_the_folders_full_title():
    [f] = identity_doubts(_book("The Pillars of the Ear", ("Ken Follett",),
                                folder="Ken Follett/The Pillars of the Earth"))
    assert f.code is FindingCode.SUSPECT_TITLE
    assert f.suggested == "The Pillars of the Earth"


def test_a_title_missing_its_start_offers_the_folders_full_title():
    [f] = identity_doubts(_book("rides a Dread Legion", ("Raymond E. Feist",),
                                folder="Raymond E. Feist/Rides a Dread Legion"))
    assert f.suggested == "Rides a Dread Legion"


@pytest.mark.parametrize("title,authors,folder,series,fix", [
    ("Dark Series Book 7", ("Christine Feehan",), "Christine Feehan.-.Dark Bk07.-.Dark Dream", None,
     "Dark Dream"),
    ("rides a Dread Legion", ("Raymond Feist",), "Raymond Feist.-.Rides a Dread Legion", None,
     "Rides a Dread Legion"),
    ("The Song of the Quarkbeast (Un", ("Jasper Fforde",), "Jasper Fforde.-.Song of the QuarkBeast",
     None, "The Song of the Quarkbeast"),                  # the title itself, without the cut part
    # The folder has the article the title lacks, or a different ending, so it is the better one.
    ("Song of the Quarkbeast (Un", ("Jasper Fforde",), "Jasper Fforde.-.The Song of the Quarkbeast",
     None, "The Song of the Quarkbeast"),
    ("The Song of the Quarkbeast (Un", ("Jasper Fforde",), "Jasper Fforde.-.Song of the Dragonslayer",
     None, "Song of the Dragonslayer"),
    ("Fanny Flagg", ("Fannie Flagg",), "Fannie Flagg.-.Fried Green Tomatoes", None,
     "Fried Green Tomatoes"),
    # The folder spells the author without the middle initial, which is not a second title.
    ("Lost Regiment Series", ("William R. Forstchen",),
     "William Forstchen.-.The Lost Regiment Bk08.-.Men of War", "The Lost Regiment", "Men of War"),
    ("LFCH1a Cold.Hit", ("Linda Fairstein",), "Linda Fairstein.-.Alexandra Cooper Bk03.-.Cold Hit",
     "Alexandra Cooper", "Cold Hit"),                      # a ripper's file code in front
    # Nothing to offer: two possible titles, or a folder about something else.
    ("Dark Series Book 7", ("Christine Feehan",), "Dark Dream - Dark Curse", None, None),
    ("rides a Dread Legion", ("Raymond Feist",), "New Downloads", None, None),
])
def test_the_folders_title_is_offered_when_it_is_the_only_candidate(title, authors, folder, series, fix):
    [f] = identity_doubts(_book(title, authors, folder=f"lib/{folder}", series=series))
    assert f.suggested == fix


def test_a_title_the_user_typed_is_never_questioned():
    assert _codes(_book("Fanny Flagg", ("Fanny Flagg",), title_prov="manual")) == []


def _dayworld(**kw):
    return _book(**{"authors": ("Philip José Farmer", "Don Punchatz"), "author_prov": "hardcover",
                    "folder": "Farmer/Dayworld", "artist": "Philip Jose Farmer", **kw})


def test_an_author_only_the_source_names_is_flagged_with_the_backed_authors():
    [f] = identity_doubts(_dayworld())
    assert (f.code, f.field) == (FindingCode.UNBACKED_AUTHOR, "authors")
    assert f.current == "Philip José Farmer, Don Punchatz"
    assert (f.suggested, f.source) == ("Philip José Farmer", "hardcover")


@pytest.mark.parametrize("kw", [
    {"artist": "Philip Jose Farmer & Don Punchatz"},          # the tag names both
    {"folder": "Farmer and Punchatz/Dayworld"},               # the folder names the other
    {"stem": "Farmer, Punchatz - Dayworld"},                  # the filename does
    {"artist": None},                                         # nothing local to compare with
    {"artist": "Top 100 Sci-Fi Books"},                       # the tag names neither
])
def test_an_extra_author_with_local_backing_or_no_local_author_is_not_flagged(kw):
    assert _codes(_dayworld(**kw)) == []


def test_authors_that_did_not_come_from_a_match_are_not_flagged():
    b = _dayworld()
    b.provenance["authors"] = "manual"
    assert _codes(b) == []


def _identified(book, confidence=0.0):
    book.confidence, book.identity_confidence = confidence, 70.0
    mark(book, Phase.IDENTIFY, PhaseState.FRESH)
    refresh_identity_doubts(book)
    resync_state(book)
    return book


@pytest.mark.parametrize("confidence,settled", [(0.0, BookState.IDENTIFIED), (95.0, BookState.READY)])
def test_an_open_doubt_holds_a_book_back_until_it_is_dismissed(confidence, settled):
    b = _identified(_dayworld(), confidence)
    assert (b.state, confidence_bucket(b)) == (BookState.NEEDS_REVIEW, "mid")
    b.acknowledged_findings = [f.key for f in b.findings]
    resync_state(b)
    assert (b.state, confidence_bucket(b)) == (settled, "high")


def test_a_confirmed_book_is_not_held_back():
    b = _identified(_dayworld())
    b.manually_confirmed = True
    resync_state(b)
    assert (b.state, confidence_bucket(b)) == (BookState.READY, "high")


def test_refresh_is_idempotent_and_retracts_a_settled_doubt_with_its_dismissal():
    b = _dayworld()
    refresh_identity_doubts(b)
    first = list(b.findings)
    b.acknowledged_findings = [first[0].key]
    refresh_identity_doubts(b)
    assert b.findings == first and b.acknowledged_findings == [first[0].key]
    b.authors, b.provenance["authors"] = ["Philip José Farmer"], "manual"
    refresh_identity_doubts(b)
    assert b.findings == [] and b.acknowledged_findings == []


def test_the_backed_authors_are_offered_in_the_form_the_author_field_is_edited_in():
    # Applying the suggestion saves it through the author field, which separates people with ";".
    # Joined with commas, two authors were saved as one.
    [f] = identity_doubts(_dayworld(
        authors=("Philip José Farmer", "Piers Anthony", "Don Punchatz"),
        artist="Philip Jose Farmer & Piers Anthony"))
    assert f.suggested == "Philip José Farmer; Piers Anthony"


def test_a_code_in_front_is_only_a_problem_when_the_folder_has_the_rest():
    assert _codes(_book("LFCH1a Cold.Hit", ("Linda Fairstein",), folder="lib/Linda Fairstein")) == []
    assert _codes(_book("U2 by U2", ("U2",), folder="lib/U2 by U2")) == []
