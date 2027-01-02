from pathlib import Path

import pytest

from colophon.core.models import BookUnit, SourceFile
from colophon.services.encode import EncodeResult, encode_book, length_matches


def _book_from(paths_durations: list[tuple[Path, float]]) -> BookUnit:
    b = BookUnit.new(source_folder=paths_durations[0][0].parent)
    b.title = "Test Book"
    b.source_files = [
        SourceFile(path=p, size=p.stat().st_size, duration_seconds=d, ext=p.suffix.lstrip("."))
        for p, d in paths_durations
    ]
    return b


def test_encode_book_produces_verified_m4b(make_audio, tmp_path):
    a = make_audio("01.mp3", seconds=1)
    b = make_audio("02.mp3", seconds=1)
    book = _book_from([(a, 1.0), (b, 1.0)])
    out = tmp_path / "out" / "book.m4b"

    result = encode_book(book, out, bitrate="64k")

    assert isinstance(result, EncodeResult)
    assert result.verified is True
    assert result.output_path == out and out.exists()
    assert result.deleted_sources is False  # delete not requested
    assert a.exists() and b.exists()        # originals untouched


def test_encode_book_deletes_sources_only_when_confirmed(make_audio, tmp_path):
    a = make_audio("01.mp3", seconds=1)
    book = _book_from([(a, 1.0)])
    out = tmp_path / "single.m4b"

    result = encode_book(book, out, bitrate="64k", delete_sources=True, confirm_delete=True)

    assert result.verified is True
    assert result.deleted_sources is True
    assert not a.exists()  # deleted after verified success


def test_encode_book_keeps_sources_when_not_confirmed(make_audio, tmp_path):
    a = make_audio("01.mp3", seconds=1)
    book = _book_from([(a, 1.0)])
    out = tmp_path / "single.m4b"
    # delete requested but not confirmed -> must NOT delete
    result = encode_book(book, out, bitrate="64k", delete_sources=True, confirm_delete=False)
    assert result.deleted_sources is False
    assert a.exists()


def test_encode_book_with_no_sources_returns_unverified(tmp_path):
    book = BookUnit.new(source_folder=tmp_path)
    result = encode_book(book, tmp_path / "x.m4b", bitrate="64k")
    assert result.verified is False
    assert result.error is not None


def test_encode_book_unverified_when_duration_mismatch(make_audio, tmp_path):
    a = make_audio("real.mp3", seconds=1)
    book = _book_from([(a, 1.0)])
    # Lie about the duration so expected (~100s) diverges wildly from the real (~1s).
    book.source_files[0].duration_seconds = 100.0
    out = tmp_path / "out" / "mismatch.m4b"

    result = encode_book(book, out, bitrate="64k")

    assert result.verified is False
    assert result.error is not None
    assert not out.exists()  # bad artifact cleaned up


def test_encode_book_remuxes_single_aac(make_audio, tmp_path):
    a = make_audio("solo.m4a", seconds=1)  # codec aac
    book = _book_from([(a, 1.0)])
    out = tmp_path / "out" / "solo.m4b"

    result = encode_book(book, out, bitrate="64k")

    assert result.verified is True
    assert out.exists()


def test_encode_book_produces_untagged_output(make_audio, tmp_path):
    from colophon.adapters.tags import read_embedded_tags

    a = make_audio("a.mp3", seconds=2)
    book = _book_from([(a, 2.0)])
    book.title = "Tagged Title"
    book.authors = ["An Author"]
    out = tmp_path / "out.m4b"

    result = encode_book(book, out, bitrate="64k")

    assert result.verified and result.output_path == out
    assert read_embedded_tags(out).title != "Tagged Title"


def test_encode_book_reports_progress(make_audio, tmp_path):
    a = make_audio("01.mp3", seconds=2)
    b = make_audio("02.mp3", seconds=2)
    book = _book_from([(a, 2.0), (b, 2.0)])
    out = tmp_path / "out" / "book.m4b"
    fracs: list[float] = []

    result = encode_book(book, out, bitrate="64k", progress=fracs.append)

    assert result.verified is True
    assert fracs, "expected progress callbacks during the encode"
    assert all(0.0 <= f <= 1.0 for f in fracs)


@pytest.mark.parametrize("files,expected_s,actual_s,ok", [
    (1, 149_400.0, 149_399.0, True),
    (100, 149_400.0, 149_396.0, True),      # normal drift, about 0.04 s lost per joined file
    (100, 149_400.0, 149_100.0, False),     # a five minute chapter missing from 41h 30m
    (30, 36_000.0, 35_100.0, False),        # 2.5% short, which used to pass
    (1, 60.0, 70.0, False),
])
def test_length_check_allows_joining_drift_but_not_a_missing_chapter(files, expected_s, actual_s, ok):
    assert length_matches(expected_s, actual_s, files=files) is ok


def test_a_short_encode_keeps_the_originals(make_audio, tmp_path, monkeypatch):
    srcs = [make_audio(tmp_path / "src" / f"{n}.mp3", seconds=1.0) for n in range(2)]
    book = _book_from([(s, 300.0) for s in srcs])
    # 600 s expected, 580 s encoded: 3.3% short.
    monkeypatch.setattr("colophon.services.encode.probe_duration_seconds", lambda p: 580.0)
    out = tmp_path / "out" / "b.m4b"
    r = encode_book(book, out, bitrate="64k", delete_sources=True, confirm_delete=True)
    assert not r.verified and not r.deleted_sources
    assert all(s.exists() for s in srcs) and not out.exists()


def test_a_source_with_no_readable_length_stops_the_encode(make_audio, tmp_path):
    good = make_audio(tmp_path / "src" / "01.mp3", seconds=1.0)
    bad = make_audio(tmp_path / "src" / "02.mp3", seconds=1.0)
    book = _book_from([(good, 1.0), (bad, 0.0)])
    r = encode_book(book, tmp_path / "out" / "b.m4b", bitrate="64k", delete_sources=True, confirm_delete=True)
    assert not r.verified and "02.mp3" in (r.error or "")
    assert good.exists() and bad.exists()
