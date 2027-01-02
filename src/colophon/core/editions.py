"""Books whose files are not as long as the edition their Audible ID names.

An ID usually arrives in the files' own tags, and nothing else checks it. When the lengths differ the
book may be another recording, in which case the narrator, cover and chapter times that came with the
ID are another recording's too. A changed speed or cut silence looks the same, so this only asks.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping

from colophon.core.duplicates import format_length
from colophon.core.match import clean_match_title, title_author_score
from colophon.core.models import BookUnit, FindingCode, _Base, active_findings
from colophon.core.sources import SourceResult

# Measured on a real library: editions that match are within 2%, and a few percent is trimmed credits.
_LIMIT = 0.05
# Title and author agreement (0 to 1) for a search result to be the same book.
_SAME_BOOK = 0.9


class ListedEdition(_Base):
    """What a source lists for one Audible ID. `runtime_ms` is None when it had no answer."""

    runtime_ms: int | None = None
    narrators: list[str] = []  # noqa: RUF012 - pydantic field default, copied per instance


def edition_key(book: BookUnit) -> str:
    """The record of a "keep this edition" answer. It names the ID, so another ID asks again."""
    return f"edition:{book.asin}"


def _difference(book: BookUnit, listed: Mapping[str, ListedEdition]) -> float:
    """How far the book's length is from its edition's, as a fraction; 0 when that is not known."""
    edition = listed.get(book.asin or "")
    if edition is None or not edition.runtime_ms:
        return 0.0
    return abs(book.duration_ms - edition.runtime_ms) / edition.runtime_ms


def _is_whole(book: BookUnit) -> bool:
    """Whether the book's length means anything: every file is there and readable."""
    return (not book.missing and bool(book.source_files)
            and all(sf.duration_seconds > 0 for sf in book.source_files)
            and all(f.code is not FindingCode.MISSING_TRACKS for f in active_findings(book)))


def check_editions(books: Iterable[BookUnit], listed: Mapping[str, ListedEdition],
                   partial: Collection[str] = ()) -> list[BookUnit]:
    """Books over the limit from their edition's length, furthest first. `partial` holds the ids of
    books that are one part of a split book; the Queue already asks about those."""
    off = [(d, b) for b in books
           if (d := _difference(b, listed)) > _LIMIT and _is_whole(b) and b.id not in partial
           and edition_key(b) not in b.acknowledged_findings]
    return [b for _, b in sorted(off, key=lambda pair: -pair[0])]


def edition_note(book: BookUnit, edition: ListedEdition) -> str:
    """Both lengths and the listed narrator, which is what listening to a minute can settle."""
    note = (f"Files are {format_length(book.duration_ms)}, "
            f"listed edition is {format_length(edition.runtime_ms or 0)}")
    return f"{note}, read by {', '.join(edition.narrators)}" if edition.narrators else note


def other_editions(book: BookUnit, results: Iterable[SourceResult]) -> list[SourceResult]:
    """The results that are this book under another ID. A catalog search by title also returns box
    sets, books about the author and unrelated near-spellings, and they can sort first by length."""
    return [r for r in results
            if r.asin != book.asin and title_author_score(
                clean_match_title(book.title), book.authors, clean_match_title(r.title), r.authors
            ) >= _SAME_BOOK]


def ids_to_look_up(books: Iterable[BookUnit], listed: Mapping[str, ListedEdition]) -> list[str]:
    """The Audible IDs in `books` that have not been asked about."""
    return sorted({b.asin for b in books if b.asin and not b.missing} - listed.keys())
