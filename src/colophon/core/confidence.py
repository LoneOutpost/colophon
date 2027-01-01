"""Transparent weighted confidence scoring for book identification.

Pure function over (candidate, source results). Signals are additive, clamped to
[0, 100], and retained so the UI can explain every score.
"""

from __future__ import annotations

from colophon.core.isbn import isbn_equal
from colophon.core.match import clean_match_title, title_author_score, title_similarity
from colophon.core.models import BookUnit, ConfidenceSignal, _Base
from colophon.core.normalize import normalize_key
from colophon.core.sources import SourceResult

_AGREEMENT_THRESHOLD = 0.85  # title/author blend above this "agrees" with candidate
_AUTHORITY_MARGIN = 0.05  # fuzzy-score window within which authority decides "best"


class IdentificationOutcome(_Base):
    confidence: float
    signals: list[ConfidenceSignal] = []  # noqa: RUF012 - pydantic field default, copied per instance
    ranked: list[SourceResult] = []  # noqa: RUF012 - pydantic field default, copied per instance
    best: SourceResult | None = None
    author_inferred: bool = False


def _title_forms(title: str | None, subtitle: str | None) -> list[str]:
    """The title alone and, when there is a subtitle, "Title: Subtitle". Sources and tags disagree on
    which field the subtitle lives in, so both spellings are compared."""
    cleaned = clean_match_title(title)
    return [cleaned, f"{cleaned}: {subtitle}"] if cleaned and subtitle else [cleaned]


def _result_score(book: BookUnit, result: SourceResult) -> float:
    return max(
        title_author_score(ours, book.authors, theirs, result.authors)
        for ours in _title_forms(book.title, book.subtitle)
        for theirs in _title_forms(result.title, result.subtitle)
    )


def _runtime_bonus(book: BookUnit, result: SourceResult) -> float:
    """A bounded ranking adjustment from how closely the candidate's runtime matches the book's
    measured audio length: +0.10 for a tight match, sliding down to -0.15 for a gross mismatch (an
    abridged or wrong edition), 0 when either side lacks a runtime. Scaled to the 0-1 title/author
    score so it reorders near-ties and sinks wrong-length editions without overriding a clearly
    better title. This is why Audible candidates (which carry a runtime) sort by duration too."""
    if not (book.duration_ms > 0 and result.runtime_ms):
        return 0.0
    rel = abs(result.runtime_ms - book.duration_ms) / book.duration_ms
    return max(-0.15, 0.10 - rel)


def sort_by_runtime_closeness(book: BookUnit, results: list[SourceResult]) -> list[SourceResult]:
    """Order a list of candidates so the ones whose runtime is closest to the book's measured audio
    length come first. A manual source search (Audible especially) is usually browsing editions of a
    single book, where the length is the quickest way to spot the right one, so here duration leads
    outright rather than nudging near-ties as it does in `score_identification`. Candidates without a
    runtime keep their incoming (score-ranked) order at the end; a stable sort keeps that order as the
    tie-breaker between equally-close runtimes. Unchanged when the book has no measured duration."""
    if book.duration_ms <= 0:
        return results
    return sorted(
        results,
        key=lambda r: (0, abs(r.runtime_ms - book.duration_ms)) if r.runtime_ms else (1, 0),
    )


def _author_consensus(book: BookUnit, results: list[SourceResult]) -> SourceResult | None:
    """For an authorless book, the representative of the single author-cluster that
    >=2 distinct providers agree on, among candidates whose cleaned title matches the
    book's. None when the book has an author, or when no unique consensus exists
    (zero, or multiple competing >=2-provider clusters)."""
    if book.authors:
        return None
    btitle = clean_match_title(book.title)
    providers: dict[str, set[str]] = {}
    reps: dict[str, SourceResult] = {}
    for r in results:
        if not r.authors:
            continue
        if title_similarity(btitle, clean_match_title(r.title)) < _AGREEMENT_THRESHOLD:
            continue
        key = normalize_key(r.authors[0])
        if not key:
            continue
        providers.setdefault(key, set()).add(r.provider)
        reps.setdefault(key, r)
    strong = [k for k, p in providers.items() if len(p) >= 2]
    return reps[strong[0]] if len(strong) == 1 else None


def score_identification(
    book: BookUnit, results: list[SourceResult], *, authority: dict[str, int] | None = None
) -> IdentificationOutcome:
    signals: list[ConfidenceSignal] = []
    score = 0.0

    # Embedded-tag completeness: a clean candidate is itself weak evidence,
    # awarded regardless of whether external sources returned anything.
    if book.title and book.authors:
        score += 15
        signals.append(ConfidenceSignal(name="embedded_core", points=15, detail="title+author present"))

    if not results:
        return IdentificationOutcome(confidence=max(0.0, min(100.0, score)), signals=signals)

    # title/author closeness is a fuzzy match used several times below; compute
    # it once per result rather than re-running SequenceMatcher on every read.
    score_for = {id(r): _result_score(book, r) for r in results}

    def _rank_key(r: SourceResult) -> tuple[float, float]:
        # Blend the title/author score with a bounded runtime bonus, then keep raw runtime closeness
        # as a final tie-breaker for candidates that end up otherwise equal.
        closeness = -abs(r.runtime_ms - book.duration_ms) if (book.duration_ms > 0 and r.runtime_ms) else 0.0
        return (score_for[id(r)] + _runtime_bonus(book, r), closeness)

    ranked = sorted(results, key=_rank_key, reverse=True)
    best = ranked[0]

    if authority:
        # Authority decides among the strongest *title/author* agreements, independent of the runtime
        # re-ordering above, so `top` is the best title score rather than the runtime-ranked leader.
        top = max(score_for.values())
        comparable = [
            r for r in results
            if score_for[id(r)] >= _AGREEMENT_THRESHOLD and score_for[id(r)] >= top - _AUTHORITY_MARGIN
        ]
        if comparable:
            best = min(
                comparable,
                key=lambda r: (authority.get(r.provider, len(authority)), -score_for[id(r)]),
            )

    # Authorless consensus: with no local author to match on, agreement *among
    # sources* on title+author is the inferred identity (review-only; never Ready).
    inferred = _author_consensus(book, results)
    author_inferred = inferred is not None
    if author_inferred:
        best = inferred
        title_quality = title_similarity(clean_match_title(book.title), clean_match_title(inferred.title))
        pts = round(60 * title_quality)
        score += pts
        signals.append(ConfidenceSignal(
            name="cross_source_author_consensus", points=pts,
            detail=f"author '{inferred.authors[0]}' inferred from agreeing sources",
        ))

    # ASIN exact match — strongest single signal.
    asin_hit = book.asin and any(r.asin and r.asin == book.asin for r in results)
    if asin_hit:
        score += 60
        signals.append(ConfidenceSignal(name="asin_exact_match", points=60, detail=f"ASIN {book.asin}"))

    # ISBN exact match — equally strong; ISBN-10 and its ISBN-13 are treated as equal.
    isbn_hit = book.isbn and any(isbn_equal(book.isbn, r.isbn) for r in results)
    if isbn_hit:
        score += 60
        signals.append(ConfidenceSignal(name="isbn_exact_match", points=60, detail=f"ISBN {book.isbn}"))

    # Cross-source agreement on title+author — counted by DISTINCT provider, with
    # points scaled by match quality so a near-perfect agreement scores higher than
    # a borderline one. Tuned so a strong two-source agreement (15 embedded + ~60)
    # reaches the default review threshold without needing an ASIN match.
    agreeing_providers = {
        r.provider for r in results if score_for[id(r)] >= _AGREEMENT_THRESHOLD
    }
    if agreeing_providers:
        quality = max(score_for[id(r)] for r in results if r.provider in agreeing_providers)
        if len(agreeing_providers) >= 2:
            pts = round(60 * quality)
            score += pts
            signals.append(ConfidenceSignal(
                name="cross_source_agreement", points=pts,
                detail=f"{len(agreeing_providers)} providers agree ({quality:.2f})",
            ))
        else:
            pts = round(30 * quality)
            score += pts
            signals.append(ConfidenceSignal(
                name="single_source_match", points=pts, detail=f"1 provider agrees ({quality:.2f})",
            ))

    # Disagreement penalty — best match is poor.
    best_score = score_for[id(best)]
    if best_score < 0.5:
        penalty = -25
        score += penalty
        signals.append(ConfidenceSignal(name="disagreement_penalty", points=penalty, detail=f"best match {best_score:.2f}"))

    if book.duration_ms > 0 and best.runtime_ms:
        rel = abs(best.runtime_ms - book.duration_ms) / book.duration_ms
        if rel <= 0.05:
            score += 12
            signals.append(ConfidenceSignal(name="runtime_match", points=12, detail=f"runtime within {rel * 100:.0f}%"))
        elif rel >= 0.25:
            score += -15
            signals.append(ConfidenceSignal(name="runtime_mismatch", points=-15, detail=f"runtime off by {rel * 100:.0f}% (abridged or wrong edition?)"))

    if book.abridged is not None and best.abridged is not None:
        if book.abridged == best.abridged:
            score += 5
            signals.append(ConfidenceSignal(name="format_match", points=5, detail="abridged flag agrees"))
        else:
            score += -15
            signals.append(ConfidenceSignal(name="format_mismatch", points=-15, detail="abridged flag differs"))

    if authority and best_score >= _AGREEMENT_THRESHOLD:
        rank = authority.get(best.provider, len(authority))
        maxrank = max(authority.values())
        bonus = round(10 * (1 - rank / maxrank)) if maxrank > 0 else 10
        if bonus > 0:
            score += bonus
            signals.append(ConfidenceSignal(
                name="source_authority", points=bonus,
                detail=f"{best.provider} (authority #{rank + 1})",
            ))

    confidence = max(0.0, min(100.0, score))
    return IdentificationOutcome(
        confidence=confidence, signals=signals, ranked=ranked, best=best,
        author_inferred=author_inferred,
    )
