from pathlib import Path

from colophon.core.models import (
    BookState,
    BookUnit,
    Finding,
    FindingCode,
    FindingSeverity,
    SeriesRef,
    active_findings,
)
from colophon.core.triage import (
    FACET_DEFAULTS,
    apply_facets,
    confidence_bucket,
    has_weak_identity,
    missing_fields,
    sort_books,
)


def _book(**kw) -> BookUnit:
    b = BookUnit.new(source_folder=Path("/lib/x"))
    for k, v in kw.items():
        setattr(b, k, v)
    return b


def test_confidence_bucket_reads_identity_against_the_local_ceiling():
    # 'high' starts at 70, the most the library's own labelling can prove; 'mid' at 60% of it.
    assert confidence_bucket(_book(identity_confidence=0.0)) == "low"
    assert confidence_bucket(_book(identity_confidence=41.9)) == "low"
    assert confidence_bucket(_book(identity_confidence=42.0)) == "mid"
    assert confidence_bucket(_book(identity_confidence=69.9)) == "mid"
    assert confidence_bucket(_book(identity_confidence=70.0)) == "high"
    assert confidence_bucket(_book(identity_confidence=100.0)) == "high"


def test_a_poor_match_score_does_not_lower_the_bucket():
    # Real case: The Mediterranean Caper, identity 95 of 95 once matched, provider fit 53. The match
    # added evidence; featuring its fit score instead turned a well-backed book amber.
    assert confidence_bucket(_book(confidence=53.0, identity_confidence=95.0)) == "high"


def test_the_match_score_alone_never_lifts_the_bucket():
    assert confidence_bucket(_book(confidence=90.0, identity_confidence=30.0)) == "low"


def test_sort_worst_first_ranks_by_identity_confidence():
    strong = _book(title="A", confidence=0.0, identity_confidence=90.0)
    weak = _book(title="B", confidence=0.0, identity_confidence=20.0)
    assert sort_books([strong, weak], "conf_asc") == [weak, strong]
    assert sort_books([weak, strong], "conf_desc") == [strong, weak]


def test_has_weak_identity():
    assert has_weak_identity(_book(provenance={"authors": "graphing"}))
    assert has_weak_identity(_book(provenance={"series": "directory"}))
    assert has_weak_identity(_book(provenance={"authors": "filename"}))
    assert not has_weak_identity(_book(provenance={"authors": "tag"}))
    assert not has_weak_identity(_book(provenance={"authors": "manual", "series": "audnexus"}))
    assert not has_weak_identity(_book(provenance={}))


def test_missing_fields():
    full = _book(series=[SeriesRef(name="S")], cover_path=Path("/c.jpg"),
                 asin="B1", narrators=["N"], publish_year=2020)
    assert missing_fields(full) == set()
    assert missing_fields(_book()) == {"series", "cover", "ident", "narrator", "year"}
    assert "cover" not in missing_fields(_book(cover_url="http://x/c.jpg"))
    assert "ident" not in missing_fields(_book(isbn="9780000000000"))


def test_active_findings_skips_dismissed_and_retired_ones():
    f = Finding(code=FindingCode.MIXED_WORKS, severity=FindingSeverity.ERROR, detail="x")
    assert active_findings(_book(findings=[f]))
    assert not active_findings(
        _book(findings=[f], acknowledged_findings=[FindingCode.MIXED_WORKS])
    )
    assert not active_findings(_book())
    # LOOSE_IN_AUTHOR is retired from the user-facing surface -> not an open finding
    loose = Finding(code=FindingCode.LOOSE_IN_AUTHOR, severity=FindingSeverity.WARN, detail="x")
    assert not active_findings(_book(findings=[loose]))


def test_identity_tiers_maps_local_and_match():
    from colophon.core.triage import identity_tiers
    assert identity_tiers(_book(provenance={"authors": "filename"})) == {"filename"}
    assert identity_tiers(_book(provenance={"authors": "tag", "series": "graphing"})) == {"tag", "graphing"}
    # Any external match provider collapses to "match".
    assert identity_tiers(_book(provenance={"authors": "audnexus"})) == {"match"}
    assert identity_tiers(_book(provenance={"authors": "openlibrary", "series": "hardcover"})) == {"match"}
    # Empty / missing provenance contributes nothing.
    assert identity_tiers(_book(provenance={})) == set()
    assert identity_tiers(_book(provenance={"authors": ""})) == set()


def test_weak_identity_reason_precedence():
    from colophon.core.triage import weak_identity_reason
    # Author inferred -> author reason.
    assert weak_identity_reason(_book(provenance={"authors": "filename"})) == ("author", "filename")
    # Author trusted, series inferred -> series reason.
    assert weak_identity_reason(
        _book(provenance={"authors": "tag", "series": "directory"})
    ) == ("series", "directory")
    # Both inferred -> author governs.
    assert weak_identity_reason(
        _book(provenance={"authors": "graphing", "series": "filename"})
    ) == ("author", "graphing")
    # Fully trusted -> None.
    assert weak_identity_reason(_book(provenance={"authors": "tag", "series": "audnexus"})) is None
    assert weak_identity_reason(_book(provenance={})) is None


def test_facet_defaults_are_no_constraint():
    assert FACET_DEFAULTS == {"state": [], "confidence": [], "id_trust": [], "missing": []}
    books = [_book(confidence=10.0), _book(confidence=90.0)]
    assert apply_facets(books, dict(FACET_DEFAULTS)) == books  # nothing filtered


def test_apply_facets_state_confidence_id_trust():
    low_weak = _book(state=BookState.NEEDS_REVIEW, identity_confidence=20.0,
                     provenance={"authors": "graphing"})
    high_trusted = _book(state=BookState.READY, identity_confidence=90.0,
                         provenance={"authors": "tag"})
    books = [low_weak, high_trusted]
    assert apply_facets(books, {**FACET_DEFAULTS, "confidence": ["low"]}) == [low_weak]
    assert apply_facets(books, {**FACET_DEFAULTS, "state": ["ready"]}) == [high_trusted]
    assert apply_facets(books, {**FACET_DEFAULTS, "id_trust": ["graphing"]}) == [low_weak]
    assert apply_facets(books, {**FACET_DEFAULTS, "id_trust": ["tag"]}) == [high_trusted]
    # A whole-group selection reproduces the old coarse "weak" behaviour.
    assert apply_facets(
        books, {**FACET_DEFAULTS, "id_trust": ["directory", "filename", "graphing"]}
    ) == [low_weak]


def test_apply_facets_missing():
    no_cover = _book(cover_path=None, cover_url=None, series=[SeriesRef(name="S")],
                     asin="A", narrators=["N"], publish_year=2020)
    has_cover = _book(cover_path=Path("/c.jpg"), series=[SeriesRef(name="S")],
                      asin="A", narrators=["N"], publish_year=2020)
    assert apply_facets([no_cover, has_cover], {**FACET_DEFAULTS, "missing": ["cover"]}) == [no_cover]


def test_has_blocking_error():
    from colophon.core.triage import has_blocking_error
    empty = Finding(code=FindingCode.EMPTY_AUDIO, severity=FindingSeverity.ERROR, detail="corrupt")
    mixed = Finding(code=FindingCode.MIXED_WORKS, severity=FindingSeverity.ERROR, detail="x")
    assert has_blocking_error(_book(findings=[empty]))   # corrupt/unreadable audio
    assert has_blocking_error(_book(missing=True))        # folder gone from disk
    # A structural ERROR that IS fixable in-app (split the folder) is not blocking.
    assert not has_blocking_error(_book(findings=[mixed]))
    assert not has_blocking_error(_book())
    # Blocking findings are not acknowledgeable — acknowledging must not clear the block.
    assert has_blocking_error(
        _book(findings=[empty], acknowledged_findings=[FindingCode.EMPTY_AUDIO])
    )


def test_blocking_reason():
    from colophon.core.triage import blocking_reason
    empty = Finding(code=FindingCode.EMPTY_AUDIO, severity=FindingSeverity.ERROR, detail="corrupt")
    assert blocking_reason(_book()) is None
    assert "missing" in blocking_reason(_book(missing=True)).lower()
    assert blocking_reason(_book(findings=[empty])) == "corrupt"
    # Missing takes precedence over a corrupt-audio finding.
    assert "missing" in blocking_reason(_book(missing=True, findings=[empty])).lower()


def test_sort_books():
    a = _book(identity_confidence=20.0, title="B")
    b = _book(identity_confidence=80.0, title="A")
    assert sort_books([a, b], "conf_asc") == [a, b]
    assert sort_books([a, b], "conf_desc") == [b, a]
    assert sort_books([a, b], "title") == [b, a]
    assert sort_books([a, b], "none") == [a, b]   # unknown/none key -> unchanged order


def test_is_ready_to_persist():
    from colophon.core.triage import is_ready_to_persist
    assert is_ready_to_persist(_book(state=BookState.READY))
    assert is_ready_to_persist(_book(state=BookState.ORGANIZED))
    assert is_ready_to_persist(_book(state=BookState.ENCODED))
    assert is_ready_to_persist(_book(state=BookState.IDENTIFIED, manually_confirmed=True))
    assert not is_ready_to_persist(_book(state=BookState.IDENTIFIED))
    assert not is_ready_to_persist(_book(state=BookState.NEEDS_REVIEW))
    assert not is_ready_to_persist(_book(state=BookState.DETECTED))


def test_a_confirmed_folder_author_is_not_weak():
    from colophon.core.triage import has_weak_identity, weak_identity_reason
    b = _book(provenance={"authors": "confirmed_folder"})
    assert not has_weak_identity(b)
    assert weak_identity_reason(b) is None
