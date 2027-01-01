from pathlib import Path

from colophon.core.confidence import score_identification
from colophon.core.models import BookUnit
from colophon.core.sources import SourceResult


def _book(**kw) -> BookUnit:
    b = BookUnit.new(source_folder=Path("/ingest/x"))
    for k, v in kw.items():
        setattr(b, k, v)
    return b


def test_asin_exact_match_scores_near_certain():
    book = _book(title="Dune", authors=["Frank Herbert"], asin="B002V1A0WE")
    results = [SourceResult(provider="audnexus", title="Dune", authors=["Frank Herbert"], asin="B002V1A0WE")]
    outcome = score_identification(book, results)
    assert outcome.confidence >= 90
    assert any(s.name == "asin_exact_match" for s in outcome.signals)
    assert outcome.best is not None and outcome.best.asin == "B002V1A0WE"


def test_isbn_exact_match_fires_on_isbn10_vs_isbn13():
    # book carries an ISBN-10, the source result its equivalent ISBN-13.
    book = _book(title="Compilers", authors=["Aho"], isbn="0306406152")
    results = [SourceResult(provider="openlibrary", title="Compilers", authors=["Aho"], isbn="9780306406157")]
    outcome = score_identification(book, results)
    assert any(s.name == "isbn_exact_match" and s.points == 60 for s in outcome.signals)


def test_no_isbn_signal_when_absent_or_different():
    book = _book(title="Compilers", authors=["Aho"], isbn="0306406152")
    none_results = [SourceResult(provider="openlibrary", title="Compilers", authors=["Aho"])]
    diff_results = [SourceResult(provider="openlibrary", title="Compilers", authors=["Aho"], isbn="9780134685991")]
    assert not any(s.name == "isbn_exact_match" for s in score_identification(book, none_results).signals)
    assert not any(s.name == "isbn_exact_match" for s in score_identification(book, diff_results).signals)


def test_cross_source_agreement_without_asin_is_high_not_certain():
    book = _book(title="Dune", authors=["Frank Herbert"])
    results = [
        SourceResult(provider="openlibrary", title="Dune", authors=["Frank Herbert"]),
        SourceResult(provider="audnexus", title="Dune", authors=["Frank Herbert"]),
    ]
    outcome = score_identification(book, results)
    assert 50 <= outcome.confidence < 90
    assert any(s.name == "cross_source_agreement" for s in outcome.signals)


def test_no_results_is_zero_confidence():
    outcome = score_identification(_book(title="Mystery"), [])
    assert outcome.confidence == 0.0
    assert outcome.best is None


def test_disagreement_keeps_confidence_low():
    book = _book(title="The Way of Kings", authors=["Brandon Sanderson"])
    results = [SourceResult(provider="openlibrary", title="A Totally Different Book", authors=["Nobody"])]
    outcome = score_identification(book, results)
    assert outcome.confidence < 50


def test_asin_match_but_wrong_metadata_stays_mid_band():
    book = _book(title="Right Book", authors=["Right Author"], asin="B0MATCH")
    results = [SourceResult(provider="audnexus", title="Completely Different", authors=["Nobody"], asin="B0MATCH")]
    outcome = score_identification(book, results)
    # 15 (embedded_core) + 60 (asin) - 25 (disagreement) == 50.0
    assert outcome.confidence == 50.0
    assert any(s.name == "asin_exact_match" for s in outcome.signals)
    assert any(s.name == "disagreement_penalty" for s in outcome.signals)


def test_ranked_results_best_first():
    book = _book(title="Dune", authors=["Frank Herbert"])
    weak = SourceResult(provider="googlebooks", title="Dune Encyclopedia", authors=["Other"])
    strong = SourceResult(provider="audnexus", title="Dune", authors=["Frank Herbert"])
    outcome = score_identification(book, [weak, strong])
    assert outcome.ranked[0] is strong


def test_multiple_results_same_provider_not_counted_as_cross_source():
    book = _book(title="Hitchhikers Guide", authors=["Douglas Adams"])
    # two OpenLibrary editions both match well -> still ONE provider
    results = [
        SourceResult(provider="openlibrary", title="Hitchhikers Guide", authors=["Douglas Adams"]),
        SourceResult(provider="openlibrary", title="Hitchhikers Guide to the Galaxy", authors=["Douglas Adams"]),
    ]
    outcome = score_identification(book, results)
    assert not any(s.name == "cross_source_agreement" for s in outcome.signals)
    assert any(s.name == "single_source_match" for s in outcome.signals)


def test_distinct_providers_still_count_as_cross_source():
    book = _book(title="Dune", authors=["Frank Herbert"])
    results = [
        SourceResult(provider="openlibrary", title="Dune", authors=["Frank Herbert"]),
        SourceResult(provider="audnexus", title="Dune", authors=["Frank Herbert"]),
    ]
    outcome = score_identification(book, results)
    assert any(s.name == "cross_source_agreement" for s in outcome.signals)


def test_embedded_core_awarded_when_no_external_results():
    book = _book(title="Starship Titanic", authors=["Terry Jones"])
    outcome = score_identification(book, [])
    assert outcome.confidence == 15.0
    assert any(s.name == "embedded_core" for s in outcome.signals)
    assert outcome.best is None


def test_strong_two_source_agreement_reaches_review_threshold():
    book = _book(title="Dune", authors=["Frank Herbert"])  # no ASIN
    results = [
        SourceResult(provider="openlibrary", title="Dune", authors=["Frank Herbert"]),
        SourceResult(provider="audnexus", title="Dune", authors=["Frank Herbert"]),
    ]
    outcome = score_identification(book, results)
    assert outcome.confidence >= 75  # 15 embedded + 60 cross-source (no ASIN needed)


def test_perfect_cross_source_scores_full_sixty_points():
    book = _book(title="Dune", authors=["Frank Herbert"])
    results = [
        SourceResult(provider="openlibrary", title="Dune", authors=["Frank Herbert"]),
        SourceResult(provider="audnexus", title="Dune", authors=["Frank Herbert"]),
    ]
    sig = next(s for s in score_identification(book, results).signals if s.name == "cross_source_agreement")
    assert sig.points == 60  # round(60 * 1.0) -> scaling formula


def _book_with_duration(tmp_path, ms):
    from colophon.core.models import BookUnit, SourceFile
    b = BookUnit.new(source_folder=tmp_path / "x")
    b.title = "Dune"
    b.authors = ["Frank Herbert"]
    if ms:
        b.source_files = [SourceFile(path=tmp_path / "a.mp3", size=0, duration_seconds=ms / 1000, ext="mp3")]
    return b


def test_runtime_match_bonus(tmp_path):
    from colophon.core.confidence import score_identification
    from colophon.core.sources import SourceResult
    b = _book_with_duration(tmp_path, 8_000_000)
    r = SourceResult(provider="audnexus", title="Dune", authors=["Frank Herbert"], runtime_ms=8_100_000)
    out = score_identification(b, [r])
    assert any(s.name == "runtime_match" for s in out.signals)


def test_runtime_mismatch_penalty(tmp_path):
    from colophon.core.confidence import score_identification
    from colophon.core.sources import SourceResult
    b = _book_with_duration(tmp_path, 8_000_000)
    r = SourceResult(provider="audnexus", title="Dune", authors=["Frank Herbert"], runtime_ms=4_000_000)
    out = score_identification(b, [r])
    assert any(s.name == "runtime_mismatch" for s in out.signals)


def test_no_runtime_signal_without_book_duration(tmp_path):
    from colophon.core.confidence import score_identification
    from colophon.core.sources import SourceResult
    b = _book_with_duration(tmp_path, 0)
    r = SourceResult(provider="audnexus", title="Dune", authors=["Frank Herbert"], runtime_ms=8_000_000)
    out = score_identification(b, [r])
    assert not any(s.name.startswith("runtime_") for s in out.signals)


def test_runtime_breaks_ranking_tie(tmp_path):
    from colophon.core.confidence import score_identification
    from colophon.core.sources import SourceResult
    b = _book_with_duration(tmp_path, 8_000_000)
    far = SourceResult(provider="a", title="Dune", authors=["Frank Herbert"], runtime_ms=4_000_000)
    near = SourceResult(provider="b", title="Dune", authors=["Frank Herbert"], runtime_ms=8_050_000)
    out = score_identification(b, [far, near])
    assert out.best is near


def test_close_runtime_outranks_slightly_worse_title(tmp_path):
    from colophon.core.confidence import score_identification
    from colophon.core.sources import SourceResult
    b = _book_with_duration(tmp_path, 8_000_000)  # book "Dune" / Frank Herbert
    # An exact-title candidate whose runtime is grossly wrong (abridged) should lose to a
    # slightly-worse-title candidate whose runtime matches the audio — duration is a real ranking
    # factor now, not just a tie-breaker for identical titles.
    exact_abridged = SourceResult(provider="a", title="Dune", authors=["Frank Herbert"], runtime_ms=3_000_000)
    close_full = SourceResult(provider="b", title="Dunes", authors=["Frank Herbert"], runtime_ms=8_000_000)
    out = score_identification(b, [exact_abridged, close_full])
    assert out.ranked[0] is close_full


def test_sort_by_runtime_closeness_orders_closest_first(tmp_path):
    from colophon.core.confidence import sort_by_runtime_closeness
    from colophon.core.sources import SourceResult
    b = _book_with_duration(tmp_path, 8_000_000)
    far = SourceResult(provider="audnexus", title="A", runtime_ms=4_000_000)
    mid = SourceResult(provider="audnexus", title="B", runtime_ms=6_500_000)
    near = SourceResult(provider="audnexus", title="C", runtime_ms=8_100_000)
    assert sort_by_runtime_closeness(b, [far, mid, near]) == [near, mid, far]


def test_sort_by_runtime_closeness_puts_runtimeless_last(tmp_path):
    from colophon.core.confidence import sort_by_runtime_closeness
    from colophon.core.sources import SourceResult
    b = _book_with_duration(tmp_path, 8_000_000)
    no_rt = SourceResult(provider="openlibrary", title="A")
    with_rt = SourceResult(provider="audnexus", title="B", runtime_ms=8_000_000)
    assert sort_by_runtime_closeness(b, [no_rt, with_rt]) == [with_rt, no_rt]


def test_sort_by_runtime_closeness_noop_without_book_duration(tmp_path):
    from colophon.core.confidence import sort_by_runtime_closeness
    from colophon.core.sources import SourceResult
    b = _book_with_duration(tmp_path, 0)
    a = SourceResult(provider="audnexus", title="A", runtime_ms=4_000_000)
    c = SourceResult(provider="audnexus", title="C", runtime_ms=8_000_000)
    assert sort_by_runtime_closeness(b, [a, c]) == [a, c]  # order preserved


def test_runtime_does_not_override_a_much_better_title(tmp_path):
    from colophon.core.confidence import score_identification
    from colophon.core.sources import SourceResult
    b = _book_with_duration(tmp_path, 8_000_000)
    # A perfect runtime on a clearly-wrong title must not beat the right title with a slightly-off
    # runtime — the duration bonus is bounded so it only reorders near-ties.
    right = SourceResult(provider="a", title="Dune", authors=["Frank Herbert"], runtime_ms=8_800_000)
    wrong = SourceResult(provider="b", title="Dune Messiah", authors=["Frank Herbert"], runtime_ms=8_000_000)
    out = score_identification(b, [right, wrong])
    assert out.ranked[0] is right


def test_abridged_mismatch_penalty(tmp_path):
    from colophon.core.confidence import score_identification
    from colophon.core.sources import SourceResult
    b = _book_with_duration(tmp_path, 0)
    b.abridged = False
    r = SourceResult(provider="a", title="Dune", authors=["Frank Herbert"], abridged=True)
    out = score_identification(b, [r])
    assert any(s.name == "format_mismatch" for s in out.signals)


def _auth_book():
    b = BookUnit.new(source_folder=__import__("pathlib").Path("/x"))
    b.title = "The Way of Kings"
    b.authors = ["Brandon Sanderson"]
    return b


def _auth_res(provider, title="The Way of Kings", authors=("Brandon Sanderson",)):
    return SourceResult(provider=provider, title=title, authors=list(authors))


def test_authority_picks_best_among_comparable_strong_matches():
    out = score_identification(_auth_book(), [_auth_res("hardcover"), _auth_res("audnexus")],
                               authority={"audnexus": 0, "hardcover": 1})
    assert out.best.provider == "audnexus"


def test_clearly_stronger_low_authority_match_still_wins():
    book = _auth_book()
    strong = _auth_res("hardcover")
    weak = _auth_res("audnexus", title="Totally Different Book", authors=("Someone Else",))
    out = score_identification(book, [weak, strong], authority={"audnexus": 0, "hardcover": 1})
    assert out.best.provider == "hardcover"


def test_authority_bonus_only_on_strong_best_and_is_a_signal():
    out = score_identification(_auth_book(), [_auth_res("audnexus")], authority={"audnexus": 0})
    names = {s.name: s.points for s in out.signals}
    assert names.get("source_authority") == 10


def test_no_authority_bonus_when_best_is_weak():
    book = _auth_book()
    weak = _auth_res("audnexus", title="Nope", authors=("X",))
    out = score_identification(book, [weak], authority={"audnexus": 0})
    assert all(s.name != "source_authority" for s in out.signals)


def test_authority_none_is_unchanged_behavior():
    out = score_identification(_auth_book(), [_auth_res("audnexus"), _auth_res("hardcover")])
    assert all(s.name != "source_authority" for s in out.signals)


def test_messy_title_with_author_agrees_after_cleaning():
    # A correct author but a noisy stored title must still reach agreement against
    # the matching candidate once the title is cleaned for scoring.
    book = _book(title="1982 - The Gunslinger (DT1 - original edition)", authors=["Stephen King"])
    results = [SourceResult(provider="audnexus", title="The Gunslinger", authors=["Stephen King"])]
    outcome = score_identification(book, results)
    assert any(
        s.name in ("single_source_match", "cross_source_agreement") for s in outcome.signals
    )
    assert outcome.best is not None and outcome.best.title == "The Gunslinger"


def test_authorless_consensus_infers_author_and_surfaces_review():
    book = _book(title="1982 - The Gunslinger (DT1 - original edition)")  # no authors
    results = [
        SourceResult(provider="audnexus", title="The Gunslinger", authors=["Stephen King"]),
        SourceResult(provider="openlibrary", title="The Gunslinger", authors=["Stephen King"]),
        SourceResult(provider="googlebooks", title="The Gunslinger", authors=["Sarah Lamb"]),
    ]
    outcome = score_identification(book, results)
    assert outcome.author_inferred is True
    assert any(s.name == "cross_source_author_consensus" for s in outcome.signals)
    assert outcome.best is not None and outcome.best.authors == ["Stephen King"]
    assert outcome.confidence < 75


def test_authorless_consensus_tie_yields_no_inference():
    book = _book(title="The Gunslinger")
    results = [
        SourceResult(provider="audnexus", title="The Gunslinger", authors=["Stephen King"]),
        SourceResult(provider="openlibrary", title="The Gunslinger", authors=["Stephen King"]),
        SourceResult(provider="googlebooks", title="The Gunslinger", authors=["Sarah Lamb"]),
        SourceResult(provider="hardcover", title="The Gunslinger", authors=["Sarah Lamb"]),
    ]
    outcome = score_identification(book, results)
    assert outcome.author_inferred is False
    assert not any(s.name == "cross_source_author_consensus" for s in outcome.signals)


def test_authorless_single_source_no_inference():
    book = _book(title="The Gunslinger")
    results = [SourceResult(provider="audnexus", title="The Gunslinger", authors=["Stephen King"])]
    assert score_identification(book, results).author_inferred is False


def test_book_with_author_is_not_inferred():
    book = _book(title="The Gunslinger", authors=["Stephen King"])
    results = [
        SourceResult(provider="audnexus", title="The Gunslinger", authors=["Stephen King"]),
        SourceResult(provider="openlibrary", title="The Gunslinger", authors=["Stephen King"]),
    ]
    assert score_identification(book, results).author_inferred is False


def _two_providers(title, author):
    return [SourceResult(provider=p, title=title, authors=[author]) for p in ("audnexus", "openlibrary")]


_AUTH = {"audnexus": 0, "openlibrary": 1}


def test_authority_never_prefers_another_volume_over_the_right_one():
    book = _book(title="The Expanse Book 1", authors=["James S. A. Corey"])
    right = SourceResult(provider="openlibrary", title="The Expanse Book 1", authors=["James S. A. Corey"])
    wrong = SourceResult(provider="audnexus", title="The Expanse Book 2", authors=["James S. A. Corey"])
    assert score_identification(book, [wrong, right], authority=_AUTH).best is right


def test_agreeing_sources_on_another_volume_stay_below_the_review_threshold():
    book = _book(title="What If?", authors=["Randall Munroe"])
    out = score_identification(book, _two_providers("What If? 2", "Randall Munroe"), authority=_AUTH)
    assert out.confidence < 75


def test_reordered_title_and_author_reach_the_review_threshold():
    book = _book(title="Stand, The", authors=["King, Stephen"])
    out = score_identification(book, _two_providers("The Stand", "Stephen King"), authority=_AUTH)
    assert out.confidence >= 75


def test_subtitle_field_is_compared_with_a_subtitle_in_the_title():
    book = _book(title="Sapiens: A Brief History of Humankind", authors=["Yuval Noah Harari"])
    results = [
        SourceResult(provider=p, title="Sapiens", subtitle="A Brief History of Humankind",
                     authors=["Yuval Noah Harari"])
        for p in ("audnexus", "openlibrary")
    ]
    assert score_identification(book, results, authority=_AUTH).confidence >= 75


def test_author_consensus_unites_spellings_of_one_author():
    book = _book(title="The Stand", authors=[])
    out = score_identification(book, [
        SourceResult(provider="audnexus", title="The Stand", authors=["Stephen King"]),
        SourceResult(provider="openlibrary", title="Stand, The", authors=["King, Stephen"]),
    ])
    assert out.author_inferred
