"""Find books that are listed more than once, and say whether they are copies or parts.

Two entries with the same title and author are usually two copies of a book. They can also be one
book the scanner split: half its files tagged "Part 1" and half "Part 2", or its discs in separate
folders. The difference matters, because removing a spare copy is tidying and removing a part loses
half the book, so the parts are recognized first and never described as copies.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Literal

from colophon.core.match import title_key
from colophon.core.metadata_quality import is_structural_marker
from colophon.core.models import BookUnit
from colophon.core.normalize import normalize_key
from colophon.core.sequence_marker import strip_parts

RepeatKind = Literal["copies", "parts"]
# Encoding and trimming move a recording's length slightly; an abridgement or a lost file moves it more.
_SAME_LENGTH = 0.01
_DIGITS = re.compile(r"\d+")


@dataclass(frozen=True)
class Repeat:
    """Books listed under one title and author that are one book."""

    kind: RepeatKind
    books: tuple[BookUnit, ...]
    summary: str

    @property
    def key(self) -> str:
        """The dismissal recorded on each book. It names the whole set, so another copy turning up
        later is asked about again."""
        return f"repeat:{','.join(sorted(b.id for b in self.books))}"


def _is_part_of_same(a: BookUnit, b: BookUnit) -> bool:
    if a.source_folder != b.source_folder:
        # "Dune CD1" and "Dune CD2": one name once the disc marker is gone.
        name_a, name_b = a.source_folder.name, b.source_folder.name
        return (a.source_folder.parent == b.source_folder.parent
                and name_a != name_b and strip_parts(name_a) == strip_parts(name_b))
    # In one folder, files named alike that fill in each other's numbering.
    stems_a = {sf.path.stem for sf in a.source_files}
    stems_b = {sf.path.stem for sf in b.source_files}
    shapes_a = {_DIGITS.sub("#", s) for s in stems_a}
    shapes_b = {_DIGITS.sub("#", s) for s in stems_b}
    return bool(shapes_a & shapes_b) and stems_a.isdisjoint(stems_b)


def cluster[T](items: Iterable[T], same: Callable[[T, T], bool]) -> list[list[T]]:
    """`items` in clusters where each member is `same` as another one in it."""
    clusters: list[list[T]] = []
    for item in items:
        linked: list[T] = []
        apart: list[list[T]] = []
        for c in clusters:
            if any(same(item, other) for other in c):
                linked += c
            else:
                apart.append(c)
        clusters = [*apart, [*linked, item]]
    return clusters


def _share_author(a: BookUnit, b: BookUnit) -> bool:
    return bool({normalize_key(x) for x in a.authors} & {normalize_key(x) for x in b.authors})


def format_length(ms: int) -> str:
    minutes = round(ms / 60_000)
    return f"{minutes // 60}h {minutes % 60}m"


def _describe_copies(books: list[BookUnit]) -> str:
    n = len(books)
    narrators = [{normalize_key(x) for x in b.narrators} for b in books]
    if all(narrators) and not any(a & b for i, a in enumerate(narrators) for b in narrators[i + 1:]):
        names = "; ".join(", ".join(b.narrators) for b in books)
        return f"{n} recordings by different narrators ({names})"
    sizes = [sorted(sf.size for sf in b.source_files) for b in books]
    if sizes[0] and all(s == sizes[0] for s in sizes):
        return f"{n} copies with identical files"
    lengths = [b.duration_ms for b in books]
    if not all(lengths):
        return f"{n} copies"
    if max(lengths) - min(lengths) <= _SAME_LENGTH * max(lengths):
        return f"{n} copies of the same length"
    *rest, last = [format_length(ms) for ms in lengths]
    return f"{n} copies, lengths differ ({', '.join(rest)} and {last})"


def find_repeats(books: Iterable[BookUnit]) -> list[Repeat]:
    """Every set of books that is one book, except the sets the user dismissed. Titles must match
    exactly once spelling is normalized, and the books must share a named author."""
    by_title: dict[str, list[BookUnit]] = defaultdict(list)
    for book in books:
        if book.missing or book.skipped or not book.authors or is_structural_marker(book.title):
            continue
        if key := title_key(book.title):
            by_title[key].append(book)

    found: list[Repeat] = []
    for titled in by_title.values():
        for same_book in cluster(titled, _share_author) if len(titled) > 1 else []:
            whole: list[BookUnit] = []
            for entries in cluster(same_book, _is_part_of_same):
                if len(entries) > 1:
                    found.append(Repeat("parts", tuple(entries),
                                        f"one book listed in {len(entries)} parts"))
                else:
                    whole += entries
            # A split book is compared with its copies once it is whole again.
            if len(whole) > 1:
                found.append(Repeat("copies", tuple(whole), _describe_copies(whole)))
    return [r for r in found if not all(r.key in b.acknowledged_findings for b in r.books)]
