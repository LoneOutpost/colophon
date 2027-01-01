"""Identity values that look wrong on their own evidence, whatever the identity score says.

The score measures how well the library's labels agree with each other, so a wrong value that every
label repeats scores as well as a right one. These checks look at the value itself: a title that is
cut off, that is really the author's name or a position in a series, and an author that only the
matched source names while the book's own tags name somebody else on the list.

Each check raises a finding. While one is open the book is held back for review (see
`models.has_identity_doubt`); fixing the value or dismissing the finding releases it.
"""

from __future__ import annotations

import re

from colophon.core.confidence_axioms import MATCH_PROV
from colophon.core.folder_title import parse_folder_title
from colophon.core.metadata_quality import author_junk
from colophon.core.models import (
    IDENTITY_DOUBT_FINDINGS,
    BookUnit,
    Finding,
    FindingCode,
    FindingSeverity,
    Provenance,
)
from colophon.core.normalize import canonical_words, normalize_key
from colophon.core.people import split_people

# A title that is only a place in a series: "Book 7", or a name in front of one ("Dark Series Book 7").
_SERIES_POSITION = re.compile(
    r"^(?P<name>.*?)[\s,:\-(]*\b(?:book|bk|volume|vol)\b\.?\s*#?\s*\d+(?:\.\d+)?\)?$", re.IGNORECASE)
_ENDS_IN_SERIES = re.compile(r"\bseries$", re.IGNORECASE)
# Below this length a title followed by more letters is likelier a different word than a cut one.
_MIN_CUT_LENGTH = 10


def _is_series_position(title: str, book: BookUnit) -> bool:
    m = _SERIES_POSITION.match(title)
    if m is None:
        return False
    name = m["name"].strip()
    return (not name or bool(_ENDS_IN_SERIES.search(name))
            or any(normalize_key(s.name) == normalize_key(name) for s in book.series))


def _starts_mid_title(title: str) -> bool:
    """A lowercase first word in front of capitalized ones. A title that is lowercase throughout is
    only styled that way, and a first word with a capital inside it ("iPhone") is a name."""
    first, *rest = title.split()
    return first.isalpha() and first.islower() and any(w[0].isupper() for w in rest)


def _cut_mid_word(title: str, book: BookUnit) -> bool:
    """A folder or file name carries this title and then continues the same word."""
    if len(title) < _MIN_CUT_LENGTH:
        return False
    names = [book.source_folder.name, *(sf.path.stem for sf in book.source_files)]
    pattern = re.compile(re.escape(title) + r"[^\W\d_]", re.IGNORECASE)
    return any(pattern.search(name) for name in names)


def _fuller_folder_title(title: str, book: BookUnit) -> str | None:
    """The folder's own title when it contains this one and is complete, to offer as the fix."""
    folder = parse_folder_title(book.source_folder.name).title
    if not folder or folder == title or folder.count("(") != folder.count(")"):
        return None
    fragment = title.rsplit("(", 1)[0] if title.count("(") > title.count(")") else title
    return folder if fragment.strip().casefold() in folder.casefold() else None


def _title_doubt(book: BookUnit) -> Finding | None:
    title = (book.title or "").strip()
    if not title or book.provenance.get("title") == Provenance.MANUAL.value:
        return None
    suggested = None
    if any(normalize_key(title) == normalize_key(a) for a in book.authors):
        problem = "is the author's name"
    elif _is_series_position(title, book):
        problem = "is a position in a series"
    elif (title.count("(") > title.count(")") or title.count("[") > title.count("]")
          or _cut_mid_word(title, book)):
        problem, suggested = "looks cut off at the end", _fuller_folder_title(title, book)
    elif _starts_mid_title(title):
        problem, suggested = "looks cut off at the start", _fuller_folder_title(title, book)
    else:
        return None
    return Finding(code=FindingCode.SUSPECT_TITLE, severity=FindingSeverity.WARN,
                   detail=f'title "{title}" {problem}', field="title", current=title,
                   suggested=suggested, source=book.provenance.get("title"))


def _author_doubt(book: BookUnit) -> Finding | None:
    """Authors a match added that nothing local names. Silent unless the tags name one of the
    others: with no local author to compare against, the source is the only evidence there is."""
    source = book.provenance.get("authors")
    if source not in MATCH_PROV or len(book.authors) < 2:
        return None
    tagged = {normalize_key(person) for sf in book.source_files if sf.tags and sf.tags.artist
              for person in split_people(sf.tags.artist) if author_junk(person) == 0.0}
    if not any(normalize_key(a) in tagged for a in book.authors):
        return None
    folder = book.source_folder
    names = [folder.name, folder.parent.name, *(sf.path.stem for sf in book.source_files)]
    local_words = {w for name in names for w in canonical_words(name)}

    def backed(author: str) -> bool:
        key = normalize_key(author)
        # A folder or file often carries only the surname.
        return key in tagged or not key or key.split()[-1] in local_words

    kept = [a for a in book.authors if backed(a)]
    extra = [a for a in book.authors if not backed(a)]
    if not extra:
        return None
    return Finding(code=FindingCode.UNBACKED_AUTHOR, severity=FindingSeverity.WARN,
                   detail=f'only {source} lists {", ".join(extra)} as an author',
                   field="authors", current=", ".join(book.authors), suggested=", ".join(kept),
                   source=source)


def identity_doubts(book: BookUnit) -> list[Finding]:
    """The book's suspicious identity values, as findings. Pure."""
    return [f for f in (_title_doubt(book), _author_doubt(book)) if f is not None]


def refresh_identity_doubts(book: BookUnit) -> None:
    """Make the book carry exactly its current doubts. A retracted finding takes its dismissal with
    it, so the same value turning up again later is asked about again."""
    want = identity_doubts(book)
    have = [f for f in book.findings if f.code in IDENTITY_DOUBT_FINDINGS]
    if have == want:
        return
    gone = {f.key for f in have} - {f.key for f in want}
    book.findings = [f for f in book.findings if f.code not in IDENTITY_DOUBT_FINDINGS] + want
    book.acknowledged_findings = [k for k in book.acknowledged_findings if k not in gone]
