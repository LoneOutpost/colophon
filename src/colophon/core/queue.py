"""The review queue: the books that need a person, grouped by what probably caused each problem.

Derived, never stored: computed from the books and the maintained graph each time the Library
renders, so any fix anywhere (a folder confirmed, a finding acknowledged, a match applied) shows on
the next repaint with nothing to keep in sync.

A book is queued for a reason (blocked, unsure, an open finding, a weak identity) and each reason
names a probable cause: a folder, or the book itself. Books sharing a cause form one group, so a
misclassified author folder reads as one item to fix at the folder instead of N books to fix one by
one; that is also what shows where the automatic identifier errs.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from colophon.core.duplicates import Repeat, find_repeats
from colophon.core.guidance import TITLE_CONFLICT_PREFIX, finding_phrase, finding_scope
from colophon.core.metadata_quality import is_chapter_file_name
from colophon.core.models import (
    BLOCKING_FINDINGS,
    BookState,
    BookUnit,
    Finding,
    FindingCode,
    active_findings,
    has_identity_doubt,
)
from colophon.core.phases import DEFAULT_IDENTITY_THRESHOLD
from colophon.core.triage import confidence_bucket, has_blocking_error, weak_identity_reason

ReasonKind = Literal["blocked", "unsure", "finding", "weak", "copies", "parts"]
KindOf = Callable[[Path], str]   # a folder's classified kind in the maintained graph, "" when none

_ENTITY_KINDS = frozenset({"author", "series", "franchise"})
# READY is deliberately absent. A book made Ready by a strong source match keeps its open findings
# (a match does not acknowledge them), so it stays queued until one is resolved. Mark ready needs no
# exclusion here: it confirms the book, which the early return below already settles. Only a
# finished or skipped book is settled by state alone.
_SETTLED_STATES = frozenset({BookState.SKIPPED, BookState.ORGANIZED, BookState.ENCODED})
_FOLDER_PROVENANCE = frozenset({"directory", "graphing"})
_LOOSE_CHAPTER = "loose chapter file"
_LOOSE_CHAPTER_UNREADABLE = "loose chapter file that can't be read"


@dataclass(frozen=True)
class Cause:
    """What probably produced a problem: a folder (shared by its books) or one book."""

    kind: Literal["folder", "book"]
    path: Path
    book_id: str | None = None   # set for a book cause: clustered books share a source folder


@dataclass(frozen=True)
class QueueReason:
    kind: ReasonKind
    phrase: str                  # the problem in plain words; part of the grouping key
    cause: Cause


@dataclass
class QueueGroup:
    kind: ReasonKind
    phrase: str
    cause: Cause
    books: list[BookUnit] = field(default_factory=list)
    dismiss_key: str | None = None   # set when the group can be dismissed as a whole

    @property
    def label(self) -> str:
        if self.phrase in (_LOOSE_CHAPTER, _LOOSE_CHAPTER_UNREADABLE):
            n = len(self.books)
            phrase = self.phrase if n == 1 else self.phrase.replace("file", "files", 1)
            return f"{self.cause.path.name}: {n} {phrase}"
        if self.kind in ("copies", "parts"):
            return f"{self.books[0].title}: {self.phrase}"
        if self.cause.kind == "folder" and len(self.books) > 1:
            n = len(self.books)
            return f"{n} books under {self.cause.path.name}: {self.phrase}"
        book = self.books[0]
        return f"{book.title or book.source_folder.name}: {self.phrase}"


@dataclass
class Queue:
    groups: list[QueueGroup]
    book_count: int              # distinct books; a book with two causes counts once


def nearest_classified(folder: Path, root: Path, kind_of: KindOf,
                       kinds: Iterable[str]) -> Path | None:
    """The nearest folder at or above `folder` (up to and including `root`) classified as one of
    `kinds`, or None."""
    wanted = frozenset(kinds)
    cur = folder
    while True:
        if kind_of(cur) in wanted:
            return cur
        if cur == root or root not in cur.parents:
            return None
        cur = cur.parent


def _book_cause(book: BookUnit) -> Cause:
    return Cause("book", book.source_folder, book_id=book.id)


def _folder_cause(book: BookUnit, root: Path, kind_of: KindOf, kinds: Iterable[str]) -> Cause | None:
    found = nearest_classified(book.source_folder, root, kind_of, kinds)
    return Cause("folder", found) if found is not None else None


def _missing_fallback_cause(book: BookUnit, root: Path) -> Cause:
    """A missing book's parent folder, when no entity ancestor is classified — clamped to the scan
    root, since a book AT the root has no parent to blame that is still inside the library."""
    p = book.source_folder.parent
    if root == book.source_folder or (root != p and root not in p.parents):
        return Cause("folder", root)
    return Cause("folder", p)


def _finding_reason(book: BookUnit, finding: Finding, root: Path, kind_of: KindOf) -> QueueReason:
    scope = finding_scope(finding)
    phrase = finding_phrase(finding)
    if scope == "author_folder":
        cause = _folder_cause(book, root, kind_of, {"author"}) or _book_cause(book)
    elif scope == "own_folder":
        cause = Cause("folder", book.source_folder)
    else:
        cause = _book_cause(book)
    return QueueReason("finding", phrase, cause)


def _weak_folder_cause(book: BookUnit, root: Path, kind_of: KindOf) -> tuple[str, Cause | None]:
    """The weak identity field ("" when none) and, when a folder supplied it, the nearest ancestor
    classified as that field's role: the folder whose confirmation would settle it."""
    weak = weak_identity_reason(book)
    if weak is None:
        return "", None
    field_name, provenance = weak
    if provenance not in _FOLDER_PROVENANCE:
        return field_name, None
    return field_name, _folder_cause(book, root, kind_of, {field_name})


def _weak_reason(book: BookUnit, root: Path, kind_of: KindOf) -> QueueReason:
    field_name, cause = _weak_folder_cause(book, root, kind_of)
    if cause is not None:
        return QueueReason("weak", f"{field_name} only from the folder", cause)
    if field_name:
        return QueueReason("weak", f"{field_name} weakly backed", _book_cause(book))
    return QueueReason("weak", "identity weakly backed", _book_cause(book))


def _is_loose_chapter(book: BookUnit) -> bool:
    """A lone chapter file that became a book of its own because the rest of its book is not there
    or was not recognized. Which book it belongs to is a question about its folder."""
    return (book.state is BookState.NEEDS_REVIEW and len(book.source_files) == 1
            and is_chapter_file_name(book.source_files[0].path.stem))


def _about_the_title(finding: Finding) -> bool:
    return finding.code is FindingCode.METADATA_CONFLICT and (
        finding.field == "title" or finding.detail.startswith(TITLE_CONFLICT_PREFIX))


def queue_reasons(book: BookUnit, *, root: Path, kind_of: KindOf) -> list[QueueReason]:
    """Every reason `book` needs a person, most urgent first. Empty when it needs nobody."""
    if _is_loose_chapter(book) and not book.missing and not book.manually_confirmed:
        unreadable = has_blocking_error(book)
        return [QueueReason("blocked" if unreadable else "unsure",
                            _LOOSE_CHAPTER_UNREADABLE if unreadable else _LOOSE_CHAPTER,
                            Cause("folder", book.source_folder))]
    reasons: list[QueueReason] = []
    if has_blocking_error(book):
        if book.missing:
            reasons.append(QueueReason("blocked", "files missing from disk",
                                       _folder_cause(book, root, kind_of, _ENTITY_KINDS)
                                       or _missing_fallback_cause(book, root)))
        else:
            reasons.append(QueueReason("blocked", "a file can't be read", _book_cause(book)))
    # A confirmation settles everything but a blocking error; a finished or skipped book is done.
    if book.manually_confirmed or book.state in _SETTLED_STATES:
        return reasons
    # A doubted title or author is listed below as its own finding. Repeating the book as "unsure"
    # would say nothing new unless the identity is weak as well.
    only_doubted = (has_identity_doubt(book)
                    and book.identity_confidence >= DEFAULT_IDENTITY_THRESHOLD)
    if book.state is BookState.NEEDS_REVIEW and not only_doubted:
        # Blame what is actually weak. Only a folder-supplied field points at a folder; a book whose
        # author came from its tags is unsure for its own reasons (a publisher read as its title,
        # say), and confirming the folder above it would change nothing.
        cause = _weak_folder_cause(book, root, kind_of)[1] or _book_cause(book)
        reasons.append(QueueReason("unsure", "identity unsure", cause))
    findings = active_findings(book)
    title_doubted = any(f.code is FindingCode.SUSPECT_TITLE for f in findings)
    for finding in findings:
        # Audio quality has its own list (check_quality). A folder that disagrees with a title
        # already listed as wrong asks the same question twice.
        if (finding.code not in BLOCKING_FINDINGS and finding.code is not FindingCode.MIXED_QUALITY
                and not (title_doubted and _about_the_title(finding))):
            reasons.append(_finding_reason(book, finding, root, kind_of))
    # A weak score is only its own reason when nothing above already explains it.
    explained = any(r.kind in ("unsure", "finding") for r in reasons)
    if not explained and confidence_bucket(book) != "high":
        reasons.append(_weak_reason(book, root, kind_of))
    return reasons


def _repeat_group(repeat: Repeat) -> QueueGroup:
    """Copies or parts of one book. Parts point at the folder that holds them all."""
    first = repeat.books[0]
    cause = _book_cause(first)
    if repeat.kind == "parts":
        folders = {b.source_folder for b in repeat.books}
        cause = Cause("folder", first.source_folder if len(folders) == 1
                      else first.source_folder.parent)
    return QueueGroup(repeat.kind, repeat.summary, cause, list(repeat.books), repeat.key)


def build_queue(books: Iterable[BookUnit], *, root_for: Callable[[Path], Path],
                kind_of: KindOf) -> Queue:
    """Group every queued book by (reason, problem, cause). Blocked groups first, then the biggest
    causes: one folder fix that clears twelve books outranks twelve one-off fixes."""
    groups: dict[tuple[str, str, Cause], QueueGroup] = {}
    queued: set[str] = set()
    books = list(books)
    for book in books:
        reasons = queue_reasons(book, root=root_for(book.source_folder), kind_of=kind_of)
        for reason in dict.fromkeys(reasons):
            key = (reason.kind, reason.phrase, reason.cause)
            group = groups.setdefault(key, QueueGroup(reason.kind, reason.phrase, reason.cause))
            group.books.append(book)
            queued.add(book.id)
    # Unlike the reasons above, this is about the set, so confirming one book does not settle it.
    repeats = [_repeat_group(r) for r in find_repeats(books)]
    queued.update(b.id for g in repeats for b in g.books)
    ordered = sorted([*groups.values(), *repeats],
                     key=lambda g: (g.kind != "blocked", -len(g.books), g.label))
    return Queue(groups=ordered, book_count=len(queued))


def check_matches(books: Iterable[BookUnit], threshold: float) -> list[BookUnit]:
    """Matched books whose provider fit stayed under the Ready threshold, worst fit first. Their own
    lane, not the queue: a weak fit says the match is uncertain, not that the book is wrong."""
    weak = [b for b in books
            if 0 < b.confidence < threshold and not b.manually_confirmed
            and not has_blocking_error(b)]
    return sorted(weak, key=lambda b: b.confidence)


def check_quality(books: Iterable[BookUnit]) -> list[BookUnit]:
    """Books whose files differ in audio quality, by title. Their own lane, not the queue: the book
    is identified, and the question is whether to keep the files as they are."""
    mixed = [b for b in books
             if not b.manually_confirmed and b.state not in _SETTLED_STATES
             and any(f.code is FindingCode.MIXED_QUALITY for f in active_findings(b))]
    return sorted(mixed, key=lambda b: (b.title or b.source_folder.name).casefold())
