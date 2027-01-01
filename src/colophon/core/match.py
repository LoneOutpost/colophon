"""Fuzzy string matching used by the confidence engine."""

from __future__ import annotations

import re
from difflib import SequenceMatcher
from itertools import pairwise

from colophon.core.normalize import canonical_words, normalize_key


def _norm(value: str | None) -> str:
    return (value or "").strip().lower()


def ratio(a: str | None, b: str | None) -> float:
    """Similarity in [0, 1]; 0 if either side is empty.

    Token-aware: the max of a character sequence ratio (robust to typos) and a
    token Jaccard overlap (robust to word reordering and minor word changes).
    """
    na, nb = _norm(a), _norm(b)
    if not na or not nb:
        return 0.0
    seq = SequenceMatcher(None, na, nb).ratio()
    ta, tb = set(na.split()), set(nb.split())
    token = len(ta & tb) / len(ta | tb) if (ta and tb) else 0.0
    return max(seq, token)


def _best_author_ratio(a_authors: list[str], b_authors: list[str]) -> float:
    if not a_authors or not b_authors:
        return 0.0
    return max(ratio(normalize_key(a), normalize_key(b)) for a in a_authors for b in b_authors)


# A leading publication-year prefix: 4 digits + a dash separator. A colon is deliberately
# excluded: a leading number before a colon is subtitle punctuation ("2001: A Space Odyssey"),
# not a year convention (which uses a dash or space).
_YEAR_PREFIX_RE = re.compile(r"^\s*\(?\d{4}\)?\s*[-\u2013\u2014]\s*")
_FORMAT_KEYWORDS = (
    r"edition|unabridged|abridged|dramati[sz]ed|version|"
    r"remaster(?:ed)?|deluxe|complete|movie tie-in|audiobook"
)
_FORMAT_PAREN_RE = re.compile(
    r"\s*[(\[][^)\]]*\b(?:" + _FORMAT_KEYWORDS + r")\b[^)\]]*[)\]]", re.IGNORECASE
)
# A genre qualifier in a parenthetical (e.g. "(Nonfiction)" left in a title after a
# "(Nonfiction - read by X)" folder name is parsed) is folder noise, not part of the title.
_GENRE_KEYWORDS = r"non-?fiction|fiction"
_GENRE_PAREN_RE = re.compile(
    r"\s*[(\[][^)\]]*\b(?:" + _GENRE_KEYWORDS + r")\b[^)\]]*[)\]]", re.IGNORECASE
)
_TRAILING_FORMAT_RE = re.compile(r"\s*[-\u2013\u2014:]?\s*\b(?:unabridged|abridged)\b\s*$", re.IGNORECASE)
_TITLE_WS_RE = re.compile(r"\s+")


def clean_match_title(title: str | None, *, strip_year: bool = True) -> str:
    """Strip query/score noise from a title: a leading year+separator (only when `strip_year`),
    any parenthetical/bracket carrying an edition/format or genre (non/fiction) keyword, and trailing
    standalone format words. Non-keyword parentheticals (e.g. a series tag) are kept. Returns the
    original title when
    cleaning would empty it, and "" for a falsy title.

    `strip_year` defaults True for the match-query/scoring path, where dropping a leading year
    sharpens the query. Callers that mutate a *stored* title pass `strip_year=False`: a leading
    4-digit number and a dash is ambiguous (a publication-year prefix like "1982 - The Gunslinger"
    vs. a title that genuinely opens with a number), so the persisted title never risks that
    destructive guess."""
    if not title:
        return ""
    cleaned = _YEAR_PREFIX_RE.sub("", title) if strip_year else title
    cleaned = _FORMAT_PAREN_RE.sub("", cleaned)
    cleaned = _GENRE_PAREN_RE.sub("", cleaned)
    cleaned = _TRAILING_FORMAT_RE.sub("", cleaned)
    cleaned = _TITLE_WS_RE.sub(" ", cleaned).strip()
    return cleaned or title


_ARTICLES = frozenset({"the", "a", "an"})
# A catalog-style inverted article: "Stand, The", also before a subtitle ("Stand, The: Uncut").
_INVERTED_ARTICLE_RE = re.compile(r",\s*(?:the|an|a)\s*(?=:|$)", re.IGNORECASE)
# A subtitle that only names the kind of book, so its absence on one side says nothing.
_GENERIC_SUBTITLE_RE = re.compile(
    r"(?:\s*:\s*|\s+[-\u2013\u2014]\s+|\s*\()an?\s+"
    r"(?:novel|novella|memoir|thriller|mystery|short story|love story)\)?\s*$",
    re.IGNORECASE,
)
_VOLUME_MARKERS = frozenset({"book", "bk", "volume", "vol", "part", "pt"})
# Spelled-out and roman volume numbers, read as numbers only directly after a volume marker:
# elsewhere they are ordinary title words ("Seven Days", "I, Claudius").
_NUMBER_WORDS = {
    word: number
    for names in (
        "one two three four five six seven eight nine ten eleven twelve",
        "i ii iii iv v vi vii viii ix x xi xii",
    )
    for number, word in enumerate(names.split(), start=1)
}
# Ceiling for two titles naming different volumes. With a perfect author match the title/author
# blend is then 0.72: clearly under the agreement threshold, whatever else the titles share.
_OTHER_VOLUME_CAP = 0.6


def _title_words(title: str) -> list[str]:
    """`title` as comparable words: no leading/inverted article, volume numbers as plain digits."""
    words = canonical_words(_INVERTED_ARTICLE_RE.sub("", title))
    if len(words) > 1 and words[0] in _ARTICLES:
        words = words[1:]
    return [
        str(_NUMBER_WORDS.get(word, word)) if i and words[i - 1] in _VOLUME_MARKERS
        else str(int(word)) if word.isdecimal()
        else word
        for i, word in enumerate(words)
    ]


def title_key(title: str | None) -> str:
    """`title` reduced to what identifies the book, for finding equal titles. Equal keys are the
    titles `title_similarity` scores 1.0. Empty when there is nothing to compare."""
    return " ".join(_title_words(_GENERIC_SUBTITLE_RE.sub("", title or "") or title or ""))


def _volume(title: str) -> int | None:
    """The volume a title names: a marked number anywhere ("Book 2"), else a number closing the main
    title or the whole title ("What If? 2"). A title that is only a number ("1984") names none."""
    words = _title_words(title)
    for marker, number in pairwise(words):
        if marker in _VOLUME_MARKERS and number.isdecimal():
            return int(number)
    for part in (_title_words(title.partition(":")[0]), words):
        if len(part) > 1 and part[-1].isdecimal():
            return int(part[-1])
    return None


def title_similarity(a: str | None, b: str | None) -> float:
    """Similarity of two book titles in [0, 1]; 0 if either side is empty.

    Spelling differences that do not change which book is meant (case, punctuation, diacritics, a
    leading or inverted article, a generic subtitle) are ignored. Different volume numbers cap the
    score, because one digit is a tiny textual difference but a different book. An unnumbered title
    is read as volume 1. A specific subtitle on one side only is NOT ignored: "Mistborn" alone does
    not say which Mistborn book it is."""
    a, b = (_GENERIC_SUBTITLE_RE.sub("", t or "") or t for t in (a, b))
    if not a or not b:
        return 0.0
    key_a, key_b = " ".join(_title_words(a)), " ".join(_title_words(b))
    if not key_a or not key_b:
        return ratio(a, b)   # symbols only: nothing left to normalize, compare as written
    score = ratio(key_a, key_b)
    if score < 1.0 and (_volume(a) or 1) != (_volume(b) or 1):
        return min(score, _OTHER_VOLUME_CAP)
    return score


def title_author_score(
    title_a: str | None,
    authors_a: list[str],
    title_b: str | None,
    authors_b: list[str],
) -> float:
    """Weighted blend: title 70%, best author-pair 30%."""
    return 0.7 * title_similarity(title_a, title_b) + 0.3 * _best_author_ratio(authors_a, authors_b)
