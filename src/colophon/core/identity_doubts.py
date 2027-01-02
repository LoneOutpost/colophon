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
from difflib import SequenceMatcher

from colophon.core.confidence_axioms import MATCH_PROV
from colophon.core.identity_tokens import title_candidates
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
from colophon.core.textlist import join_list

# A title that is only a place in a series: "Book 7", or a name in front of one ("Dark Series Book 7").
_SERIES_POSITION = re.compile(
    r"^(?P<name>.*?)[\s,:\-(]*\b(?:book|bk|volume|vol)\b\.?\s*#?\s*\d+(?:\.\d+)?\)?$", re.IGNORECASE)
_ENDS_IN_SERIES = re.compile(r"\bseries$", re.IGNORECASE)
_FILE_CODE = re.compile(r"^(?=.*[A-Za-z])(?=.*\d)[A-Za-z0-9]{3,}$")
# Below this length a title followed by more letters is likelier a different word than a cut one.
_MIN_CUT_LENGTH = 10
_ARTICLES = frozenset({"the", "a", "an"})
# How alike two spellings of one name are ("Fanny Flagg", "Fannie Flagg"), given the same surname.
_SAME_NAME = 0.85


def _series_key(name: str) -> str:
    return normalize_key(name).removeprefix("the ")


def _is_author_name(title: str, book: BookUnit) -> bool:
    key = normalize_key(title)
    for author in map(normalize_key, book.authors):
        if key and key == author:
            return True
        words, author_words = key.split(), author.split()
        if (len(words) > 1 and len(words) == len(author_words) and words[-1] == author_words[-1]
                and SequenceMatcher(None, key, author).ratio() >= _SAME_NAME):
            return True
    return False


def _has_file_code(title: str, folder_title: str | None) -> bool:
    """A ripper's file code in front of the title the folder gives ("LFCH1a Cold.Hit"). The folder
    has to confirm the rest, since a real title can start the same way ("U2 by U2")."""
    code, _, rest = title.partition(" ")
    return bool(folder_title and _FILE_CODE.match(code)
                and canonical_words(rest) == canonical_words(folder_title))


def _is_series_name(title: str, book: BookUnit) -> bool:
    """The book's series with the word "Series" after it. The bare series name is left alone: the
    first book of a series often shares it."""
    name = _ENDS_IN_SERIES.sub("", title).strip()
    return name != title and any(_series_key(s.name) == _series_key(name) for s in book.series)


def _is_series_position(title: str, book: BookUnit) -> bool:
    m = _SERIES_POSITION.match(title)
    if m is None:
        return False
    name = m["name"].strip()
    return (not name or bool(_ENDS_IN_SERIES.search(name))
            or any(_series_key(s.name) == _series_key(name) for s in book.series))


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


def _folder_title(book: BookUnit) -> str | None:
    """The folder's own title, when exactly one part of its name can be that."""
    author_words = {w for a in book.authors for w in canonical_words(a)}
    found = [t for t in title_candidates(book.source_folder.name, authors=book.authors,
                                         series=[s.name for s in book.series])
             if not set(canonical_words(t)) <= author_words]
    return found[0] if len(found) == 1 and found[0] != book.title else None


def _fuller_folder_title(title: str, book: BookUnit) -> str | None:
    """The folder's title for one that was cut. They must share a real word, or the folder is naming
    something else."""
    folder = _folder_title(book)
    if folder is None:
        return None
    shared = set(canonical_words(title)) & set(canonical_words(folder))
    return folder if any(len(w) > 3 for w in shared) else None


def _without_cut_end(title: str, folder_title: str | None) -> str | None:
    """The title up to the bracket that was never closed, when the folder confirms the rest. Folder
    names often leave out a leading article or run words together, so the title spells it better."""
    openings = [i for i in (title.rfind("("), title.rfind("[")) if i > 0]
    if not openings or folder_title is None:
        return None
    kept = title[:max(openings)].strip()
    words, folder_words = canonical_words(kept), canonical_words(folder_title)
    if words and words[0] in _ARTICLES and folder_words and folder_words[0] not in _ARTICLES:
        words = words[1:]
    return kept if words and "".join(words) == "".join(folder_words) else None


def _title_doubt(book: BookUnit) -> Finding | None:
    title = (book.title or "").strip()
    if not title or book.provenance.get("title") == Provenance.MANUAL.value:
        return None
    suggested = None
    if _is_author_name(title, book):
        problem, suggested = "is the author's name", _folder_title(book)
    elif _is_series_position(title, book):
        problem, suggested = "is a position in a series", _folder_title(book)
    elif _is_series_name(title, book):
        problem, suggested = "is the series name", _folder_title(book)
    elif _has_file_code(title, _folder_title(book)):
        problem, suggested = "starts with a file code", _folder_title(book)
    elif (title.count("(") > title.count(")") or title.count("[") > title.count("]")
          or _cut_mid_word(title, book)):
        problem = "looks cut off at the end"
        suggested = _without_cut_end(title, _folder_title(book)) or _fuller_folder_title(title, book)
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
                   field="authors", current=", ".join(book.authors), suggested=join_list(kept),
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
