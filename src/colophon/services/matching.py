"""Shared source-search helpers: build a query from a book and gather candidate
results across sources concurrently, swallowing per-source failures."""

from __future__ import annotations

import asyncio
import logging

from colophon.core.match import clean_match_title
from colophon.core.models import BookUnit, _Base
from colophon.core.sources import MetadataSource, SourceQuery, SourceResult, SourceUnavailable

logger = logging.getLogger(__name__)


SEARCH_FIELDS = ("title", "author", "series", "asin", "isbn")


def query_for_book(book: BookUnit, fields: set[str] | None = None) -> SourceQuery:
    """A SourceQuery from a book's title, first author, first series, and asin.
    When `fields` is given, only the named fields (a subset of SEARCH_FIELDS) are
    populated; the others are left None so the source ignores them. `fields=None`
    keeps all four (backward compatible)."""
    use = set(SEARCH_FIELDS) if fields is None else fields
    author = book.authors[0] if book.authors else None
    series = book.series[0].name if book.series else None
    return SourceQuery(
        title=(clean_match_title(book.title) or None) if "title" in use else None,
        author=author if "author" in use else None,
        asin=book.asin if "asin" in use else None,
        isbn=book.isbn if "isbn" in use else None,
        series=series if "series" in use else None,
    )


_BREAKER_THRESHOLD = 3


class SourceBreaker:
    """Stops asking a source that keeps failing. Each failed lookup costs several timed-out attempts,
    so over a whole library one dead source would dominate the run. One breaker covers one run: a
    retry starts with a fresh one and asks every source again."""

    def __init__(self) -> None:
        self._failures: dict[str, int] = {}

    def is_open(self, name: str) -> bool:
        return self._failures.get(name, 0) >= _BREAKER_THRESHOLD

    def succeeded(self, name: str) -> None:
        self._failures[name] = 0

    def failed(self, name: str) -> None:
        self._failures[name] = self._failures.get(name, 0) + 1
        if self._failures[name] == _BREAKER_THRESHOLD:
            logger.warning(f"source {name} failed {_BREAKER_THRESHOLD} times in a row; skipping it for this run")


class GatheredMatches(_Base):
    """Candidates from every source that answered, plus the names of those that could not."""

    results: list[SourceResult] = []  # noqa: RUF012 - pydantic field default, copied per instance
    unavailable: list[str] = []  # noqa: RUF012 - pydantic field default, copied per instance


async def _safe_search(
    source: MetadataSource, query: SourceQuery, breaker: SourceBreaker
) -> list[SourceResult] | None:
    """The source's results, or None when it could not answer."""
    if breaker.is_open(source.name):
        return None
    try:
        results = await source.search(query)
    except SourceUnavailable as exc:
        logger.warning(f"source {source.name} unavailable: {exc}")
        breaker.failed(source.name)
        return None
    except Exception:  # one source failing must not abort the gather (BLE001 intentional)
        logger.warning(f"source {source.name} failed during search", exc_info=True)
        return None
    breaker.succeeded(source.name)
    return results


async def gather_matches(
    sources: list[MetadataSource], query: SourceQuery, *, breaker: SourceBreaker | None = None
) -> GatheredMatches:
    """Search all `sources` concurrently for `query`. A source that fails is logged and named in
    `unavailable`, so a caller can tell "no such book" from "nobody could say". Pass one `breaker`
    across the books of a run to skip a source that is down."""
    breaker = breaker or SourceBreaker()
    answers = await asyncio.gather(*(_safe_search(s, query, breaker) for s in sources))
    return GatheredMatches(
        results=[r for answer in answers if answer is not None for r in answer],
        unavailable=[s.name for s, answer in zip(sources, answers, strict=True) if answer is None],
    )
