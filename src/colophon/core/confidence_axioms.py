"""Scoring axioms: the axiom family that quantifies the QUALITY of identified metadata.

The shape/provenance family in `node_classify` decides what a piece of metadata IS and where it came
from. This family asks how good what we found actually is, and it shares that family's shape
deliberately: a uniform signature, weights as named constants, a human-readable reason on every
contribution, and one registry listing the active set.

An axiom returns `Support` (weight toward an identity axis) or `Cap` (permission to exceed the local
ceiling). An axiom with no applicable evidence returns `[]`, which is also why the score sharpens as
the pipeline fills the graph in without needing a per-phase code path.
"""

from __future__ import annotations

from dataclasses import dataclass

from colophon.core.ballot import tally
from colophon.core.metadata_quality import author_junk, is_junk_title, is_title_shaped_author
from colophon.core.models import BookUnit, ConfidenceSignal, EmbeddedTags, Provenance
from colophon.core.normalize import canonical_words, normalize_key
from colophon.core.people import split_people

# --- Tunable constants. Everything the scoring can be re-composed with lives in this block. ---

W_MANUAL = 1.00          # the user said so
W_MATCH = 0.85           # an external source: independent of local labelling, still fallible
W_FOLDER = 0.75          # most visible, most consistent in bulk dumps
W_FILENAME = 0.65        # visible, noisier than folders
W_TAG_BASE = 0.30        # a bare tag: present, barely evidenced
W_TAG_COMPLETE = 0.45    # added at full tag completeness, so a rich tag reaches folder-level trust
# A graph-resolved value and a folder-name guess are the SAME evidence — the directory structure —
# resolved with different precision. The graph's advantage is picking the RIGHT ancestor, not being a
# stronger source, so they carry the same weight. Weighting them differently made a book's score
# depend on how completely the graph happened to be derived: a scoped re-derive scored 68 where a
# whole-root re-derive scored 70, for the same book.
W_GRAPH = W_FOLDER
# What complete local corroboration is worth: the directory structure (W_FOLDER) plus one
# corroborating source (a reasonably complete tag). Two strong independent sources sum to 1.40 and
# therefore exceed it, which is correct — they are more than fully corroborated. Calibrated against a
# real 230-book library: at 1.40 a clean tagless Author/Title library scored 54 and sent every book
# to review, which is its own kind of dishonesty; at 1.20 such a book reaches 62 while an
# uncorroborated weak tag still scores 25.
FULL_SUPPORT = 1.20
DISSENT_PENALTY = 1.0    # how hard a source naming something else counts against the committed value
CONTRADICTION_COST = 0.5  # support removed when the pipeline judged the title contradicted    # how hard a source naming something else counts against the committed value

CEIL_LOCAL = 0.70    # nothing drawn from the library's own labelling can exceed this
CEIL_MATCH = 0.95    # an external source is independent, never infallible
CEIL_MANUAL = 1.00   # the user is the authority

# Author stays dominant, but not so dominant that it alone clears the review threshold: at 0.60 a
# perfect author with a COMPLETELY unevidenced title scored exactly 60, the threshold boundary, so
# books whose stored title was the publisher ("Random House Audio" in a folder named Sphere) read as
# identified. A book needs some evidence for its title to count as identified.
AXIS_AUTHOR = 0.55
AXIS_TITLE = 0.45     # the replacement for max(a, s)
SERIES_BONUS = 0.05  # series adds only; it never subtracts

# Provenance values that name an EXTERNAL source. `Provenance` emits provider names, never the
# string "match" that node_classify's _STRONG_ID_PROV tested for, which is why a matched field used
# to score as a graph inference.
MATCH_PROV = frozenset({
    Provenance.AUDNEXUS.value, Provenance.AUDIBLE.value, Provenance.HARDCOVER.value,
    Provenance.OPENLIBRARY.value, Provenance.GOOGLEBOOKS.value,
})
TAG_PROV = frozenset({Provenance.TAG.value, Provenance.DATAFILE.value})

# The tag fields a deliberate tagger fills in. asin/isbn count once: they are the same claim.
_COMPLETENESS_FIELDS = ("title", "album", "artist", "narrator", "series",
                        "year", "genre", "description")


def tag_completeness(tags: EmbeddedTags | None) -> float:
    """How completely this file is tagged, in [0, 1].

    A file carrying album, artist, narrator, year, a real description and an identifier was tagged
    deliberately by someone who cared; one with a single mangled title field was tagged by a script
    that did not. Same provenance label, very different trustworthiness — which is why tag weight is
    measured here rather than assumed as a constant.
    """
    if tags is None:
        return 0.0
    filled = sum(1 for name in _COMPLETENESS_FIELDS if getattr(tags, name, None) is not None)
    if tags.asin is not None or tags.isbn is not None:
        filled += 1
    return round(filled / (len(_COMPLETENESS_FIELDS) + 1), 4)


def source_weight(prov: str | None, tags: EmbeddedTags | None) -> float:
    """What one source's claim is worth, in [0, 1].

    Filenames and folders outrank tags because they are visible: a wrong folder name gets noticed and
    fixed, a wrong tag stays buried for years.

    A graph-resolved value carries a FLAT weight, deliberately not the classifying node's
    `kind_confidence`. That confidence reflects how much of the tree the classifier had just
    examined, so a scoped re-derive and a whole-root re-derive produce different numbers for the same
    book — scan scope is an artifact, not evidence about the book. What the graph RESOLVED is the
    evidence; how sure the classifier was is its own business.
    """
    if prov in (Provenance.MANUAL.value, Provenance.CONFIRMED_FOLDER.value):
        return W_MANUAL
    if prov in MATCH_PROV:
        return W_MATCH
    if prov == Provenance.DIRECTORY.value:
        return W_FOLDER
    if prov == Provenance.FILENAME.value:
        return W_FILENAME
    if prov in TAG_PROV:
        return round(W_TAG_BASE + W_TAG_COMPLETE * tag_completeness(tags), 4)
    if prov == Provenance.GRAPHING.value:
        return W_GRAPH
    return 0.0


def _first_tags(book: BookUnit) -> EmbeddedTags | None:
    return book.source_files[0].tags if book.source_files else None


def _is_usable(axis: str, value: str | None, book: BookUnit) -> bool:
    """A junk value does not get to vote. Excluding it here subsumes the old echo factor: an author
    that echoes the book's title is `is_title_shaped_author`, not a second rule."""
    if not value or not value.strip():
        return False
    if axis == "author":
        return author_junk(value) == 0.0 and not is_title_shaped_author(value, book.title)
    if axis == "title":
        return not is_junk_title(value)
    return True


_FIELD_FOR_AXIS = {"author": "authors", "title": "title", "series": "series"}
_SOURCE_NAME = {Provenance.DIRECTORY.value: "folder", Provenance.FILENAME.value: "filename",
                Provenance.GRAPHING.value: "graph", Provenance.MANUAL.value: "manual",
                Provenance.CONFIRMED_FOLDER.value: "confirmed folder"}


def _contains_value(name: str, value: str) -> bool:
    """Does this raw folder or filename contain the committed value?

    Matched by word containment, not equality. A library like `Author.-.Series BkNN.-.Title` packs
    three fields into one flat name, so an equality test reads every such folder as a contradiction.
    Containment corroborates without needing to parse an arbitrary naming scheme — which is the
    pipeline's job, already done, and recorded in `provenance`.

    Word-level decisions belong to `canonical_words`: this is the comparison that gives a book credit
    for a folder that carries its title, so an apostrophe difference must not break it.
    """
    words = {w for w in canonical_words(value) if len(w) >= 2 and not w.isdigit()}
    if not words:
        return False
    return words <= {w for w in canonical_words(name) if len(w) >= 2 and not w.isdigit()}


def axis_candidates(book: BookUnit, axis: str) -> list[tuple[str, float, str]]:
    """Every source's claim for one axis, as (value, weight, source_name).

    The committed value's OWN provenance is the first vote: the pipeline already parsed this
    library's naming scheme and recorded which source supplied the value, so re-deriving it here
    would be both redundant and worse. Measured against a real `.-.`-separated library, naive
    re-parsing produced garbage — `folder.parent.name` was the letter-bucket `C` — and scored
    correctly-identified books at zero.

    Folder and filename are two independent votes, not one: they are produced by different acts and
    disagree in informative ways.
    """
    committed = committed_value(book, axis)
    if not committed or not _is_usable(axis, committed, book):
        return []
    tags = _first_tags(book)
    prov = book.provenance.get(_FIELD_FOR_AXIS[axis])
    out: list[tuple[str, float, str]] = []

    def add(value: str | None, source_prov: str, name: str) -> None:
        if not value or not _is_usable(axis, value, book):
            return
        weight = source_weight(source_prov, tags)
        if weight > 0:
            out.append((value.strip(), weight, name))

    if prov:
        add(committed, prov, _SOURCE_NAME.get(prov, prov))
    # No separate vote for `node_value`: when the directory supplied the committed author, the graph
    # saying so too is the SAME evidence — the graph classified that very directory — so counting it
    # again double-counts, and it makes the score depend on whether a given derivation path happened
    # to resolve the node (a scoped re-derive scored 62 where a whole-root scored 70). Provenance
    # already records when the graph itself was the source.
    if tags is not None and prov not in TAG_PROV:
        add({"author": tags.artist, "title": tags.album, "series": tags.series}.get(axis),
            Provenance.TAG.value, "tag")

    # Raw names corroborate by containment. They cannot DISSENT here: without parsing the scheme we
    # cannot know what a folder claims, only whether it carries the committed value. Contradiction is
    # title_corroborate's job, and it already raises METADATA_CONFLICT for it.
    # Check the book's folder AND its parent: an `Author/Title/` layout carries the author one level
    # up, while a flat `Author.-.Series.-.Title` folder carries all three in its own name.
    folder = book.source_folder
    if folder is not None and prov != Provenance.DIRECTORY.value and any(
            _contains_value(name, committed) for name in (folder.name, folder.parent.name)):
        out.append((committed, W_FOLDER, "folder"))
    stem = book.source_files[0].path.stem if book.source_files else None
    if stem and prov != Provenance.FILENAME.value and _contains_value(stem, committed):
        out.append((committed, W_FILENAME, "filename"))
    return out


def _candidate_key(value: str, committed_key: str, axis: str) -> str:
    """The bucket a source's value falls into, given what the book committed to.

    On the author axis a joint credit ("McCaffrey & Scarborough") agrees with a single committed
    author named within it: the source is naming MORE people, not a different person. Restricted to
    the author axis because splitting a title on " and " would invent agreement that is not there.
    """
    if normalize_key(value) == committed_key:
        return committed_key
    if axis == "author" and any(normalize_key(p) == committed_key for p in split_people(value)):
        return committed_key
    return normalize_key(value)


def axis_support(candidates: list[tuple[str, float, str]], committed: str | None,
                 axis: str = "title") -> float:
    """Support for one axis, in [0, 1]: the summed weight of the sources that agree with the value
    the book actually committed to, normalised against what full local corroboration is worth.

    Support is measured against `committed`, not against whichever value happens to win the ballot.
    Confidence answers "how well is THIS identity evidenced", so a book whose folder and filename
    outvote its committed author must score LOW — under a winner-based reading it would score well
    while being wrong, which is the same dishonesty this family exists to remove, one layer down.
    A book with nothing committed on this axis has nothing to support, and scores 0.

    The agreeing weight is summed, never `tally().share`: share reads 1.0 whenever a single source
    votes, because a lone voter trivially agrees with itself, so a share-based model would hand an
    uncorroborated tag full credit.
    """
    if not candidates or not committed or not committed.strip():
        return 0.0
    key = normalize_key(committed)
    result = tally([(_candidate_key(value, key, axis), weight) for value, weight, _name in candidates])
    agreeing = result.totals.get(key, 0.0)
    # A source naming something ELSE is not merely absent support, it is evidence against. Measured
    # on a real library, counting only agreement left books carrying a known METADATA_CONFLICT
    # averaging 70.9 against 77.4 for clean ones — the score barely noticed the problem it was
    # supposed to surface, because enough agreement elsewhere hid the dissent.
    dissenting = sum(w for k, w in result.totals.items() if k != key)
    return round(max(0.0, min(1.0, (agreeing - DISSENT_PENALTY * dissenting) / FULL_SUPPORT)), 4)


# --- The axiom family. Each returns Support (weight toward one axis) or Cap (permission to exceed
# the local ceiling) — never both meanings folded into one number. ---


@dataclass(frozen=True)
class Support:
    """Weight toward one identity axis, with the reason it was granted."""

    axis: str        # "author" | "title" | "series"
    weight: float
    reason: str


@dataclass(frozen=True)
class Cap:
    """Permission to exceed the local ceiling. A ceiling is a constraint, not weight: collapsing it
    into arithmetic is how a flat 0.9 plus a 0.1 bonus used to reach certainty."""

    ceiling: float
    reason: str


@dataclass(frozen=True)
class ScoreCtx:
    """Everything an axiom may read besides the book itself. The caller resolves graph nodes and
    passes their confidences in, so axioms stay pure and testable without building a Graph."""

    # Currently carries nothing. The graph's contribution reaches the score through PROVENANCE —
    # a value the graph supplied is stamped Provenance.GRAPHING and weighted as such — so a separate
    # graph vote would double-count it, and keying on the classifying node's confidence made a book's
    # score depend on how much of the tree a given derivation path happened to walk. Kept as the seam
    # an axiom would read if it ever needs context beyond the book itself.


def committed_value(book: BookUnit, axis: str) -> str | None:
    """The value the book actually holds on this axis — what confidence is being measured about."""
    if axis == "author":
        return book.authors[0] if book.authors else None
    if axis == "series":
        return book.series[0].name if book.series else None
    return book.title


def _support_for(book: BookUnit, axis: str) -> list[Support]:
    committed = committed_value(book, axis)
    if not committed:
        return []
    candidates = axis_candidates(book, axis)
    weight = axis_support(candidates, committed, axis)
    if weight <= 0:
        return []
    key = normalize_key(committed)
    agreeing = sorted({name for value, _w, name in candidates
                       if _candidate_key(value, key, axis) == key})
    return [Support(axis, weight, f"{axis} supported by {', '.join(agreeing)}")]


def cf_author_support(book: BookUnit, ctx: ScoreCtx) -> list[Support | Cap]:
    """The author axis, corroborated across every source that names one."""
    return list(_support_for(book, "author"))


def cf_title_support(book: BookUnit, ctx: ScoreCtx) -> list[Support | Cap]:  # ctx: uniform axiom signature
    """The title axis. Replaces `max(a, s)`: an unevidenced title now costs part of the score
    instead of being ignored whenever the author happened to be strong."""
    return list(_support_for(book, "title"))


def cf_series_support(book: BookUnit, ctx: ScoreCtx) -> list[Support | Cap]:  # ctx: uniform axiom signature
    """The series axis. Adds only — see the engine; a book legitimately without a series must not be
    penalised for a field it should not have."""
    return list(_support_for(book, "series"))


# The fields whose provenance says something about IDENTITY. A provider filling in genres or a
# subtitle has not corroborated who wrote the book or what it is called.
IDENTITY_FIELDS = ("title", "authors", "series")


def matched_identity_fields(book: BookUnit) -> list[str]:
    """The IDENTITY fields an external provider supplied. Measured against a real library, keying on
    ANY matched field handed the raised ceiling to 100 of 167 books whose only match was `genres`,
    `tags` or `subtitle` — peripheral data that says nothing about whether the book is correctly
    identified. That is the same false certainty this family exists to remove, arriving by a side
    door, so only the identity fields count."""
    return [f for f in IDENTITY_FIELDS if book.provenance.get(f) in MATCH_PROV]


def manual_identity_fields(book: BookUnit) -> list[str]:
    """The identity fields the user typed. One is at least as good as a match on that field, so it
    lifts the ceiling as far: correcting a value a match got wrong must not lower the score."""
    return [f for f in IDENTITY_FIELDS if book.provenance.get(f) == Provenance.MANUAL.value]


def identity_ceiling(book: BookUnit) -> float:
    """The most this book's identity score could justify, in [0, 1].

    The same ceiling `score_identity` applies, exposed on its own because the number is not
    meaningful without it: a score is a fraction of what its class of evidence can prove, and 70 out
    of a possible 70 says something completely different from 70 out of 100. A reader comparing the
    bare numbers across classes is comparing different scales. `test_identity_ceiling_matches_the
    _engine` pins the two together.
    """
    if book.manually_confirmed:
        return CEIL_MANUAL
    if matched_identity_fields(book) or manual_identity_fields(book):
        return CEIL_MATCH
    return CEIL_LOCAL


def cf_match_ceiling(book: BookUnit, ctx: ScoreCtx) -> list[Support | Cap]:  # ctx: uniform axiom signature
    """An external source is independent of the library's own labelling, so it lifts the ceiling —
    but never to certainty, because a provider can return the wrong edition.
    """
    matched = matched_identity_fields(book)
    if matched:
        return [Cap(CEIL_MATCH, f"an external source match backs the {', '.join(matched)}")]
    typed = manual_identity_fields(book)
    if typed:
        return [Cap(CEIL_MATCH, f"you entered the {', '.join(typed)}")]
    return []


def cf_manual(book: BookUnit, ctx: ScoreCtx) -> list[Support | Cap]:  # ctx: uniform axiom signature
    """A confirmed book is as settled as anything gets: the user is the authority, so confirmation
    grants full support on both axes AND lifts the ceiling. Granting only the ceiling would give a
    book permission to score 100 with no evidence to get there."""
    if not book.manually_confirmed:
        return []
    return [
        Cap(CEIL_MANUAL, "manually confirmed"),
        Support("author", 1.0, "manually confirmed"),
        Support("title", 1.0, "manually confirmed"),
    ]


def cf_title_contradicted(book: BookUnit, ctx: ScoreCtx) -> list[Support | Cap]:  # ctx: uniform axiom signature
    """A title the pipeline judged CONTRADICTED by its own folder and filenames loses support.

    `title_corroborate` already makes this judgement and stores it on the book, so the score defers to
    it rather than inventing a second contradiction test. It is needed because raw folder and filename
    names corroborate by containment here and cannot dissent: without parsing an arbitrary naming
    scheme we can tell whether a folder CARRIES the committed title, never what it claims instead.
    """
    if book.title_corroboration == "contradict":
        return [Support("title", -CONTRADICTION_COST, "title contradicted by folder/filenames")]
    return []


SCORING_AXIOMS = [
    cf_author_support,
    cf_title_support,
    cf_series_support,
    cf_title_contradicted,
    cf_match_ceiling,
    cf_manual,
]


def _clamped(value: float) -> float:
    """An axis's summed support, held to [0, 1]: a contradiction can subtract, but never below zero."""
    return max(0.0, min(1.0, value))


@dataclass(frozen=True)
class ScoredIdentity:
    score: float
    signals: list[ConfidenceSignal]


def score_identity(book: BookUnit, ctx: ScoreCtx) -> ScoredIdentity:
    """Run the scoring axiom family and combine what it returns.

    Support sums per axis; the ceiling is the HIGHEST any axiom grants, defaulting to the local
    ceiling, and it is applied last so no bonus can buy past a limit that exists for a different
    reason.
    """
    contributions: list[Support | Cap] = []
    for axiom in SCORING_AXIOMS:
        contributions.extend(axiom(book, ctx))

    per_axis: dict[str, float] = {}
    signals: list[ConfidenceSignal] = []
    ceiling = CEIL_LOCAL
    for item in contributions:
        if isinstance(item, Support):
            per_axis[item.axis] = per_axis.get(item.axis, 0.0) + item.weight
            signals.append(ConfidenceSignal(
                name=f"{item.axis}_support", points=round(item.weight * 100), detail=item.reason))
        else:
            ceiling = max(ceiling, item.ceiling)
            signals.append(ConfidenceSignal(
                name="ceiling", points=round(item.ceiling * 100), detail=item.reason))

    core = (AXIS_AUTHOR * _clamped(per_axis.get("author", 0.0))
            + AXIS_TITLE * _clamped(per_axis.get("title", 0.0)))
    if per_axis.get("series", 0.0) > 0:
        core += SERIES_BONUS
    score = float(round(min(core, ceiling) * 100))
    signals.append(ConfidenceSignal(
        name="ceiling_applied", points=round(ceiling * 100),
        detail=f"evidence allows at most {round(ceiling * 100)}"))
    return ScoredIdentity(score=score, signals=signals)
