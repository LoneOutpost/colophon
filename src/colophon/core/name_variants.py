"""Suggest catalog entries that are probably one name written two ways.

A suggestion is only ever confirmed by a person, so the series rules go past spelling: "Rapp" and
"Mitch Rapp" are offered when one author wrote both. When merging would leave two books with one
number the suggestion says which, and two reading orders of one series are not offered at all.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass, replace

from colophon.core.duplicates import cluster
from colophon.core.match import title_key
from colophon.core.models import BookUnit
from colophon.core.normalize import canonical_words, normalize_key

_PEOPLE: dict[str, Callable[[BookUnit], list[str]]] = {
    "author": lambda b: b.authors, "narrator": lambda b: b.narrators}
# What is added to a series name without changing which series it is.
_QUALIFIER = re.compile(r"\s*[(\[][^)\]]*[)\]]|\s*:.*$")
_LEADING = frozenset({"the", "a", "an"})
_TRAILING = frozenset({"series", "novel", "novels", "saga", "trilogy"})
_MIN_SHORT_NAME = 3


@dataclass(frozen=True)
class MergeSuggestion:
    kind: str                  # a catalog kind: "author", "narrator" or "series"
    names: tuple[str, ...]
    target: str                # the name to keep, one of `names`
    counts: tuple[int, ...]    # books per name, in the order of `names`
    clashes: tuple[str, ...] = ()   # series only: "Book 3: A, B" for each number both would use

    @property
    def key(self) -> str:
        """The record of a "keep separate" answer. It names every form, so a new one asks again."""
        return f"{self.kind}:{'|'.join(self.names)}"


@dataclass
class _Series:
    name: str
    words: tuple[str, ...]             # the name without articles, qualifiers or "Series"
    plain: bool                        # nothing like "Series" had to be removed from the end
    authors: set[str]
    qualified: bool                    # named with a qualifier: "(original)", ": Publication Order"
    numbered: dict[float, dict[str, str]]    # book number -> title key -> title
    count: int = 0


def _series_words(name: str) -> tuple[tuple[str, ...], bool]:
    words = canonical_words(_QUALIFIER.sub("", name))
    if len(words) > 1 and words[0] in _LEADING:
        words = words[1:]
    trimmed = words[:-1] if len(words) > 1 and words[-1] in _TRAILING else words
    return tuple(trimmed), len(trimmed) == len(words)


def _clashing(a: _Series, b: _Series) -> set[float]:
    """The numbers both series use, each for a different book."""
    return {n for n in a.numbered.keys() & b.numbered.keys()
            if a.numbered[n].keys().isdisjoint(b.numbered[n].keys())}


def _clashes(group: list[_Series]) -> tuple[str, ...]:
    numbers = {n for i, a in enumerate(group) for b in group[i + 1:] for n in _clashing(a, b)}
    return tuple(f"Book {n:g}: {', '.join(sorted({t for e in group for t in e.numbered[n].values()}))}"
                 for n in sorted(numbers))


def _same_series(a: _Series, b: _Series) -> bool:
    if not a.words or not b.words or not a.authors & b.authors:
        return False
    if a.words == b.words:
        # Qualifiers on a clash are two ways of ordering one series, which should stay two.
        return not ((a.qualified or b.qualified) and _clashing(a, b))
    short, full = sorted((a.words, b.words), key=len)
    if len(short) == 1 and len(full) == 2:         # a hero's surname: "Rapp", "Mitch Rapp"
        return short[0] == full[1] and len(short[0]) >= _MIN_SHORT_NAME
    if len(short) == len(full) > 1 and short[1:] == full[1:]:     # "Alex Cooper", "Alexandra Cooper"
        first, other = sorted((short[0], full[0]), key=len)
        return len(first) >= _MIN_SHORT_NAME and other.startswith(first)
    return False


def _suggestion(kind: str, counts: dict[str, int], rank: Callable[[str], tuple]) -> MergeSuggestion:
    names = tuple(sorted(counts))
    return MergeSuggestion(kind, names, min(names, key=rank), tuple(counts[n] for n in names))


def _people_merges(books: Iterable[BookUnit], kind: str) -> list[MergeSuggestion]:
    counts = Counter(name for b in books for name in set(_PEOPLE[kind](b)))
    forms: dict[str, dict[str, int]] = defaultdict(dict)
    for name, n in counts.items():
        if key := normalize_key(name):
            forms[key][name] = n
    # "First Last" before "Last, First", then the form in most use, then the one written out more.
    return [_suggestion(kind, found, lambda n: ("," in n, -counts[n], -len(n), n))
            for found in forms.values() if len(found) > 1]


def _series_merges(books: Iterable[BookUnit]) -> list[MergeSuggestion]:
    known: dict[str, _Series] = {}
    for b in books:
        if not b.series:
            continue
        ref = b.series[0]     # the catalog manages a book's primary series
        if ref.name not in known:
            words, plain = _series_words(ref.name)
            known[ref.name] = _Series(ref.name, words, plain, set(),
                                      bool(_QUALIFIER.search(ref.name)), defaultdict(dict))
        entry = known[ref.name]
        entry.count += 1
        entry.authors |= {normalize_key(a) for a in b.authors}
        if ref.sequence is not None:
            entry.numbered[ref.sequence][title_key(b.title)] = b.title or ""

    # Compared within one author, so a big catalog is not compared pair by pair.
    by_author: dict[str, list[_Series]] = defaultdict(list)
    for entry in known.values():
        for author in entry.authors:
            by_author[author].append(entry)
    found: dict[str, MergeSuggestion] = {}
    for written in by_author.values():
        for group in cluster(written, _same_series):
            if len(group) < 2:
                continue
            # The name without "Series" on the end, then the fuller one, then the one in most use.
            s = _suggestion("series", {e.name: e.count for e in group}, lambda n: (
                not known[n].plain, -len(" ".join(known[n].words)), -known[n].count, n))
            found[s.key] = replace(s, clashes=_clashes(group))
    return list(found.values())


def suggest_merges(books: Iterable[BookUnit], kind: str,
                   dismissed: Collection[str] = ()) -> list[MergeSuggestion]:
    """Groups of `kind` entries that look like one name, the most used first. Kinds other than
    people and series have none."""
    if kind in _PEOPLE:
        found = _people_merges(books, kind)
    elif kind == "series":
        found = _series_merges(books)
    else:
        return []
    return sorted((s for s in found if s.key not in dismissed),
                  key=lambda s: (-sum(s.counts), s.target))
