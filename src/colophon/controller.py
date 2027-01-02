"""UI-agnostic orchestration of the Colophon pipeline. The UI calls only this."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

from colophon.adapters.audio import is_audio_file
from colophon.adapters.config import PATTERN_HISTORY_CAP, Config, OrganizePattern, save_config
from colophon.adapters.cover import mime_for_suffix
from colophon.adapters.lazylibrarian import PathPatterns, read_audiobook_patterns
from colophon.adapters.tags import read_embedded_tags
from colophon.app_context import AppContext, build_all_sources, default_db_path
from colophon.core.cancel import CancelToken
from colophon.core.catalog import CatalogEntry, list_entries
from colophon.core.chapters import Chapter, normalize_chapters, runtime_mismatch
from colophon.core.confidence import (
    IdentificationOutcome,
    score_identification,
    sort_by_runtime_closeness,
)
from colophon.core.dirinfer import infer_from_path, parse_scheme
from colophon.core.duplicate_check import (
    CollidingBook,
    DuplicateDestination,
    duplicate_targets,
)
from colophon.core.duplicates import find_repeats
from colophon.core.editions import (
    ListedEdition,
    check_editions,
    edition_key,
    edition_note,
    ids_to_look_up,
)
from colophon.core.entity_alias import canonical_book
from colophon.core.entity_graph import entity_graph_from_records
from colophon.core.field_repair import repair_fields
from colophon.core.fields import get_field
from colophon.core.filename_parser import compile_template, parse_filename
from colophon.core.genre_policy import GenrePolicy
from colophon.core.graph import DirectoryNode, Graph
from colophon.core.graph_classify import classify_graph
from colophon.core.graph_records import (
    ancestor_franchise,
    apply_franchise_fill,
    book_node_id,
    book_records,
    graph_from_records,
    prune_dangling_edges,
    resolve_book_franchise,
    skeleton_records,
)
from colophon.core.graph_resolve import (
    _name_key,
    apply_confirmed_overrides,
    franchise_for,
)
from colophon.core.graph_view import grouping_cohort
from colophon.core.guidance import upgrade_legacy_conflict
from colophon.core.identity_doubts import refresh_identity_doubts
from colophon.core.jobs import Job
from colophon.core.known_entity import build_known_series
from colophon.core.library_graph import (
    GraphValidity,
    check_file_references,
    prune_missing,
    reconcile,
)
from colophon.core.models import (
    BookState,
    BookUnit,
    EditChange,
    EmbeddedTags,
    Finding,
    FindingCode,
    NodeOverride,
    OperationRecord,
    Phase,
    PhaseState,
    Provenance,
    _Base,
    active_findings,
    has_identity_doubt,
    new_batch_id,
)
from colophon.core.name_variants import MergeSuggestion, suggest_merges
from colophon.core.navigator import (
    DirectoryListing,
    DirEntry,
    LibraryTree,
    build_library_tree,
    filter_library_tree,
)
from colophon.core.node_classify import (
    book_identity_confidence,
    classify_nodes,
    restore_author_conflict,
    retract_author_conflict,
    sync_derived_conflicts,
)
from colophon.core.normalize import (
    FIELD_NORMALIZERS,
    merge_preserve,
    normalize_genres,
    normalize_key,
)
from colophon.core.part_order import resolve_part_order
from colophon.core.pathscheme import build_reorg_targets, build_target_path, sanitize_name
from colophon.core.perf import timed
from colophon.core.phases import (
    LOCAL,
    ensure_phases,
    invalidate_from,
    invalidates,
    mark,
    phases_from,
    resync_state,
    state_of,
)
from colophon.core.progress import step
from colophon.core.provenance import provenance_label, provenance_tooltip
from colophon.core.queue import Queue, build_queue, check_matches, check_quality, nearest_classified
from colophon.core.quickmatch import (
    IdentifyPlan,
    IdentifySummary,
    QuickMatchProposal,
    QuickMatchSummary,
)
from colophon.core.sources import (
    AUDIOBOOK_PROVIDERS,
    MetadataSource,
    SourceQuery,
    SourceResult,
    SourceUnavailable,
    arrange_sources,
    unchecked_edition_fields,
)
from colophon.core.title_corroborate import book_title_verdict
from colophon.core.triage import blocking_reason, has_blocking_error
from colophon.services import files as file_ops
from colophon.services import graph_inspect as graph_inspect_svc
from colophon.services.catalog import apply_catalog_mapping
from colophon.services.cleanup import CleanupReport, find_cleanup_candidates
from colophon.services.combine import combine_books as _svc_combine
from colophon.services.combine import uncombine_books as _svc_uncombine
from colophon.services.cover import ensure_cached_cover, thumbnail_bytes
from colophon.services.editing import (
    apply_fields,
    bulk_apply_fields,
    bulk_remap_embedded_field,
    embedded_value,
    remap_field,
    set_field_value,
    swap_fields,
)
from colophon.services.editing import (
    bulk_normalize as _svc_bulk_normalize,
)
from colophon.services.editing import (
    bulk_remap as _svc_bulk_remap,
)
from colophon.services.editing import (
    bulk_set_field as _svc_bulk_set_field,
)
from colophon.services.editing import (
    bulk_swap_fields as _svc_bulk_swap,
)
from colophon.services.encode import encode_book
from colophon.services.graph_build import build_graph
from colophon.services.ingest import (
    ScanOptions,
    ScanPlan,
    ScanScope,
    commit_scan,
    plan_rescan_folders,
    plan_scan_graph,
    refresh_local,
    run_local_phases,
    sweep_missing,
)
from colophon.services.matching import SourceBreaker, gather_matches, query_for_book
from colophon.services.organize import (
    Disposition,
    OrganizeResult,
    organize_book,
    organize_book_parts,
    organize_disposition,
)
from colophon.services.resolve import (
    FileChanges,
    ResolveResult,
    aggregate_file_changes,
    resolve_scope,
)
from colophon.services.tag_ops import (
    TagCommitResult,
    TagPlan,
    commit_tag,
    plan_tag,
    revert_tag_batch,
    tag_file,
)
from colophon.services.undo import undo_batch

logger = logging.getLogger(__name__)

_OP_ORGANIZE = "organize"  # audit-log op_type for a move into the library
_MATCH_CONCURRENCY = 8  # max books scanned concurrently during Identify/Quick Match
_REPROBE_COMMIT_BATCH = 200  # re-probe persists every N changed books, so progress survives a restart
# Author provenances that are derived from the folder classification (vs. the file's own tags,
# a match, a manual edit, or the filename). Only these are re-derived when a folder is reclassified,
# so a book tracks the current classification without ever clobbering authoritative author data.
# CONFIRMED_FOLDER (a user-confirmed author folder) belongs here too: it must keep tracking that
# folder's classification, not freeze at the value the confirmation first produced.
_GRAPH_AUTHOR_PROV = frozenset({
    Provenance.GRAPHING.value, Provenance.DIRECTORY.value, Provenance.CONFIRMED_FOLDER.value,
})
# The series counterpart: the two provenances `_fill_series_ramp` stamps from a folder classified
# `series`. A directory/filename series is only ever overwritten by the ramp, never cleared by it, so
# it is left out; a tag/datafile/match/manual series the ramp never touches.
_GRAPH_SERIES_PROV = frozenset({Provenance.GRAPHING.value, Provenance.CONFIRMED_FOLDER.value})


def _part_tracks(book: BookUnit) -> list[int | None]:
    """Each source file's embedded track number, for `resolve_part_order`.

    Reads the per-file tag cache SEARCH populated (see tag-cache) and only opens a file that has
    no cached tags. Re-reading every file here is what made a Persist preview on a large library
    block the event loop for minutes — ~40 ms per file over a network mount, times tens of
    thousands of files — long enough for the browser to drop the socket and reload the page.
    """
    return [
        (sf.tags.track if sf.tags is not None else read_embedded_tags(sf.path).track)
        for sf in book.source_files
    ]


def _untagged_detail(untagged: list[Path], total: int) -> str:
    """The reason a book failed because some of its files could not be tagged. Names a few so the
    failure is actionable — the real case was two corrupt MP3s among 56 parts."""
    names = ", ".join(p.name for p in untagged[:3])
    if len(untagged) > 3:
        names += f", +{len(untagged) - 3} more"
    return f"organized, but tagging failed for {len(untagged)} of {total} file(s): {names}"


def _organize_fail_detail(org: OrganizeResult) -> str:
    """A readable reason for a failed organize move: a collision names the destination that already
    exists; otherwise the filesystem error (or a generic fallback)."""
    if org.collision:
        return f"a file already exists at the destination: {org.target_path}"
    return org.error or "the move into the library failed"


class CoverSetResult(_Base):
    ok: bool = False
    error: str | None = None


class RecomputeSummary(_Base):
    """Outcome of a library-wide identity re-derivation (re-identify from cache + graph re-derive)."""

    updated: int = 0        # books whose derivation changed across the operation
    into_review: int = 0    # books that entered needs_review
    out_of_review: int = 0  # books that left needs_review


class RepairRow(_Base):
    """One proposed field repair for the previewed Repair action."""

    book_id: str
    field: str        # editable-field key: "title" | "author"
    before: str
    after: str
    kind: str         # "title_contradiction" | "title_shaped_author"


def _detect_image_ext(data: bytes) -> str | None:
    """'.jpg' / '.png' from the leading magic bytes, or None if not a JPEG/PNG."""
    if data[:2] == b"\xff\xd8":
        return ".jpg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    return None


# Display labels for the metadata sources shown in the match-search dialog.
_SOURCE_LABELS = {
    "audnexus": "Audible",
    "openlibrary": "OpenLibrary",
    "googlebooks": "Google Books",
    "hardcover": "Hardcover",
    "internetarchive": "Internet Archive",
}


def _label_for(source: MetadataSource) -> str:
    """Human-facing label for a metadata source: its own `label` if set, else the
    known mapping, else a title-cased form of its name."""
    name = source.name
    return getattr(source, "label", None) or _SOURCE_LABELS.get(name, name.replace("_", " ").title())


class ChapterApplyResult(_Base):
    ok: bool = False
    count: int = 0
    audible_runtime_ms: int = 0
    source_runtime_ms: int = 0
    mismatch: bool = False
    error: str | None = None


class CatalogResult(_Base):
    affected_count: int = 0
    affected_ids: list[str] = []  # noqa: RUF012 - pydantic field default, copied per instance
    batch_id: str | None = None


class ProcessResult(_Base):
    book_id: str
    encoded: bool = False
    organized: bool = False
    detail: str | None = None


class EncodeJobOptions(_Base):
    encode: bool = True
    organize: bool = True
    delete_sources: bool = False
    concurrency: int = 2
    patterns: PathPatterns | None = None  # per-run organize override; None = ctx.patterns


class BookProcessResult(_Base):
    book_id: str
    status: str = "queued"  # done / failed / cancelled / skipped
    detail: str | None = None
    output_folder: Path | None = None  # where a done book's files were placed (for post-move re-derive)


class EncodeJobResult(_Base):
    results: list[BookProcessResult] = []  # noqa: RUF012 - pydantic default, copied per instance


@dataclass(frozen=True)
class RerunResult:
    """Outcome of re-running a phase across a selection. `staled` is the union of
    downstream phases left stale by the cascade across all books; `failed` counts
    books whose target phase ended FAILED."""
    ran: Phase
    book_count: int
    staled: frozenset[Phase]
    failed: int


@dataclass(frozen=True)
class OrganizePreviewRow:
    """One Persist-preview row: where a book would organize and how — `disposition` is `move`
    (target free), `placed` (already in its final location, a no-op) or `clash` (a different file
    occupies a target file, so it is skipped) — plus whether a blocking error will skip it."""
    book_id: str
    title: str
    target: Path
    disposition: Disposition
    blocked: bool


@dataclass(frozen=True)
class DeleteResult:
    files_deleted: int
    book_removed: bool
    errors: tuple[str, ...]


@dataclass(frozen=True)
class BookDeleteResult:
    """Outcome of deleting one book's own audio files from disk. `book_removed` is True when every
    file was unlinked and the record dropped; `folder_removed` is True when the source folder held no
    remaining audio and was removed (taking any non-audio leftovers). A file that failed to unlink
    keeps the book and the folder, with the reason in `errors`."""
    files_deleted: int
    book_removed: bool
    folder_removed: bool
    errors: tuple[str, ...]



@dataclass(frozen=True)
class RelocateResult:
    """Outcome of moving/renaming a source file. `status` is "renamed" (same folder),
    "regrouped" (moved under a scan root; library re-derived), "left_library" (moved outside
    every scan root; dropped from its book), or "error" (nothing moved). `new_path` is the file's
    new location (None on error). `book_id` is the id to navigate to — the refreshed source book,
    or None when that book was emptied and removed. `error` is a user-facing message on failure."""
    status: str
    new_path: Path | None
    book_id: str | None
    error: str | None = None


@dataclass(frozen=True)
class ReclassifyChange:
    """One book's identity/state change from a pending reclassify (for the blast-radius preview)."""

    book_id: str
    title: str
    field: str        # "authors" | "state"
    before: str
    after: str


@dataclass(frozen=True)
class ReclassifyPreview:
    changes: list[ReclassifyChange]
    book_count: int


SCAN_DIFF_ROW_CAP = 100   # the scan dialog lists at most this many per-book changes, then "…and N more"


@dataclass(frozen=True)
class BookFieldChange:
    """One existing book's identity field change a pending scan would apply (before -> after)."""

    book_id: str
    title: str        # the book's current display title, for the row label
    field: str        # "title" | "authors" | "series"
    before: str
    after: str


# Reclassify applies instantly when this many books or fewer are affected; show the preview dialog
# only when the blast radius exceeds this threshold.
RECLASSIFY_PREVIEW_THRESHOLD = 3

# Provenances that mean "auto-derived from the folder or filename" — the fields a re-identify
# should clear so the chosen pattern re-derives them. Everything else (tags, datafile, a match, a
# manual edit) is authoritative and left alone.
_WEAK_IDENTITY_PROV = frozenset({Provenance.DIRECTORY.value, Provenance.FILENAME.value})
_IDENTITY_LIST_FIELDS = frozenset({"authors", "narrators", "series", "genres", "tags"})


def _clear_weak_identity(book: BookUnit) -> None:
    """Reset every field whose current value came from the folder/filename (weak provenance) so a
    re-identify re-derives it from the chosen pattern. Hard fields are untouched. In place."""
    for field in list(book.provenance):
        if book.provenance.get(field) not in _WEAK_IDENTITY_PROV or not hasattr(book, field):
            continue
        if field in _IDENTITY_LIST_FIELDS:
            setattr(book, field, [])
        elif field == "publish_year":
            book.publish_year = None
        else:
            setattr(book, field, None)
        book.provenance.pop(field, None)


def _book_derivation_unchanged(stored: BookUnit, rederived: BookUnit) -> bool:
    """Whether a re-derived book copy leaves the stored book's derived caches + auto-cleaned fields
    untouched — the fields `_rederive_root_books` fills/stamps/cleans (author, series, franchise,
    local-identification confidence, title-corroboration verdict, BookState, the repair_fields
    cleanings: title, publish_year, the author conflict a confirmed folder retracts, and the
    folder-name conflict). A `_resync_roots` writeback skips books this returns True for."""
    return (
        stored.authors == rederived.authors
        and stored.provenance.get("authors") == rederived.provenance.get("authors")
        and stored.series == rederived.series
        and stored.provenance.get("series") == rederived.provenance.get("series")
        and stored.franchise == rederived.franchise
        and stored.provenance.get("franchise") == rederived.provenance.get("franchise")
        and stored.identity_confidence == rederived.identity_confidence
        and stored.title_corroboration == rederived.title_corroboration
        and stored.title == rederived.title
        and stored.publish_year == rederived.publish_year
        and stored.state is rederived.state
        and stored.findings == rederived.findings
        and stored.acknowledged_findings == rederived.acknowledged_findings
    )


# A conflict finding's `field` (a BookUnit attribute) to the editor's field key it is saved under.
_SUGGESTION_FIELDS = {"title": "title", "authors": "author"}


# Audible IDs looked up at the same time.
_EDITION_BATCH = 4


class EditionLookup(_Base):
    """How a lookup of listed editions went, in IDs."""

    looked_up: int = 0
    unavailable: int = 0


class AppController:
    def __init__(self, ctx: AppContext) -> None:
        self.ctx = ctx
        self._graph_cache: dict[tuple[str, bool], Graph] = {}  # diagnostic /graph: per (root, fresh)
        # Derived-view memos, valid while their input generations (books/aliases/graph) hold. Keyed
        # by those generations so any write rebuilds automatically — no manual invalidation to forget.
        self._tree_cache: tuple[tuple[int, int, int], LibraryTree] | None = None
        self._distinct_cache: dict[str, tuple[int, list[str]]] = {}  # kind -> (books_gen, values)
        self._classic_graph_cache: tuple[tuple[str, int, int], Graph] | None = None  # (root, graph_gen, books_gen)
        # Review-queue views, per (view, input book ids), valid while the books/graph generations and
        # the scan paths hold (see _queue_memo). The Library asks several times per repaint.
        self._queue_cache_gen: tuple | None = None
        self._queue_cache: dict[tuple, object] = {}

    def save_settings(self, config: Config) -> None:
        """Persist `config` and update the live context. The source list is rebuilt
        from the full available set (re-discovering abs-agg) and arranged per the
        saved order/disabled prefs, so reorders, enable/disable, and abs-agg URL
        changes all take effect without a restart. (db_path changes need a restart.)"""
        scheme_changed = (
            self.ctx.config.filename_template != config.filename_template
            or self.ctx.config.directory_scheme != config.directory_scheme
        )
        save_config(config, self.ctx.config_path)
        self.ctx.config = config
        self.ctx.sources = arrange_sources(
            build_all_sources(config),
            order=config.source_order,
            disabled=config.disabled_sources,
        )
        if scheme_changed:
            for book in self.ctx.books.list_all():
                if not book.phases:
                    ensure_phases(book)
                invalidate_from(book, Phase.CATEGORIZE)   # stale; next scan re-runs local phases
                self.ctx.books.upsert(book)

    # --- scanning / identification ---
    def scan_preview(
        self, roots: list[Path] | None = None,
        *, template: str | None = None, directory_scheme: str | None = None,
        options: ScanOptions | None = None,
        progress: Callable[[int, int, str], None] | None = None,
        extra_partitions: dict[str, list[list[str]]] | None = None,
    ) -> ScanPlan:
        """Compute, without persisting, what a scan of `roots` (default: the configured
        scan paths) would do across all roots. `template`/`directory_scheme` override the
        saved defaults for this run (None = use config). `progress(done, total, label)`
        fires per folder (per root). `extra_partitions` (selection-scoped rebuild only) imposes an
        extra folder->groups split on top of the stored ones, used to FREEZE a folder's current
        grouping so a targeted re-run re-derives over the same groups instead of re-clustering."""
        template = template if template is not None else self.ctx.config.filename_template
        directory_scheme = (
            directory_scheme if directory_scheme is not None else self.ctx.config.directory_scheme
        )
        # Series the library graph already knows: a still-series-less book whose tokens name one of
        # these adopts it (cross-reference identification, junk-filtered so 'Book'/'01 of' can't seed).
        known_series = build_known_series(self.known_series())
        if options is not None and options.book_ids:
            # A selection-scoped rebuild re-scans the distinct FOLDERS its books live in through the
            # full graph scan, so a book in a multi-book folder is re-clustered and identified in
            # context instead of ballooning to own its whole folder.
            books = [b for b in (self.get_book(i) for i in options.book_ids) if b is not None]
            partitions = self.ctx.grouping.partitioned_folders()
            if extra_partitions:
                partitions = {**partitions, **extra_partitions}
            return plan_rescan_folders(
                self.ctx.books, [b.source_folder for b in books],
                options=options, template=template, directory_scheme=directory_scheme,
                inference_root_for=self._scan_root_for_path,
                node_overrides=self.ctx.overrides.all(),
                known_franchises=self.ctx.franchises.active(),
                single_book_folders=self.ctx.grouping.single_folders(),
                partitioned_folders=partitions,
                known_series=known_series,
                progress=progress,
            )
        roots = roots or self.ctx.config.scan_paths
        combined = ScanPlan()
        for root in roots:
            plan = plan_scan_graph(
                self.ctx.books, root, template=template, directory_scheme=directory_scheme,
                options=options, inference_root=self._scan_root_for_path(root), progress=progress,
                node_overrides=self.ctx.overrides.all(),
                known_franchises=self.ctx.franchises.active(),
                single_book_folders=self.ctx.grouping.single_folders(),
                partitioned_folders=self.ctx.grouping.partitioned_folders(),
                known_series=known_series,
            )
            combined.units.extend(plan.units)
            combined.new_books += plan.new_books
            combined.existing_books += plan.existing_books
            combined.fields_filled += plan.fields_filled
            combined.files_added += plan.files_added
            combined.reconciled_folders |= plan.reconciled_folders
            combined.graph_nodes.extend(plan.graph_nodes)
            combined.graph_edges.extend(plan.graph_edges)
        return combined

    async def scan_preview_streamed(
        self, roots: list[Path] | None = None, *,
        template: str | None = None, directory_scheme: str | None = None,
        options: ScanOptions | None = None,
        progress: Callable[[int, int, str], None] | None = None,
    ) -> ScanPlan:
        """Run scan_preview off the event loop, marshaling per-folder progress back onto
        it so a live UI indicator updates safely from the worker thread. Registers a shared
        job so the scan shows in every session's app-bar jobs indicator."""
        loop = asyncio.get_running_loop()

        with self.ctx.jobs.track("Scan") as job:
            def safe(done: int, total: int, label: str) -> None:
                job.progress(done, total, label)
                if progress is not None:
                    loop.call_soon_threadsafe(progress, done, total, label)

            return await asyncio.to_thread(
                self.scan_preview, roots,
                template=template, directory_scheme=directory_scheme,
                options=options, progress=safe,
            )

    def apply_scan(self, plan: ScanPlan) -> int:
        """Persist a previously-computed scan plan; returns the number written."""
        written = commit_scan(self.ctx.books, plan, graph_store=self.ctx.graph, reconcile=True)
        self._sync_library_graph(plan)
        # Sweep the whole catalog, not just this plan's folders: a folder that vanished
        # isn't walked by any scan, so a plan-scoped sweep would never see it. The
        # per-root accessibility guard keeps this cheap and false-positive-safe.
        sweep_missing(self.ctx.books, list(self.ctx.config.scan_paths))
        return written

    def scan_plan_changes(self, plan: ScanPlan) -> list[BookFieldChange]:
        """The identity changes a computed `plan` would apply to EXISTING books, for the scan
        dialog's before-apply preview. Diffs each plan unit against its currently-stored book on
        title/authors/series; a unit with no stored book is a new book (summarized by the count,
        not listed here). Read-only — no persistence."""
        fmts = (
            ("title", lambda b: b.title or ""),
            ("authors", lambda b: ", ".join(b.authors)),
            ("series", lambda b: ", ".join(s.name for s in b.series)),
        )
        changes: list[BookFieldChange] = []
        for unit in plan.units:
            cur = self.ctx.books.get(unit.id)
            if cur is None:
                continue  # a new book — not an existing-book change
            for field, fmt in fmts:
                before, after = fmt(cur), fmt(unit)
                if before != after:
                    changes.append(BookFieldChange(
                        book_id=unit.id, title=cur.title or cur.source_folder.name,
                        field=field, before=before, after=after))
        return changes

    def _sync_library_graph(self, plan: ScanPlan) -> None:
        """Mirror what commit_scan persisted into the in-memory graph, per root. Partial
        rescan plans carry no records, so they leave the graph untouched (as commit_scan
        leaves the store untouched)."""
        if not plan.graph_nodes:
            return
        roots = {n.root for n in plan.graph_nodes}
        for root in roots:
            nodes = [n for n in plan.graph_nodes if n.root == root]
            edges = [e for e in plan.graph_edges if e.root == root]
            self.ctx.library_graph.replace_root(root, nodes, edges)

    def _resync_books(self, books: list[BookUnit]) -> None:
        """Re-derive the entity subtree for every folder the given (edited) books belong to — the
        scoped path for single-book edits (match apply, field save, etc.), not a whole-root pass."""
        self._resync_scope({b.source_folder for b in books})

    def _resync_roots(self, roots: set[Path]) -> int:
        """Keep each root's filesystem skeleton (unchanged by an edit) and re-derive its
        book/entity records from current books + overrides, then write through to the
        in-memory graph and the store. A root with no books and no skeleton is skipped
        (nothing to derive or keep); a book-only root is seeded from books (no skeleton
        until a scan).

        Each stored book is re-stamped with its local-identification confidence (rolled up
        from the just-reclassified graph) and its BookState re-derived; only books whose
        confidence or state actually changed are written back. Returns that changed count.

        Contract: callers must PERSIST the mutation (upsert/delete/override) BEFORE calling
        this — re-derivation reads `ctx.books.list_all()`/`ctx.overrides.all()`, not the
        passed objects."""
        if not roots:
            return 0
        books = self.ctx.books.list_all()
        by_id = {b.id: b for b in books}
        rederived, graph_writes = self._rederive_root_books(roots)
        for root, nodes, edges in graph_writes:
            # Store first: if the persist raises (e.g. a write conflict), leave the
            # in-memory graph unchanged so the two never diverge.
            self.ctx.graph.replace_subgraph(root, nodes, edges)
            self.ctx.library_graph.replace_root(str(root), nodes, edges)
        # Write back only the books whose re-derived confidence, state, author or franchise moved.
        changed = [
            copy for bid, copy in rederived.items()
            if (stored := by_id.get(bid)) is not None and not _book_derivation_unchanged(stored, copy)
        ]
        for i, book in enumerate(changed):
            self.ctx.books.upsert(book, commit=(i == len(changed) - 1))
        return len(changed)

    @staticmethod
    def _path_under_any(pathstr: str, sub_strs: tuple[str, ...]) -> bool:
        """True if `pathstr` is one of `sub_strs` or nested under one — the scoped-subtree membership
        test. String-based (prefix) rather than `Path.parents` so it stays cheap across a 76k-node
        scan; paths are canonical scan-derived strings, so a `/`-boundary prefix is exact."""
        return any(pathstr == s or pathstr.startswith(s + "/") for s in sub_strs)

    def _rederive_root_books(
        self, roots: set[Path], *, overrides: dict[str, NodeOverride] | None = None,
        scope: dict[Path, set[Path]] | None = None,
    ) -> tuple[dict[str, BookUnit], list[tuple[Path, list, list]]]:
        """Re-derive (in memory, no writeback) the book copies for every scan `root`: rebuild each
        root's graph from its preserved skeleton + fresh book records, reclassify, fill author/series
        down, and stamp local-identification confidence + BookState onto deep copies. `overrides`
        defaults to the persisted set; a caller previewing a pending edit passes an augmented set.
        Returns `(copies, graph_writes)`: the re-derived copies keyed by book id, plus the per-root
        graph records `(root, nodes, edges)` a persisting caller replaces the subgraph with. Nothing
        is upserted or written to the graph here."""
        overrides = overrides if overrides is not None else self.ctx.overrides.all()
        books = self.ctx.books.list_all()
        lib = self.ctx.library_graph
        rederived: dict[str, BookUnit] = {}
        graph_writes: list[tuple[Path, list, list]] = []
        for root in roots:
            r = str(root)
            subs = scope.get(root) if scope is not None else None
            sub_strs = tuple(str(s) for s in subs) if subs is not None else ()
            # In scoped mode, only the subtree under each entity ancestor is reclassified; the spine
            # (its ancestors up to the scan root) rides along as frozen context so _fill_down can walk
            # to author nodes and depths stay root-relative.
            spine_paths: set[str] = set()
            if subs is not None:
                for s in subs:
                    cur = s
                    while cur != root and root in cur.parents:
                        cur = cur.parent
                        spine_paths.add(str(cur))
            skeleton_nodes = [
                n for n in lib.nodes.values()
                if n.root == r and n.physical in ("directory", "file")
                and (subs is None or self._path_under_any(str(n.attrs["path"]), sub_strs)
                     or str(n.attrs["path"]) in spine_paths)
            ]
            src_books = [
                b for b in books
                if (self._path_under_any(str(b.source_folder), sub_strs) if subs is not None
                    else self._scan_root_for_path(b.source_folder) == root)
            ]
            if not src_books and not skeleton_nodes:
                continue  # truly empty root/scope — nothing to derive or keep
            # Only the subtree directory nodes are reclassified; the frozen spine keeps its kinds.
            classify_only = (
                {n.id for n in skeleton_nodes
                 if n.physical == "directory" and self._path_under_any(str(n.attrs["path"]), sub_strs)}
                if subs is not None else None
            )
            # Work on deep copies throughout so the stored books are never mutated; the caller
            # compares each copy to its stored original to decide what to write back.
            root_books = [b.model_copy(deep=True) for b in src_books]
            _sk_ids = {n.id for n in skeleton_nodes}
            skeleton_edges = [
                e for e in lib.edges
                if e.root == r and e.kind == "contains" and not e.dst.startswith("book:")
                and (subs is None or (e.src in _sk_ids and e.dst in _sk_ids))
            ]
            # First-pass franchise edges (from the current book field), used only to reconstruct
            # and classify the graph. The persisted edges are rebuilt post-fill below.
            franchise_of: dict[str, str] = {}
            for b in root_books:
                fname = resolve_book_franchise(
                    b, franchise_for(b.source_folder, overrides, root=root))
                if fname:
                    franchise_of[b.id] = fname
            book_nodes, book_edges = book_records(root_books, root=root, franchise_of=franchise_of)
            # Re-derive the directory classification in memory (no disk walk) so the maintained graph
            # carries current classification: rebuild the structural graph from the preserved skeleton
            # + fresh book records, reclassify, then re-serialize the skeleton with the new kinds. The
            # classify runs on book COPIES so its fill_down never mutates the stored books' own fields.
            copies = {b.id: b.model_copy(deep=True) for b in root_books}
            # A graph-derived author (filled from a folder classified `author`) must track the CURRENT
            # classification, not the one that first produced it: reclassifying that folder to Book must
            # re-home the book. `_fill_down` only adds an author and treats `graphing` as sticky, so clear
            # the copy's graph-derived author first — then it re-derives from the new kinds (landing empty
            # when no author ancestor remains). A hard (tag/datafile/match/manual) or filename author is
            # left untouched, so only these ids are written back below.
            graph_author_ids = {
                b.id for b in root_books
                if b.authors and b.provenance.get("authors") in _GRAPH_AUTHOR_PROV
            }
            for bid in graph_author_ids:
                copies[bid].authors = []
                copies[bid].provenance.pop("authors", None)
            # Same for a series the ramp filled from a folder classified `series`, so confirming,
            # un-confirming or reclassifying that folder re-derives it now rather than on the next scan.
            # A GRAPHING series is only cleared when it names an ancestor series folder: the
            # known-series cross-reference also stamps GRAPHING, and the ramp would never refill that.
            folder_series = {
                str(n.attrs["path"]): n.attrs.get("kind_value") for n in skeleton_nodes
                if n.physical == "directory" and n.attrs.get("kind") == "series"
            }
            graph_series_ids = {
                b.id for b in root_books
                if b.series and (
                    b.provenance.get("series") == Provenance.CONFIRMED_FOLDER.value
                    or (b.provenance.get("series") in _GRAPH_SERIES_PROV
                        and self._series_from_folder(b, folder_series))
                )
            }
            for bid in graph_series_ids:
                copies[bid].series = []
                copies[bid].provenance.pop("series", None)
            recon = graph_from_records(
                skeleton_nodes + book_nodes, skeleton_edges + book_edges, copies, root=root,
                # Scoped mode restores every node's persisted classification so the frozen spine keeps
                # its kinds; the subtree's restored kinds are immediately overwritten by classify below.
                restore_classification=subs is not None,
            )
            classify_graph(recon, root=root)
            classify_nodes(recon, [bn.book for bn in recon.books.values()], root=root,
                           overrides=overrides, known_franchises=self.ctx.franchises.active(),
                           directory_scheme=self.ctx.config.directory_scheme,
                           filename_template=self.ctx.config.filename_template,
                           classify_only=classify_only)
            # Fill folder-derived franchise onto the book copies before building the persisted
            # franchise edges, so the graph edge and book.franchise agree in one pass (a
            # declared/builtin franchise folder is only visible via the reclassified `recon`). Prefer
            # a node override's verbatim value over the classifier's (proper-cased) ancestor name.
            for book in root_books:
                folder_fr = (franchise_for(book.source_folder, overrides, root=root)
                             or ancestor_franchise(recon, book.source_folder, root))
                apply_franchise_fill(book, folder_fr)
            # Write the re-derived graph author back onto the book copy (mirrors the franchise fill
            # above). The classify copy reflects the new classification: a real ancestor author
            # refills it, an author-turned-Book folder clears it (an authorless book reads Unsure
            # and lands in the Queue). Compare provenance too, not just the name: confirming a folder that
            # already named the right author keeps the same string but must still move the tier from
            # GRAPHING to CONFIRMED_FOLDER, or the confirmation would look like a no-op.
            # A confirmed author folder also overrides a disagreeing tag (or filename) author: the
            # confirmation is the user's answer to "is the folder or the tag right?", so its
            # CONFIRMED_FOLDER value is written back too and the author conflict it answered is
            # retracted. `_fill_down` never lets it reach a manual or matched author.
            for book in root_books:
                classified = copies[book.id]
                confirmed = (classified.provenance.get("authors")
                             == Provenance.CONFIRMED_FOLDER.value)
                # Withdrawing a confirmation reopens the question it answered: bring back the author
                # conflict the confirm retracted, which `_fill_down` re-raised on the copy.
                if (book.provenance.get("authors") == Provenance.CONFIRMED_FOLDER.value
                        and not confirmed):
                    restore_author_conflict(book, classified)
                if book.id not in graph_author_ids and not confirmed:
                    continue
                if confirmed:
                    retract_author_conflict(book)
                if (book.authors == classified.authors
                        and book.provenance.get("authors") == classified.provenance.get("authors")):
                    continue
                book.authors = list(classified.authors)
                new_prov = classified.provenance.get("authors")
                if new_prov:
                    book.provenance["authors"] = new_prov
                else:
                    book.provenance.pop("authors", None)
            # The folder-name conflict is decided entirely by the reclassified folder (its name vs
            # its elected value, unless confirmed), so the copy's verdict is the answer for every
            # book: raised, kept or retracted. The stored findings then differ, so the book is saved.
            for book in root_books:
                sync_derived_conflicts(book, copies[book.id])
            # Write the re-derived series back the same way. A copy the ramp stamped CONFIRMED_FOLDER
            # is written even when the stored series came from elsewhere weak (directory/filename),
            # since a confirmed series folder outranks those; a hard series is never fillable.
            for book in root_books:
                classified = copies[book.id]
                if (book.id not in graph_series_ids
                        and classified.provenance.get("series") != Provenance.CONFIRMED_FOLDER.value):
                    continue
                if (book.series == classified.series
                        and book.provenance.get("series") == classified.provenance.get("series")):
                    continue
                book.series = [s.model_copy() for s in classified.series]
                new_prov = classified.provenance.get("series")
                if new_prov:
                    book.provenance["series"] = new_prov
                else:
                    book.provenance.pop("series", None)
            # Second pass: rebuild the franchise edges from the now-filled books, then serialize.
            franchise_of = {}
            for b in root_books:
                fname = resolve_book_franchise(
                    b, franchise_for(b.source_folder, overrides, root=root)
                    or ancestor_franchise(recon, b.source_folder, root))
                if fname:
                    franchise_of[b.id] = fname
            book_nodes, book_edges = book_records(root_books, root=root, franchise_of=franchise_of)
            sk_nodes, sk_edges = skeleton_records(recon, root=root)
            nodes = sk_nodes + book_nodes
            # Drop edges to skeleton nodes the preserved skeleton doesn't have — a book whose
            # source paths drifted (match/organize) would otherwise re-emit a dangling owns/contains.
            edges = prune_dangling_edges(nodes, sk_edges + book_edges)
            graph_writes.append((root, nodes, edges))
            # Stamp local-identification confidence + the title-corroboration verdict + re-derive
            # state onto the book copies from the freshly-reclassified graph.
            for book in root_books:
                # Safe source-preserving cleanings first, then derive from the cleaned fields.
                repair_fields(book)
                # Stamp the verdict first: book_identity_confidence reads book.title_corroboration,
                # so a stale value would make confidence and the verdict disagree (and scoped vs
                # whole-root re-derives diverge).
                book.title_corroboration = book_title_verdict(book).verdict
                book.identity_confidence = book_identity_confidence(book, recon, root)
                refresh_identity_doubts(book)
                resync_state(book, ready_threshold=self.ctx.config.review_threshold)
                rederived[book.id] = book
        return rederived, graph_writes

    @staticmethod
    def _series_from_folder(book: BookUnit, folder_series: dict[str, str | None]) -> bool:
        """Whether `book`'s first series names a folder above it classified `series` (by path
        string -> kind_value), i.e. the ramp supplied it rather than the known-series lookup."""
        name = book.series[0].name
        return any(value == name and AppController._path_under_any(str(book.source_folder), (path,))
                   for path, value in folder_series.items())

    _ENTITY_KINDS = frozenset({"author", "series", "franchise"})

    def _scoped_subtree_root(self, folder: Path, root: Path) -> Path:
        """The folder to root a scoped re-derive at: the nearest ancestor of `folder` (inclusive, up
        to but not including the scan `root`) whose graph node is classified author/series/franchise.
        Falls back to `folder` itself when no entity ancestor exists (a loose book under the scan
        root). The subtree under the returned folder is reclassified; the spine above it is frozen."""
        cur = folder
        while True:
            node = self.ctx.library_graph.nodes.get(DirectoryNode.id_for(cur))
            if node is not None and node.semantic in self._ENTITY_KINDS:
                return cur
            if cur == root or root not in cur.parents:
                return folder
            cur = cur.parent

    def _resync_scope(self, folders: set[Path]) -> int:
        """Scoped re-derive for single-book edits: reclassify only each folder's nearest-entity-
        ancestor subtree (spine frozen), persist the resulting node/edge delta, and write back only
        the books whose derivation changed. The bounded counterpart of `_resync_roots` — for per-book
        edits, never library-wide ops. Callers must PERSIST the edit first (same contract as
        `_resync_roots`)."""
        folders = {Path(f) for f in folders}
        if not folders:
            return 0
        scope: dict[Path, set[Path]] = {}
        for folder in folders:
            root = self._scan_root_for_path(folder)
            scope.setdefault(root, set()).add(self._scoped_subtree_root(folder, root))
        by_id = {b.id: b for b in self.ctx.books.list_all()}
        rederived, graph_writes = self._rederive_root_books(set(scope), scope=scope)
        lib = self.ctx.library_graph
        for root, new_nodes, new_edges in graph_writes:
            r = str(root)
            sub_strs = tuple(str(s) for s in scope[root])
            new_ids = {n.id for n in new_nodes}
            new_edge_keys = {(e.src, e.kind, e.dst) for e in new_edges}
            # Everything the re-derive owns for this subtree: directory/file nodes by path, book nodes
            # by their stored source_folder (still readable after the book row is deleted). Entity
            # nodes are deliberately excluded — one may be shared with a book outside the subtree, so a
            # truly-orphan entity is left for reconcile() to prune, never deleted here.
            subtree_node_ids: set[str] = set()
            for n in lib.nodes.values():
                if n.root != r:
                    continue
                if n.physical in ("directory", "file"):
                    if self._path_under_any(str(n.attrs["path"]), sub_strs):
                        subtree_node_ids.add(n.id)
                elif n.semantic == "book":
                    sf = n.attrs.get("source_folder")
                    if sf and self._path_under_any(str(sf), sub_strs):
                        subtree_node_ids.add(n.id)
            del_node_ids = subtree_node_ids - new_ids
            del_edge_keys = {
                (e.src, e.kind, e.dst) for e in lib.edges
                if e.root == r and e.src in subtree_node_ids
                and (e.src, e.kind, e.dst) not in new_edge_keys
            }
            # Store first, then the in-memory mirror, so a failed write never diverges the two.
            self.ctx.graph.apply_node_delta(upserts=new_nodes, delete_ids=del_node_ids, commit=False)
            self.ctx.graph.apply_edge_delta(upserts=new_edges, delete_keys=del_edge_keys, commit=True)
            lib.apply_delta(upsert_nodes=new_nodes, delete_node_ids=del_node_ids,
                            upsert_edges=new_edges, delete_edge_keys=del_edge_keys)
        changed = [
            copy for bid, copy in rederived.items()
            if (stored := by_id.get(bid)) is not None and not _book_derivation_unchanged(stored, copy)
        ]
        for i, book in enumerate(changed):
            self.ctx.books.upsert(book, commit=(i == len(changed) - 1))
        return len(changed)

    _IDENTITY_MARKER = "identity_backfill_fingerprint"
    # Raise this when the rules behind stored findings change, so the next startup rebuilds them even
    # though the catalog itself is the same.
    _IDENTITY_RULES = 2

    def _catalog_fingerprint(self) -> str:
        """A cheap digest of everything the identity backfill reads: the books, the graph, and the
        overrides that steer classification, with the version of the rules applied to them.

        Column aggregates only — no JSON is parsed — so this costs milliseconds where the backfill
        it guards costs seconds. Persisted, because the in-memory `generation` counters restart at
        zero every boot and so cannot answer "is this the catalog we already harmonized?".
        """
        parts = [str(self._IDENTITY_RULES)]
        for sql in (
            "SELECT COUNT(*), COALESCE(SUM(LENGTH(data)), 0), COALESCE(MAX(updated_at), '') "
            "FROM book_units",
            "SELECT COUNT(*), COALESCE(SUM(LENGTH(attrs)), 0) FROM nodes",
            "SELECT COUNT(*), COALESCE(SUM(LENGTH(props)), 0) FROM edges",
            "SELECT COUNT(*), COALESCE(SUM(LENGTH(COALESCE(value, ''))), 0) FROM node_overrides",
            "SELECT COUNT(*), COALESCE(SUM(LENGTH(COALESCE(snapshot, ''))), 0) "
            "FROM grouping_overrides",
            "SELECT COUNT(*), COALESCE(SUM(LENGTH(canonical)), 0) FROM entity_aliases",
        ):
            parts.append("|".join(str(v) for v in tuple(self.ctx.conn.execute(sql).fetchone())))
        return hashlib.sha256("/".join(parts).encode()).hexdigest()[:32]

    def recompute_all_identity(self, *, force: bool = False) -> int:
        """One-time backfill: re-derive every scan root's classification and stamp
        identity_confidence + BookState onto the stored books, writing back only the movers.
        Returns the number of books updated. Idempotent — a harmonized library writes nothing.

        Skipped entirely when neither the catalog nor the rules have changed since the last run (see
        `_catalog_fingerprint`). It runs at every startup, and re-deriving an unchanged 3,000-book
        library cost ~12s of boot to write nothing. `force` re-derives regardless.
        """
        fingerprint = self._catalog_fingerprint()
        if not force and self.ctx.state.get(self._IDENTITY_MARKER) == fingerprint:
            logger.debug("identity backfill: catalog unchanged since the last pass, skipping")
            return 0
        with step("rebuilding graph classification"):
            roots = {
                self._scan_root_for_path(b.source_folder) for b in self.ctx.books.list_all()
            }
            updated = self._resync_roots(roots)
        # Fingerprint AFTER the pass: it just rewrote the movers, so the catalog we harmonized is
        # the one that exists now, not the one we started from.
        self.ctx.state.set(self._IDENTITY_MARKER, self._catalog_fingerprint())
        return updated

    def reprobe_durations(self, *, only_missing: bool = True) -> int:
        """Re-read source-file durations from disk and reconcile the EMPTY_AUDIO finding, persisting
        any book that changed. With `only_missing` (default) limits to books that currently have a
        file with a nonzero size but zero duration — a file that read as 0 (before the ffprobe
        fallback existed, or a since-completed download). A file that recovers gets its real duration
        and loses the flag; a file still reading 0 with real size gains an EMPTY_AUDIO finding
        (corrupt / incomplete). Clears the audio cache so an unchanged file is genuinely re-read.
        Returns the number of books updated."""
        from colophon.adapters.audio import clear_audio_metadata_cache, read_audio_metadata
        from colophon.core.classify import empty_audio_finding

        def wants(book: BookUnit) -> bool:
            return any(sf.duration_seconds <= 0 < sf.size for sf in book.source_files)

        clear_audio_metadata_cache()
        targets = [b for b in self.ctx.books.list_all() if not only_missing or wants(b)]
        changed = 0
        pending: list[BookUnit] = []

        def flush() -> None:
            # Commit the accumulated batch (commit on the last upsert flushes the group). Batched so
            # a long run persists incrementally — a restart mid-run keeps what's done, not nothing.
            for i, b in enumerate(pending):
                self.ctx.books.upsert(b, commit=(i == len(pending) - 1))
            pending.clear()

        with self.ctx.jobs.track("Re-probe durations") as job:
            for n, book in enumerate(targets, start=1):
                job.progress(n, len(targets), book.title or book.source_folder.name)
                new_files = list(book.source_files)
                moved = False
                for i, sf in enumerate(book.source_files):
                    if sf.duration_seconds > 0 or not sf.path.exists():
                        continue
                    fresh = read_audio_metadata(sf.path)[0]
                    if fresh.duration_seconds != sf.duration_seconds:
                        new_files[i] = fresh
                        moved = True
                # Reconcile the EMPTY_AUDIO finding against the (possibly refreshed) files.
                finding = empty_audio_finding([(sf.size, sf.duration_seconds) for sf in new_files])
                others = [f for f in book.findings if f.code is not FindingCode.EMPTY_AUDIO]
                new_findings = others + ([finding] if finding is not None else [])
                if moved or new_findings != book.findings:
                    book.source_files = new_files
                    book.findings = new_findings
                    book.touch()
                    pending.append(book)
                    changed += 1
                if len(pending) >= _REPROBE_COMMIT_BATCH:
                    flush()
            flush()
        return changed

    def reprobe_book(self, book: BookUnit) -> bool:
        """Re-read one book's file durations from disk and reconcile its EMPTY_AUDIO finding,
        persisting if anything changed. For the At-a-Glance 'Re-probe' action after a user has
        replaced a corrupt file. Returns True when the book was updated."""
        from colophon.adapters.audio import clear_audio_metadata_cache, read_audio_metadata
        from colophon.core.classify import empty_audio_finding

        clear_audio_metadata_cache()
        new_files = list(book.source_files)
        moved = False
        for i, sf in enumerate(book.source_files):
            if sf.duration_seconds > 0 or not sf.path.exists():
                continue
            fresh = read_audio_metadata(sf.path)[0]
            if fresh.duration_seconds != sf.duration_seconds:
                new_files[i] = fresh
                moved = True
        finding = empty_audio_finding([(sf.size, sf.duration_seconds) for sf in new_files])
        others = [f for f in book.findings if f.code is not FindingCode.EMPTY_AUDIO]
        new_findings = others + ([finding] if finding is not None else [])
        if not (moved or new_findings != book.findings):
            return False
        book.source_files = new_files
        book.findings = new_findings
        book.touch()
        self.ctx.books.upsert(book)
        return True

    def fix_extension_mismatches(self, book: BookUnit) -> int:
        """Rename each of the book's files whose real container (probed true_ext) disagrees with its
        extension family to the correct extension, then re-derive the book from disk so the corrected
        files reclassify and the EXTENSION_MISMATCH finding clears. Returns the number renamed. A
        rename that would collide is skipped and logged (the finding stays truthful)."""
        from colophon.adapters.audio import clear_audio_metadata_cache
        from colophon.core.audio_quality import container_family
        from colophon.services import files as file_ops

        renamed = 0
        for sf in book.source_files:
            te = sf.true_ext
            if not te or container_family(te) is None or container_family(sf.ext) is None:
                continue
            if container_family(te) == container_family(sf.ext):
                continue
            new_name = f"{sf.path.stem}.{te}"
            try:
                file_ops.move_on_disk(sf.path, sf.path.parent, new_name=new_name)
                renamed += 1
            except (FileExistsError, OSError, ValueError) as e:
                logger.warning(f"fix_extension: could not rename {sf.path} -> {new_name}: {e}")
        if renamed:
            clear_audio_metadata_cache()
            self.reevaluate_scope(book)
        return renamed

    def active_jobs(self) -> list[Job]:
        """Snapshot of running background jobs, for the app-bar indicator (shared across sessions)."""
        return self.ctx.jobs.active()

    def reconcile_graph(self) -> int:
        """Self-heal: drop graph content that can no longer be valid — book nodes whose book was
        deleted, and nodes/edges on roots that are no longer scan paths — then persist the cleaned
        per-root subgraphs. Cures leftovers from a removed/renamed scan path (whose old-root
        subgraph `replace_subgraph` never revisits) and from book deletions. Returns the number of
        nodes removed; a no-op on a healthy graph. Never purges when no scan paths are configured,
        so a transient empty config can't wipe the whole graph."""
        active = {str(p) for p in self.ctx.config.scan_paths}
        if not active:
            return 0
        with step("reconciling the graph"):
            book_ids = {b.id for b in self.ctx.books.list_all()}
            result = reconcile(self.ctx.library_graph, active_roots=active, book_ids=book_ids)
            if not result:
                return 0
            for r in result.affected_roots:
                nodes_r = [n for n in self.ctx.library_graph.nodes.values() if n.root == r]
                edges_r = [e for e in self.ctx.library_graph.edges if e.root == r]
                self.ctx.graph.replace_subgraph(Path(r), nodes_r, edges_r)
            logger.info(
                f"graph reconcile: removed {len(result.removed_node_ids)} orphan node(s) and "
                f"{result.removed_edges} dangling edge(s) across {len(result.affected_roots)} root(s)"
            )
            return len(result.removed_node_ids)

    def prune_vanished_graph(self, validity: GraphValidity | None = None) -> int:
        """Self-heal: drop file/directory nodes whose paths are gone from disk (organized out of the
        scan root and removed from the library, deleted by hand), then persist the pruned per-root
        subgraphs. `validity` reuses a `check_file_references` result the caller already has (the
        startup check); None re-stats the graph. A live book's missing file keeps its node, and a
        scan root that is itself absent (unmounted mount) is never touched. No-op when no scan paths
        are configured. Returns the number of nodes removed."""
        if not self.ctx.config.scan_paths:
            return 0
        with step("pruning vanished graph nodes"):
            graph = self.ctx.library_graph
            if validity is None:
                validity = check_file_references(graph)
            missing = set(validity.missing_dirs) | set(validity.missing_files)
            if not missing:
                return 0

            def root_present(root: str) -> bool:
                try:
                    return Path(root).is_dir()
                except OSError:
                    return False

            result = prune_missing(
                graph,
                missing_node_ids=missing,
                live_book_ids={b.id for b in self.ctx.books.list_all()},
                root_present=root_present,
            )
            if not result:
                return 0
            for r in result.affected_roots:
                nodes_r = [n for n in graph.nodes.values() if n.root == r]
                edges_r = [e for e in graph.edges if e.root == r]
                self.ctx.graph.replace_subgraph(Path(r), nodes_r, edges_r)
            self._graph_cache.clear()
            logger.info(
                f"graph prune: removed {len(result.removed_node_ids)} vanished node(s) and "
                f"{result.removed_edges} edge(s) across {len(result.affected_roots)} root(s)"
            )
            return len(result.removed_node_ids)

    def rebuild_missing_graph(self) -> int:
        """Self-heal: for any book not represented in the in-memory graph, rebuild its
        scan root's entity records from the existing books (no scan, no filesystem walk).
        Book identity/content is untouched; the derived caches (confidence, state,
        title-corroboration verdict) may settle. Returns the number of roots rebuilt.
        Idempotent — a healthy graph rebuilds nothing."""
        with step("self-healing missing graph roots"):
            books = self.ctx.books.list_all()
            present = set(self.ctx.library_graph.nodes)
            missing_roots = {
                self._scan_root_for_path(b.source_folder)
                for b in books
                if book_node_id(b.id) not in present
            }
            if missing_roots:
                self._resync_roots(missing_roots)
            return len(missing_roots)

    def scan_paths_missing_graph(self) -> list[Path]:
        """Configured scan paths with no subgraph in the in-memory graph (never scanned /
        not yet persisted). NOTE: a folder that scans to zero books persists no graph
        nodes, so it keeps being reported here; the workspace's once-per-process guard
        (not this method) is what stops an empty/unscannable path from re-scanning in a
        loop."""
        present = {n.root for n in self.ctx.library_graph.nodes.values()}
        return [p for p in self.ctx.config.scan_paths if str(p) not in present]

    def cleanup_report(self) -> CleanupReport:
        """Review-only: bucket persisted books whose files are gone from disk or no
        longer under any scan path. Computes nothing destructive."""
        return find_cleanup_candidates(self.ctx.books.list_all(), self.ctx.config.scan_paths)

    def cleanup_remove(self, book_ids: Iterable[str]) -> int:
        """Delete the given stale books and their satellite rows (edit history,
        operations) in one transaction, then re-derive the removed books' entity
        subtrees (scoped, not the whole scan root) so their nodes and edges are pruned
        and any sibling/ancestor derivation updated. Entity aliases, known entities and
        node overrides are left untouched — user-declared, not file-derived. Returns the
        number of books removed."""
        ids = list(book_ids)
        if not ids:
            return 0
        removal = set(ids)
        # The removed books' source folders (captured before deletion, from their book nodes) — the
        # scope the re-derive must reach. Scoped, so a single-book delete costs ~ms, not a whole-root
        # reclassify. The scoped delta prunes the removed books' now-stale nodes/edges.
        folders = {
            Path(str(sf))
            for n in self.ctx.library_graph.nodes.values()
            if n.attrs.get("book_id") in removal and (sf := n.attrs.get("source_folder"))
        }
        last = len(ids) - 1
        for i, bid in enumerate(ids):
            self.ctx.history.delete_for_book(bid, commit=False)
            self.ctx.operations.delete_for_book(bid, commit=False)
            self.ctx.books.delete(bid, commit=(i == last))  # final delete flushes the batch
        self._resync_scope(folders)
        # Organized-away books leave their file/directory skeleton behind (the re-derive keeps what
        # the graph already holds); drop the part that is gone from disk.
        self.prune_vanished_graph()
        return len(ids)

    def remove_from_library(self, book_ids: Iterable[str]) -> int:
        """Drop books from Colophon after they've been organized to their destination:
        the record + edit history + operations + graph nodes go, but their organized output
        files (and their source originals) are left on disk. Deleting files is the separate,
        independent delete-sources concern. Returns the number removed."""
        return self.cleanup_remove(book_ids)

    def remove_missing(self, book: BookUnit) -> None:
        """Delete an orphaned (missing) book record and its history/operations rows.
        The three deletes share one transaction (commit on the last) so the record and
        its satellite rows can't be left half-removed."""
        self.ctx.history.delete_for_book(book.id, commit=False)
        self.ctx.operations.delete_for_book(book.id, commit=False)
        self.ctx.books.delete(book.id)  # commits, flushing the two preceding deletes
        self._resync_scope({book.source_folder})

    def delete_corrupt_files(self, book: BookUnit) -> DeleteResult:
        """Permanently delete this book's corrupt/incomplete files (real size, no readable audio),
        drop them from the book, and re-derive its EMPTY_AUDIO finding. When nothing playable is
        left the whole book is removed (record + satellites + graph). Irreversible; the UI gates it
        behind a confirm dialog."""
        from colophon.core.classify import corrupt_source_files, empty_audio_finding
        from colophon.services.files import delete_files_from_disk, exclude

        targets = corrupt_source_files(book.source_files)
        removed = delete_files_from_disk(targets)
        removed_set = set(removed)
        errors = [f"could not delete {p.name}" for p in targets if p not in removed_set]
        for p in removed:
            exclude(book, p)

        if not book.source_files:
            self.cleanup_remove([book.id])
            return DeleteResult(files_deleted=len(removed), book_removed=True, errors=tuple(errors))

        finding = empty_audio_finding([(sf.size, sf.duration_seconds) for sf in book.source_files])
        others = [f for f in book.findings if f.code is not FindingCode.EMPTY_AUDIO]
        book.findings = others + ([finding] if finding is not None else [])
        resync_state(book, ready_threshold=self.ctx.config.review_threshold)
        book.touch()
        self.ctx.books.upsert(book)
        self._resync_scope({book.source_folder})
        return DeleteResult(files_deleted=len(removed), book_removed=False, errors=tuple(errors))

    def delete_file(self, book: BookUnit, path: Path) -> DeleteResult:
        """Permanently delete one source file from disk, drop it from `book`, and remove the book
        entirely if that was its last file. Re-derives the source scan root. Irreversible; the UI
        gates it behind a confirm dialog. `path` is one of the book's own source files, never a
        user-typed string, so there is no path-traversal surface."""
        from colophon.services.files import delete_files_from_disk, exclude

        removed = delete_files_from_disk([path])
        if not removed:
            return DeleteResult(files_deleted=0, book_removed=False,
                                errors=(f"could not delete {path.name}",))
        exclude(book, path)
        if not book.source_files:
            self.cleanup_remove([book.id])
            return DeleteResult(files_deleted=1, book_removed=True, errors=())
        book.touch()
        self.ctx.books.upsert(book)
        self._resync_scope({book.source_folder})
        self._graph_cache.clear()
        return DeleteResult(files_deleted=1, book_removed=False, errors=())

    def delete_book_from_disk(self, book: BookUnit) -> BookDeleteResult:
        """Permanently delete this book's own audio files (`book.source_files`) from disk, drop the
        book, and remove its source folder only if no audio remains anywhere under it. Targets
        exactly this book's files — never a folder-wide sweep, never a sibling book's files — so a
        duplicate book that is a loose set of files can be removed while another book in the same
        folder stays intact. Non-audio files are never deleted per-file (unattributable); they go
        only with a full-folder removal. Folder removal keeps the scan-root / within-library guards.
        A file that fails to unlink keeps the book and the folder and is surfaced as an error.
        Irreversible; the UI gates it behind a confirm."""
        folder = book.source_folder
        targets = [sf.path for sf in book.source_files]
        removed = file_ops.delete_files_from_disk(targets)
        removed_set = set(removed)
        errors = [f"could not delete {p.name}" for p in targets if p not in removed_set]
        for p in removed:
            file_ops.exclude(book, p)

        if book.source_files:  # some files could not be unlinked -> keep the book and the folder
            book.touch()
            self.ctx.books.upsert(book)
            self._resync_scope({folder})
            self._graph_cache.clear()
            return BookDeleteResult(len(removed), book_removed=False, folder_removed=False,
                                    errors=tuple(errors))

        self.cleanup_remove([book.id])  # all files gone -> drop the record (its own re-derive prunes)
        folder_removed = False
        if (self.ctx.config.scan_paths
                and folder not in set(self.ctx.config.scan_paths)
                and self.path_within_scan_paths(folder)
                and not file_ops.folder_has_audio(folder)):
            folder_removed = file_ops.delete_directory_from_disk(folder)
        self._graph_cache.clear()
        return BookDeleteResult(len(removed), book_removed=True, folder_removed=folder_removed,
                                errors=tuple(errors))

    def folder_kept_after_book_delete(self, book: BookUnit) -> bool:
        """Preview for the confirm dialog: would the book's folder survive deleting this book? True
        when the folder still holds audio that is not this book's own — a sibling book or stray audio
        remains. Uses the same on-disk audio test as the delete, so the preview never disagrees."""
        return file_ops.folder_has_audio(
            book.source_folder, frozenset(sf.path for sf in book.source_files)
        )

    def delete_directory_from_disk_path(self, folder: Path) -> bool:
        """Delete a directory from disk by path, for the Manage empty-folder cleanup. Returns True
        if it is gone afterward. The caller (the empty-folder tool) only passes folders that
        scanned as empty."""
        return file_ops.delete_directory_from_disk(Path(folder))

    def empty_folders_under_scan_paths(self) -> list[Path]:
        """Directories under the configured scan paths that hold no files, walking bottom-up so a
        directory containing only now-empty subdirs also counts. Never includes a scan root itself.
        Empty when no scan paths are configured, so a misconfigured library never offers a mass
        delete."""
        roots = list(self.ctx.config.scan_paths)
        if not roots:
            return []
        empties: list[Path] = []
        removable: set[str] = set()
        for root in roots:
            root_str = str(root)
            for dirpath, dirnames, filenames in os.walk(root, topdown=False):
                if dirpath == root_str:
                    continue  # never offer the scan root
                subdirs_all_removable = all(
                    os.path.join(dirpath, d) in removable for d in dirnames
                )
                if not filenames and subdirs_all_removable:
                    empties.append(Path(dirpath))
                    removable.add(dirpath)
        return empties

    def scan(self, roots: list[Path] | None = None, *, options: ScanOptions | None = None) -> int:
        """Convenience: preview then immediately commit. Returns the count."""
        with step("scanning the library"):
            return self.apply_scan(self.scan_preview(roots, options=options))

    def _scan_root_for_path(self, path: Path) -> Path:
        """The configured scan path that contains (or equals) `path`, else `path` itself."""
        for root in self.ctx.config.scan_paths:
            if path == root or root in path.parents:
                return root
        return path

    def _root_for(self, book: BookUnit) -> Path:
        """The configured scan root that contains `book`, for re-running local phases.
        For a book outside every scan path, fall back to its parent (best-effort one-level
        directory inference) rather than the folder itself, which would infer nothing."""
        root = self._scan_root_for_path(book.source_folder)
        return root if root != book.source_folder else book.source_folder.parent

    def invalidate(self, book: BookUnit, from_phase: Phase, *, template: str | None = None) -> None:
        """Invalidate `from_phase` forward, auto-rerun the local phases, persist.
        Deferred phases are left stale for an explicit run. `template` overrides the global
        filename template for this run (a per-operation re-identify)."""
        if not book.phases:
            ensure_phases(book)
        invalidate_from(book, from_phase)
        refresh_local(
            book,
            root=self._root_for(book),
            template=template or self.ctx.config.filename_template,
            directory_scheme=self.ctx.config.directory_scheme,
        )
        self.ctx.books.upsert(book)

    def _hydrate(self, books: list[BookUnit]) -> list[BookUnit]:
        """Seed the phase map on legacy books that have an empty `phases` dict.
        Seeding is in-memory only; the next upsert of each book will persist it."""
        for b in books:
            if not b.phases:
                ensure_phases(b)
        return books

    def books_by_state(self, state: BookState) -> list[BookUnit]:
        """Books whose derived BookState equals `state` (legacy rows hydrated)."""
        return [b for b in self._hydrate(self.ctx.books.list_all()) if b.state is state]

    def books_with_phase(self, phase: Phase, status: PhaseState) -> list[BookUnit]:
        """Books whose `phase` is in `status` (legacy rows hydrated first)."""
        return [b for b in self._hydrate(self.ctx.books.list_all())
                if state_of(b, phase) is status]

    def phase_membership(self, books: list[BookUnit]) -> dict[Phase, list[BookUnit]]:
        """Group `books` by phase: each phase maps to the subset whose phase is FRESH.
        A book appears under every FRESH phase (cumulative funnel). One pass; pure over
        the supplied list (the caller applies any folder/scope filtering)."""
        out: dict[Phase, list[BookUnit]] = {p: [] for p in Phase}
        for book in books:
            for phase in Phase:
                if state_of(book, phase) is PhaseState.FRESH:
                    out[phase].append(book)
        return out

    def _frozen_folder_partitions(self, folders: set[Path]) -> dict[str, list[list[str]]]:
        """Each folder's CURRENT grouping as an imposed partition (one filename-list per book that
        lives in it). Passed as `extra_partitions` to freeze the grouping across a targeted re-run so
        classify re-derives over the same groups instead of re-clustering. A single-book folder yields
        one group; the split is by file *name*, so a file that has since vanished on disk simply drops."""
        by_folder: dict[str, list[list[str]]] = {}
        for b in self.ctx.books.list_all():
            if b.source_folder in folders and b.source_files:
                by_folder.setdefault(str(b.source_folder), []).append(
                    [sf.path.name for sf in b.source_files])
        return by_folder

    def _resolve_rebuild(
        self, books: list[BookUnit], *, template: str | None = None,
        phases: frozenset[Phase] = frozenset(LOCAL), pregrouped: bool = False,
    ) -> list[BookUnit]:
        """Re-apply the local resolving walk for `books`' folders via the selection-scoped rebuild,
        then persist it. Reuses the exact path behind "Rescan selected": rebuild each folder's graph
        (grouping + classify_nodes + propagate_overrides + fill-down), reconcile, resolve the title,
        and refresh auto-derived (folder/filename) fields only — tag/datafile/match/manual survive
        (`_adopt_and_identify._refreshable`). `template` overrides the filename pattern for this run
        (None = the saved default). `phases` selects which local phases run (the re-run LEVEL); default
        all. `pregrouped=True` freezes each folder's current grouping (via `extra_partitions`) so a
        targeted re-run re-derives over exactly the files already grouped in each title and never
        re-clusters or re-splits. Returns the hydrated input books. Note: without `pregrouped` this
        re-resolves the whole folder, so a sibling in a multi-book folder re-derives its auto fields too.

        The selected books' auto-derived (weak folder/filename) identity is cleared first so the walk
        re-derives it from scratch — "clear auto-derived only, then re-run". Hard identity
        (tag/datafile/match/manual) and every sibling are untouched."""
        # Reload each book fresh from the store: the caller may pass objects captured before a
        # reclassify/edit that has since persisted (e.g. set_node_classification upserts a manual
        # author). Clearing+upserting a stale object here would clobber that persisted identity
        # before the rebuild runs, so a reclassify would not survive the re-run.
        hydrated = self._hydrate([self.get_book(b.id) or b for b in books])
        # Freeze the grouping BEFORE clearing weak identity (both read the stored source_files).
        extra = (self._frozen_folder_partitions({b.source_folder for b in hydrated})
                 if pregrouped else None)
        if Phase.IDENTIFY in phases:
            for book in hydrated:
                _clear_weak_identity(book)
                self.ctx.books.upsert(book)
        options = ScanOptions(
            scope=ScanScope.REFRESH,
            phases=phases,
            book_ids={b.id for b in hydrated},
        )
        plan = self.scan_preview(options=options, template=template, extra_partitions=extra)
        self.apply_scan(plan)
        return hydrated

    def rerun_book_pipeline(self, books: list[BookUnit], from_level: Phase) -> RerunResult:
        """Re-run the local pipeline from `from_level` forward over each title's ALREADY-GROUPED files
        — targeted and pregrouped. It runs the full disk-scan flow (so grouping-classification, title
        resolution, and confidence all run exactly as a Rebuild would) but imposes each folder's
        current grouping as a partition, so the title's files stay a fixed unit: nothing re-clusters,
        re-splits, or absorbs a sibling. A grouped file that has vanished on disk drops out (disk is
        truth) and surfaces via the usual missing-file findings. `from_level` picks the depth —
        SEARCH re-reads the files, CATEGORIZE re-classifies them, IDENTIFY re-derives identity — each
        running the chain forward from there. Mirrors `rerun_phase`'s downstream cascade."""
        if from_level not in LOCAL:
            raise NotImplementedError(f"pregrouped re-run only covers local phases, not {from_level.value}")
        # CATEGORIZE always runs so the folder scan reconstitutes the frozen multi-book split (skipping
        # it collapses a multi-book folder into one); IDENTIFY always re-derives. SEARCH is the real
        # toggle: from SEARCH re-reads the files off disk, otherwise the cached files are reused.
        phases = frozenset({Phase.CATEGORIZE, Phase.IDENTIFY}
                           | ({Phase.SEARCH} if from_level is Phase.SEARCH else set()))
        hydrated = self._resolve_rebuild(books, phases=phases, pregrouped=True)
        staled: set[Phase] = set()
        failed = 0
        for book in hydrated:
            reloaded = self.get_book(book.id) or book
            book_staled = [p for p in phases_from(from_level)[1:]
                           if state_of(reloaded, p) is not PhaseState.PENDING
                           and invalidates(from_level, p)]
            if book_staled:
                for p in book_staled:
                    mark(reloaded, p, PhaseState.STALE)
                resync_state(reloaded, ready_threshold=self.ctx.config.review_threshold)
                self.ctx.books.upsert(reloaded)
                staled.update(book_staled)
            if state_of(reloaded, from_level) is PhaseState.FAILED:
                failed += 1
        return RerunResult(
            ran=from_level, book_count=len(hydrated), staled=frozenset(staled), failed=failed,
        )

    def rerun_phase(self, books: list[BookUnit], phase: Phase) -> RerunResult:
        """Re-run `phase` for each book and report the cascade.

        IDENTIFY re-applies the full folder-scoped resolving walk (grouping + graph
        classification + node_overrides + identity) via the selection-scoped rebuild, so a manual
        reclassify feeds identification and auto-derived fields re-derive; tag/datafile/match/manual
        survive. It re-resolves the whole folder (siblings re-derive their auto fields).

        SEARCH and CATEGORIZE take the shallow per-book path (cascade-invalidate + auto-rerun via
        invalidate()); downstream deferred phases are left stale for their own explicit re-run.
        Deferred phases are not wired here and raise NotImplementedError. `RerunResult.staled` is the
        union of downstream phases left stale across the selection."""
        if phase not in LOCAL:
            raise NotImplementedError(f"re-run not yet wired for deferred phase {phase.value}")
        if phase is Phase.IDENTIFY:
            hydrated = self._resolve_rebuild(books)
            staled: set[Phase] = set()
            failed = 0
            for book in hydrated:
                reloaded = self.get_book(book.id) or book
                # The rebuild re-ran IDENTIFY but left prior downstream deferred phases (match/tag/
                # organize) as they were. Cascade-stale them exactly as the shallow path's
                # invalidate_from does: every dependent phase that actually ran (not PENDING) is
                # re-queued so a genuine identity change re-matches. resync_state then refreshes the
                # derived BookState, and we upsert once per book.
                book_staled = [p for p in phases_from(phase)[1:]
                               if state_of(reloaded, p) is not PhaseState.PENDING
                               and invalidates(phase, p)]
                if book_staled:
                    for p in book_staled:
                        mark(reloaded, p, PhaseState.STALE)
                    resync_state(reloaded, ready_threshold=self.ctx.config.review_threshold)
                    self.ctx.books.upsert(reloaded)
                    staled.update(book_staled)
                if state_of(reloaded, phase) is PhaseState.FAILED:
                    failed += 1
            return RerunResult(
                ran=phase, book_count=len(hydrated), staled=frozenset(staled), failed=failed,
            )
        shallow_staled: set[Phase] = set()
        failed = 0
        for book in books:
            self.invalidate(book, phase)
            shallow_staled |= {p for p in phases_from(phase)[1:]
                               if state_of(book, p) is PhaseState.STALE}
            if state_of(book, phase) is PhaseState.FAILED:
                failed += 1
        return RerunResult(
            ran=phase, book_count=len(books), staled=frozenset(shallow_staled), failed=failed,
        )

    def reidentify(self, books: list[BookUnit], *, template: str | None = None) -> int:
        """Re-identify `books` by re-applying the full folder-scoped resolving walk with `template`
        (default: the global filename template) — grouping + graph classification + node_overrides +
        identity. Auto-derived (folder/filename) fields re-derive from the chosen pattern; hard
        fields (tag/datafile/match/manual) are preserved. A supplied `template` is added to the
        recent-template history; the global default is unchanged. Returns the number re-identified.
        Re-resolves the whole folder, so a sibling in a multi-book folder re-derives its auto
        fields too."""
        hydrated = self._resolve_rebuild(books, template=template)
        if template:
            self.record_filename_template(template)
        return len(hydrated)

    def reevaluate_scope(self, book: BookUnit) -> ResolveResult:
        """Book scope re-evaluate: clear the book's weak (auto-derived) identity, re-read its files
        and re-derive it in frozen folder context via the resolve service, persist the plan, and
        return the result (including the on-disk change report). In book scope the id is stable (it
        keys on source_folder, which does not move), but the caller should navigate to
        result.plan.units rather than assume — a later re-cluster slice can re-key.
        Composes: clear -> resolve_scope -> apply_scan."""
        fresh = self.get_book(book.id) or book
        _clear_weak_identity(fresh)
        result = resolve_scope(
            self.ctx.books, fresh,
            root=self._root_for(fresh),
            template=self.ctx.config.filename_template,
            directory_scheme=self.ctx.config.directory_scheme,
        )
        self.apply_scan(result.plan)
        self._graph_cache.clear()
        return result

    def reevaluate_folder(self, folder: Path) -> ResolveResult:
        """Folder scope re-evaluate: re-read and re-derive every book in `folder`, re-clustering it
        in context (a multi-book folder may split/merge), scoped to the folder — it walks only the
        folder, never the scan root. Clears weak identity first so auto fields re-derive from
        scratch (hard/manual survive). Returns the plan + a file-level change report. Book ids can
        change (a re-cluster re-keys), so the report and any navigation are file/plan based."""
        return self._reevaluate_book_ids(list(self.ctx.books.ids_in_folder(Path(folder))))

    def _reevaluate_book_ids(self, ids: list[str]) -> ResolveResult:
        """Shared re-derive core for folder/entity scope: re-read and re-derive the given books in
        folder context (re-cluster), scoped to their folders — never the scan root. Clears weak
        identity first (hard/manual survive). Empty ids is a no-op: an empty book_ids set would take
        scan_preview's unscoped branch and full-scan every scan path — the exact bug this feature
        prevents."""
        if not ids:
            return ResolveResult(plan=ScanPlan(), changes=FileChanges())
        books = [b for b in (self.get_book(i) for i in ids) if b is not None]
        prior_files = [sf for b in books for sf in b.source_files]
        for b in books:
            _clear_weak_identity(b)
            self.ctx.books.upsert(b)
        options = ScanOptions(
            scope=ScanScope.REFRESH, phases=frozenset(LOCAL), book_ids=set(ids),
        )
        plan = self.scan_preview(options=options)
        self.apply_scan(plan)
        self._graph_cache.clear()
        post_files = [sf for b in plan.units for sf in b.source_files]
        return ResolveResult(plan=plan, changes=aggregate_file_changes(prior_files, post_files))

    def reevaluate_entity(self, kind: str, name: str) -> ResolveResult:
        """Entity scope re-evaluate: re-read and re-derive every book under an author/series/
        franchise, re-clustering each of their folders in context. Disk-truth is file-level +
        re-clustering + weak identity; hard identity (tags/manual/match) is authoritative and
        preserved, so a book leaves the entity via re-clustering or changed weak evidence, not by
        overwriting an embedded tag. Scoped to those books' folders only; everything else is frozen.
        An unknown/renamed entity resolves to no books and is a no-op."""
        tree = self.library_tree()
        key = _name_key(name)
        books: list[BookUnit] = []
        if kind == "author":
            for a in tree.authors:
                if _name_key(a.name) == key:
                    books = [b for s in a.series for b in s.books] + list(a.standalone)
                    break
        elif kind == "series":
            for s in tree.series:
                if _name_key(s.name) == key:
                    books = list(s.books)
                    break
        elif kind == "franchise":
            for f in tree.franchises:
                if _name_key(f.name) == key:
                    books = list(f.books)
                    break
        ids = list(dict.fromkeys(b.id for b in books))  # de-dup: a book can appear via >1 series
        return self._reevaluate_book_ids(ids)

    def reidentify_from_cache(self) -> RecomputeSummary:
        """Re-identify every stored book from its cached `SourceFile.tags` (Slice-A cache; falls
        back to a disk read only where a book has no cache), then re-derive the graph exactly as a
        recompute does. Mirrors `reidentify()` semantics but library-wide and from cache: each book's
        WEAK (folder/filename) identity is cleared so it re-derives from the cache, while hard
        tag/datafile/match/manual identity survives. The back half reclassifies, fills author/series
        down, and re-stamps confidence / title-corroboration verdict / findings / BookState. The
        audio files are not re-read (cached tags serve CATEGORIZE/IDENTIFY); it still reads any
        datafile sidecar, so it is not literally disk-free. The full-disk counterpart is Scan then
        Rebuild. A book whose file vanished and has no cache is logged by `run_local_phases` and left
        unchanged.
        Returns the review-movement summary the dialog shows; `updated` counts books whose
        derivation fingerprint (title/authors/franchise/year/identity_confidence/verdict/state)
        changed across the whole operation — front-half reconcile or back-half re-derive."""
        cfg = self.ctx.config
        pattern = compile_template(cfg.filename_template)
        scheme = parse_scheme(cfg.directory_scheme)

        def _fp(b: BookUnit) -> tuple:
            # The derivation fields a user would call "changed": reconcile fields + graph stamps.
            return (b.title, tuple(b.authors), b.franchise, b.publish_year,
                    round(b.identity_confidence, 3), b.title_corroboration, b.state)

        snapshot = self.ctx.books.list_all()
        before_fp = {b.id: _fp(b) for b in snapshot}
        before_state = {b.id: b.state for b in snapshot}
        with step("Re-identifying from cached tags"):
            # Front half: refresh each book's fields from the cache, in place. Persist ALL with one
            # commit so the back half (which reads the store, not these objects) sees the results.
            books = self.ctx.books.list_all()
            for i, book in enumerate(books):
                _clear_weak_identity(book)
                run_local_phases(
                    book, frozenset({Phase.CATEGORIZE, Phase.IDENTIFY}), force=True,
                    root=self._root_for(book),
                    pattern=pattern, scheme=scheme)
                book.touch()
                self.ctx.books.upsert(book, commit=(i == len(books) - 1))
            # Back half: identical to a recompute — reclassify + re-stamp + write back movers.
            self._resync_roots(set(cfg.scan_paths))
        after = {b.id: b for b in self.ctx.books.list_all()}
        updated = sum(1 for i, fp in before_fp.items()
                      if i in after and _fp(after[i]) != fp)
        into = sum(1 for i, b in after.items()
                   if b.state is BookState.NEEDS_REVIEW
                   and before_state.get(i) is not BookState.NEEDS_REVIEW)
        out = sum(1 for i, s in before_state.items()
                  if s is BookState.NEEDS_REVIEW
                  and (i not in after or after[i].state is not BookState.NEEDS_REVIEW))
        return RecomputeSummary(updated=updated, into_review=into, out_of_review=out)

    def clear_cached_tags(self) -> int:
        """Drop every cached `SourceFile.tags` so the next scan/re-identify re-extracts from disk.
        Returns the number of books cleared."""
        cleared = 0
        for book in self.ctx.books.list_all():
            if any(sf.tags is not None for sf in book.source_files):
                book.source_files = [sf.model_copy(update={"tags": None}) for sf in book.source_files]
                self.ctx.books.upsert(book)
                cleared += 1
        return cleared

    def plan_repairs(self) -> list[RepairRow]:
        """Scan the library for the trust-inverting author repair (a title-shaped author replaced by
        the folder's author) and return the proposed changes for preview. Pure over the persisted
        books + the configured directory scheme — no graph, no disk. Title cleaning is automatic
        (repair_fields), not previewed; a title contradiction we can't confidently clean stays
        flagged for a human to Match."""
        from colophon.core.metadata_quality import is_title_shaped_author
        scheme = parse_scheme(self.ctx.config.directory_scheme)
        rows: list[RepairRow] = []
        for book in self.ctx.books.list_all():
            if len(book.authors) == 1 and is_title_shaped_author(book.authors[0], book.title):
                author = infer_from_path(book.source_folder, self._root_for(book), scheme).get("author")
                if author and author != book.authors[0]:
                    rows.append(RepairRow(
                        book_id=book.id, field="author", before=book.authors[0],
                        after=author, kind="title_shaped_author"))
        return rows

    def apply_repairs(self, rows: list[RepairRow]) -> str:
        """Apply the given repair rows as one undoable batch of MANUAL edits, then re-derive the
        affected books. Returns the batch id (undo via undo())."""
        by_book: dict[str, dict[str, str | None]] = {}
        for r in rows:
            by_book.setdefault(r.book_id, {})[r.field] = r.after
        items: list[tuple[BookUnit, dict[str, str | None], str]] = []
        for book_id, updates in by_book.items():
            book = self.get_book(book_id)
            if book is not None:
                items.append((book, updates, Provenance.MANUAL.value))
        batch = bulk_apply_fields(self.ctx.books, self.ctx.history, items)
        self._resync_books([book for book, _, _ in items])
        return batch

    # --- dashboard ---
    @timed("dashboard_stats")
    def dashboard_stats(self) -> dict[str, int]:
        books = self._hydrate(self.ctx.books.list_all())
        stats = {"total": len(books)}
        for state in BookState:
            stats[state.value] = sum(1 for b in books if b.state == state)
        return stats

    def get_book(self, book_id: str) -> BookUnit | None:
        book = self.ctx.books.get(book_id)
        return self._hydrate([book])[0] if book is not None else None

    def resolve_detail_target(self, original: BookUnit) -> str | None:
        """Which book the detail pane should show after a re-run that may have re-resolved
        `original`'s folder: `original` if its id survived (the common single-book case), else the
        current book in its folder whose source files overlap `original`'s most (a multi-book
        re-group that churned the id), else None (the book genuinely no longer exists)."""
        if self.ctx.books.get(original.id) is not None:
            return original.id
        want = {sf.path for sf in original.source_files}
        best_id: str | None = None
        best_overlap = 0
        for book_id in self.ctx.books.ids_in_folder(original.source_folder):
            book = self.ctx.books.get(book_id)
            if book is None:
                continue
            overlap = len({sf.path for sf in book.source_files} & want)
            if overlap > best_overlap:
                best_id, best_overlap = book_id, overlap
        return best_id

    def graph_search(self, query: str) -> list[dict]:
        """Focal candidates for the explorer search box: [{id, label, kind}]."""
        return graph_inspect_svc.search(self.ctx.library_graph, self.ctx.books, query)

    def graph_neighborhood(
        self, focal_id: str, *, hops: int = 1, hidden: frozenset[str] = frozenset()
    ) -> dict:
        """The ECharts options + omitted count for `focal_id`'s `hops`-hop neighborhood (chart only;
        the focal details are a separate `graph_inspect` call)."""
        return graph_inspect_svc.neighborhood_view(
            self.ctx.library_graph, self.ctx.books, focal_id, depth=hops, hidden=hidden)

    def graph_inspect(self, focal_id: str):
        """The per-kind inspect read-model for the panel (rows, linked folders, files, provenance,
        links)."""
        return graph_inspect_svc.inspect(self.ctx.library_graph, self.ctx.books, focal_id)

    async def book_cover(self, book_id: str, *, thumb: bool = False) -> tuple[bytes, str] | None:
        """A book's cover image as (bytes, mime): the cached file if present, else
        fetched from `cover_url` and cached for next time. With `thumb`, serve a
        small downscaled JPEG (for the list/navigator rows) instead of the
        full-size image, falling back to full if it can't be thumbnailed. None when
        the book has no cover or the fetch fails."""
        book = self.get_book(book_id)
        if book is None:
            return None
        source = None
        if book.cover_path and book.cover_path.exists():
            source = book.cover_path
        elif book.cover_url:
            source = await ensure_cached_cover(book, dest_dir=book.source_folder)
            if source is not None:
                self.ctx.books.upsert(book)  # remember the cache location
        if source is None:
            return None
        if thumb:
            tn = await asyncio.to_thread(thumbnail_bytes, source)
            if tn is not None:
                return tn
        return source.read_bytes(), mime_for_suffix(source)

    def book_audio_path(self, book_id: str, file_index: int) -> Path | None:
        """The on-disk path of a book's `file_index`-th source file, for streaming
        an audio preview. None when the book is unknown or the index is out of
        range. The path comes from the book's own `source_files`, never from a
        user-supplied string, so there is no path-traversal surface."""
        book = self.get_book(book_id)
        if book is None:
            return None
        if file_index < 0 or file_index >= len(book.source_files):
            return None
        return book.source_files[file_index].path

    async def ensure_cover_cached(self, book: BookUnit) -> None:
        """Cache the book's cover_url into cover_path (if not already cached) so a
        synchronous encode can embed it. No-op when a cached cover exists or there
        is no cover_url."""
        if book.cover_path and book.cover_path.exists():
            return
        path = await ensure_cached_cover(book, dest_dir=book.source_folder)
        if path is not None:
            self.ctx.books.upsert(book)

    def set_cover_url(self, book: BookUnit, url: str) -> None:
        """Point the book at a new cover URL, clearing any cached file so the new
        image is fetched + served on demand."""
        book.cover_url = (url or "").strip() or None
        book.cover_path = None
        book.touch()
        self.ctx.books.upsert(book)

    def set_cover_upload(
        self, book: BookUnit, data: bytes, filename: str | None = None
    ) -> CoverSetResult:
        """Write an uploaded JPEG/PNG to the book's folder as cover.<ext> and use
        it (clearing cover_url). Rejects non-image bytes."""
        ext = _detect_image_ext(data)
        if ext is None:
            return CoverSetResult(ok=False, error="Not a JPEG or PNG image")
        # Per-book name (not a folder-shared "cover.<ext>") so clustered books that
        # share this folder don't overwrite each other's uploaded cover.
        path = book.source_folder / f"cover-{book.id}{ext}"
        try:
            book.source_folder.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        except OSError as e:
            logger.warning(f"writing cover to {path} failed: {e}")
            return CoverSetResult(ok=False, error="Could not write cover file")
        book.cover_path = path
        book.cover_url = None
        book.touch()
        self.ctx.books.upsert(book)
        return CoverSetResult(ok=True)

    def set_abridged(self, book: BookUnit, value: bool | None) -> None:
        """Set the abridged flag directly (None = unknown) and persist. Not part of
        the undoable field history."""
        book.abridged = value
        book.touch()
        self.ctx.books.upsert(book)

    async def cover_candidates(self, book: BookUnit) -> list[str]:
        """Distinct cover URLs from a match search, best-ranked first."""
        out: list[str] = []
        seen: set[str] = set()
        for r in await self.get_matches(book):
            if r.cover_url and r.cover_url not in seen:
                seen.add(r.cover_url)
                out.append(r.cover_url)
        return out

    def clear_cover(self, book: BookUnit) -> None:
        """Remove the book's cover (both URL and cached file reference)."""
        book.cover_url = None
        book.cover_path = None
        book.touch()
        self.ctx.books.upsert(book)

    def upgrade_legacy_findings(self) -> int:
        """Give conflict findings stored before findings carried structure their field, disputed
        value and folder value, so the one-click fix is offered without a rescan; drop findings from
        a retired check that nothing can clear. A finding whose wording changed keeps its dismissal:
        the acknowledgement moves to the new key. Idempotent (an up-to-date library writes nothing);
        returns the number of books updated."""
        updated = 0
        for book in self.ctx.books.list_all():
            findings: list[Finding] = []
            renamed: dict[str, str | None] = {}   # old key -> new key, or None when dropped
            for finding in book.findings:
                upgraded = upgrade_legacy_conflict(finding)
                if upgraded is None:
                    renamed[finding.key] = None
                    continue
                if upgraded.key != finding.key:
                    renamed[finding.key] = upgraded.key
                findings.append(upgraded)
            if findings == book.findings:
                continue
            acks = []
            for key in book.acknowledged_findings:
                new = renamed.get(key, key)
                if new is not None and new not in acks:
                    acks.append(new)
            book.findings, book.acknowledged_findings = findings, acks
            self.ctx.books.upsert(book)
            updated += 1
        return updated

    def dedupe_colliding_covers(self) -> int:
        """One-time repair for covers cached before the fix that keyed the cache file
        on the folder. Clustered books that share a source folder all wrote to the same
        `cover.<ext>`, so any cover_path value held by more than one book is a collision:
        all but one book points at the wrong image. Clear cover_path on every book whose
        cover_path is shared, so each re-fetches its own cover_url into its per-book path.
        A shared cover with no cover_url loses an already-incorrect image. Idempotent —
        once healed, per-book paths are unique and this writes nothing. Returns the count
        cleared."""
        books = self.ctx.books.list_all()
        counts = Counter(str(b.cover_path) for b in books if b.cover_path is not None)
        shared = {p for p, n in counts.items() if n > 1}
        stale = [b for b in books if b.cover_path is not None and str(b.cover_path) in shared]
        for i, book in enumerate(stale):
            book.cover_path = None
            book.touch()
            self.ctx.books.upsert(book, commit=(i == len(stale) - 1))
        return len(stale)

    def unreachable_alias_keys(self) -> list[tuple[str, str]]:
        """Stored alias keys the current tokenizer can no longer produce, so nothing will ever
        match them.

        A key is reachable when re-keying it through `normalize_key` is a fixed point: some
        string exists today that would still produce it. A row still carrying a raw apostrophe
        ("o'brien", from a normalize_key era that never stripped punctuation) is not — the
        current tokenizer strips apostrophes, so it yields "obrien" instead, and the row is dead
        weight nothing will ever hit again. Note this is a narrower net than "was this row
        written under the old apostrophe-as-space rule": that rule's own output ("o brien") is
        still a fixed point today, because a literal two-word name like "O Brien" also keys
        there — so it stays unflagged rather than risk a false positive.

        Reports only. It cannot repair: the original alias text was never stored, so any rewrite
        would be a guess at which entity the user meant."""
        return [(kind, key) for kind, key in self.ctx.aliases.all() if normalize_key(key) != key]

    def unreachable_franchise_keys(self) -> list[str]:
        """Same detector as `unreachable_alias_keys`, for user-declared franchise keys
        (`KnownFranchiseRepo`). Shares the same fixed-point test and the same "report, never
        repair" reasoning: the original franchise text was never stored either."""
        return [key for key in self.ctx.franchises.all() if normalize_key(key) != key]

    def books_all(self) -> list[BookUnit]:
        """All persisted books (used by callers that need the full set)."""
        return self.ctx.books.list_all()

    def _distinct(self, kind: str, project: Callable[[BookUnit], Iterable[str]]) -> list[str]:
        """Sorted distinct values projected from every book (editor autocomplete), memoized per
        `kind` against the book-store generation so repeated detail-pane opens don't rescan the
        whole library. The cached list is read-only (callers must not mutate it)."""
        gen = self.ctx.books.generation
        cached = self._distinct_cache.get(kind)
        if cached is not None and cached[0] == gen:
            return cached[1]
        values = sorted({v for b in self.ctx.books.list_all() for v in project(b)})
        self._distinct_cache[kind] = (gen, values)
        return values

    def known_authors(self) -> list[str]:
        """Distinct author names across the library, sorted (editor autocomplete)."""
        return self._distinct("authors", lambda b: b.authors)

    def known_series(self) -> list[str]:
        """Distinct series names across the library, sorted (editor autocomplete)."""
        return self._distinct("series", lambda b: (s.name for s in b.series))

    def genre_policy(self) -> GenrePolicy:
        """Build the active genre policy from config."""
        return GenrePolicy(
            mapping=self.ctx.config.genre_mapping,
            accepted=self.ctx.config.accepted_genres,
            whitelist_enabled=self.ctx.config.genre_whitelist_enabled,
        )

    def known_genres(self) -> list[str]:
        """Distinct genre names across the library, sorted (editor autocomplete)."""
        return self._distinct("genres", lambda b: b.genres)

    @timed("catalog_entries")
    def catalog_entries(self, kind: str) -> list[CatalogEntry]:
        """Distinct values of `kind` across the whole library, with usage counts."""
        return list_entries(self.ctx.books.list_all(), kind)

    def _catalog_apply(self, kind: str, mapping: dict[str, str | None]) -> CatalogResult:
        affected, batch_id = apply_catalog_mapping(self.ctx.books, self.ctx.history, kind, mapping)
        return CatalogResult(affected_count=len(affected), affected_ids=affected, batch_id=batch_id)

    def rename_catalog_entry(self, kind: str, old: str, new: str) -> CatalogResult:
        return self._catalog_apply(kind, {old: new})

    def merge_catalog_entries(self, kind: str, sources: list[str], target: str) -> CatalogResult:
        return self._catalog_apply(kind, {s: target for s in sources})

    _SEPARATE_NAMES = "separate_names"   # app_state key: the merge suggestions the user turned down

    def merge_suggestions(self, kind: str) -> list[MergeSuggestion]:
        """Catalog entries of `kind` that look like one name written two ways, minus those the user
        keeps separate. Confirm one with `merge_catalog_entries(kind, names, target)`."""
        return suggest_merges(self.ctx.books.list_all(), kind, self._separate_names())

    def dismiss_merge_suggestion(self, key: str) -> None:
        """Keep a suggestion's names separate. Another form of the name asks again."""
        self.ctx.state.set(self._SEPARATE_NAMES, json.dumps(sorted({*self._separate_names(), key})))

    def _separate_names(self) -> set[str]:
        return set(json.loads(self.ctx.state.get(self._SEPARATE_NAMES) or "[]"))

    def delete_catalog_entry(self, kind: str, name: str) -> CatalogResult:
        return self._catalog_apply(kind, {name: None})

    def known_tags(self) -> list[str]:
        """Distinct tag names across the library, sorted (editor autocomplete)."""
        return self._distinct("tags", lambda b: b.tags)

    # --- workspace navigator ---
    @timed("library_tree")
    def library_tree(self) -> LibraryTree:
        """Group all books into the entity-model tree, read from the maintained graph
        (`ctx.library_graph`). Conservative: `all_books` comes from `ctx.books`, so a book
        the graph hasn't placed still shows (in All) rather than vanishing."""
        key = (
            self.ctx.books.generation,
            self.ctx.aliases.generation,
            self.ctx.library_graph.generation,
        )
        if self._tree_cache is not None and self._tree_cache[0] == key:
            return self._tree_cache[1]
        books = self._hydrate(self.ctx.books.list_all())
        books_by_id = {b.id: b for b in books}
        aliases = self.ctx.aliases.all()
        entity_graph = entity_graph_from_records(self.ctx.library_graph, books_by_id, aliases=aliases)
        tree = build_library_tree(books, aliases=aliases, entity_graph=entity_graph)
        self._tree_cache = (key, tree)
        return tree

    def library_tree_warm(self) -> bool:
        """True when the memoized library tree is valid for the current generation
        key, so the caller can build synchronously instead of deriving off-thread."""
        key = (
            self.ctx.books.generation,
            self.ctx.aliases.generation,
            self.ctx.library_graph.generation,
        )
        return self._tree_cache is not None and self._tree_cache[0] == key

    def navigator_view(self, book_ids: set[str] | None = None) -> LibraryTree:
        """The navigator tree narrowed to `book_ids` (the books currently visible in the list), or
        the full tree when None. The query seam: the UI passes the shared filter's match set so the
        navigator and the book list always show the same subset. Reads the memoized `library_tree`,
        so narrowing never triggers a rebuild; the in-memory filter can move to a SQL/indexed query
        later without a UI change."""
        return filter_library_tree(self.library_tree(), book_ids)

    def list_directory(self, path: Path) -> DirectoryListing:
        """List a directory's immediate children: subdirs first, then files.

        Returns an empty listing if the path is absent or not a directory."""
        if not path.is_dir():
            return DirectoryListing(path=path, entries=[])
        try:
            children = list(path.iterdir())
        except OSError:
            return DirectoryListing(path=path, entries=[])
        dirs = sorted((c for c in children if c.is_dir()), key=lambda c: c.name.casefold())
        files = sorted((c for c in children if c.is_file()), key=lambda c: c.name.casefold())
        entries = [DirEntry(path=c, name=c.name, is_dir=True, is_audio=False) for c in dirs]
        entries += [
            DirEntry(path=c, name=c.name, is_dir=False, is_audio=is_audio_file(c)) for c in files
        ]
        return DirectoryListing(path=path, entries=entries)

    # --- editing / undo ---
    # NOTE: colophon does not write metadata.json — that file is AudiobookShelf's domain.
    # `adapters.sidecar.write_datafile_sidecar` is kept for a future, explicit "export to ABS"
    # utility, but is deliberately not called as an edit-time side effect anymore.
    def edit_field(self, book: BookUnit, field: str, value: str | None) -> str:
        batch = set_field_value(self.ctx.books, self.ctx.history, book, field, value)
        self.invalidate(book, Phase.TAG)
        return batch

    def save_fields(self, book: BookUnit, updates: dict[str, str | None]) -> str:
        """Apply manual metadata edits to `book` in one batch and re-sync its
        datafile sidecar. Returns the batch id (undoable via undo)."""
        batch = apply_fields(
            self.ctx.books, self.ctx.history, book, updates, provenance=Provenance.MANUAL.value
        )
        self.invalidate(book, Phase.TAG)
        self._resync_books([book])
        return batch

    # --- filename parsing (interactive, FR-1.x) ---
    def book_filename(self, book: BookUnit) -> str:
        """The name used for template parsing: the first source file's filename,
        falling back to the source folder's name when no files are recorded."""
        if book.source_files:
            return book.source_files[0].path.name
        return book.source_folder.name

    def embedded_tags(self, book: BookUnit) -> EmbeddedTags | None:
        """The tags embedded in the book's first source file, so the UI can show what the files
        actually carry alongside what we detected. Returns None when the book has no source files
        on disk (identity then comes wholly from the folder/filename).

        Served from the per-file cache SEARCH populated (see tag-cache) and only read from disk
        for a file that has none: remap-from-embedded asks this once per selected book, and a
        disk read per book is minutes of blocked event loop across a large selection.
        """
        from colophon.adapters.audio import read_audio_metadata

        for sf in book.source_files:
            if sf.tags is not None:
                return sf.tags
            if sf.path.exists():
                try:
                    return read_audio_metadata(sf.path)[1]
                except (OSError, ValueError) as exc:
                    logger.warning(f"could not read embedded tags from {sf.path}: {exc}")
                    return None
        return None

    def preview_filename_parse(self, book: BookUnit, template: str) -> dict[str, str]:
        """Parse `book`'s filename with `template`. Raises ValueError when the
        template is malformed; returns {} when the filename does not match."""
        pattern = compile_template(template)
        return parse_filename(pattern, self.book_filename(book)) or {}

    def filename_parse_updates(
        self, book: BookUnit, template: str, fields: set[str]
    ) -> dict[str, str]:
        """The field updates applying `template` to `book` would actually make,
        limited to `fields`: parsed, non-empty values, with `sequence` dropped
        unless the book will have a series (set_field no-ops a sequence with no
        series name). Ordered so series precedes sequence. The single source of
        truth shared by the parse preview and apply, so they cannot drift."""
        parsed = self.preview_filename_parse(book, template)
        updates = {k: v for k, v in parsed.items() if k in fields and v}
        if "sequence" in updates and "series" not in updates and not book.series:
            del updates["sequence"]
        return dict(sorted(updates.items(), key=lambda kv: kv[0] != "series"))

    def apply_filename_parse(
        self, books: list[BookUnit], template: str, fields: set[str]
    ) -> int:
        """Parse each book's filename with `template` and write the chosen `fields`
        under "filename" provenance. Each book's change is its own undoable batch.
        Returns the number of books that received at least one real field change.
        Raises ValueError on a malformed template (validated before any writes)."""
        compile_template(template)  # validate up front; raises on bad placeholders
        written: list[BookUnit] = []
        for book in books:
            updates = self.filename_parse_updates(book, template, fields)
            if not updates:
                continue
            apply_fields(
                self.ctx.books, self.ctx.history, book, updates,
                provenance=Provenance.FILENAME.value,
            )
            written.append(book)
        if written:
            self._resync_books(written)
        return len(written)

    def _push_history(self, items: list, value: object) -> None:
        """Move `value` to the front (dedup), cap the list, and persist the config."""
        if value in items:
            items.remove(value)
        items.insert(0, value)
        del items[PATTERN_HISTORY_CAP:]
        save_config(self.ctx.config, self.ctx.config_path)

    def _remove_history(self, items: list, value: object) -> None:
        if value in items:
            items.remove(value)
            save_config(self.ctx.config, self.ctx.config_path)

    def record_filename_template(self, template: str) -> None:
        """Record a used filename template at the front of the capped history."""
        t = template.strip()
        if t:
            self._push_history(self.ctx.config.recent_filename_templates, t)

    def record_directory_scheme(self, scheme: str) -> None:
        """Record a used directory scheme at the front of the capped history."""
        s = scheme.strip()
        if s:
            self._push_history(self.ctx.config.recent_directory_schemes, s)

    def record_organize_pattern(self, folder: str, file: str) -> None:
        """Record a used organize folder+file pair at the front of the capped history."""
        folder, file = folder.strip(), file.strip()
        if folder or file:
            self._push_history(
                self.ctx.config.recent_organize_patterns, OrganizePattern(folder=folder, file=file)
            )

    def remove_filename_template(self, template: str) -> None:
        self._remove_history(self.ctx.config.recent_filename_templates, template)

    def remove_directory_scheme(self, scheme: str) -> None:
        self._remove_history(self.ctx.config.recent_directory_schemes, scheme)

    def remove_organize_pattern(self, folder: str, file: str) -> None:
        self._remove_history(
            self.ctx.config.recent_organize_patterns, OrganizePattern(folder=folder, file=file)
        )

    def clear_pattern_history(self) -> None:
        """Empty all three pattern histories and persist."""
        self.ctx.config.recent_filename_templates.clear()
        self.ctx.config.recent_directory_schemes.clear()
        self.ctx.config.recent_organize_patterns.clear()
        save_config(self.ctx.config, self.ctx.config_path)

    def move_file(self, book: BookUnit, path: Path, delta: int) -> None:
        """Move a file up (delta=-1) or down (delta=+1) in the book's order."""
        paths = [sf.path for sf in book.source_files]
        if path not in paths:
            return
        i = paths.index(path)
        j = max(0, min(len(paths) - 1, i + delta))
        if i == j:
            return
        paths[i], paths[j] = paths[j], paths[i]
        file_ops.reorder(book, paths)
        book.touch()
        self.ctx.books.upsert(book)

    def move_files_to_edge(self, book: BookUnit, paths: list[Path], edge: str) -> None:
        """Send a selection of the book's files to the top or bottom, as a block.

        The batch counterpart to `move_file`: reordering a 193-file book with single-position swaps
        is a manual insertion sort, quadratic in clicks.
        """
        file_ops.move_to_edge(book, paths, edge)
        book.touch()
        self.ctx.books.upsert(book)

    def exclude_file(self, book: BookUnit, path: Path) -> None:
        """Remove a file from the book's source list (does not delete it from disk)."""
        file_ops.exclude(book, path)
        book.touch()
        self.ctx.books.upsert(book)

    def _active_findings(self, book: BookUnit) -> list[Finding]:
        """Findings not dismissed via acknowledge, excluding the ones retired from the user-facing
        surface (e.g. LOOSE_IN_AUTHOR — the normal loose-file-in-author layout)."""
        return active_findings(book)

    _QUEUE_MEMO_MAX = 32  # distinct filter sets remembered per generation

    def _queue_memo[T](self, view: tuple, books: list[BookUnit] | None,
                       build: Callable[[list[BookUnit]], T]) -> T:
        """Memoize a queue view on the inputs it reads: the book store (states, findings, scores),
        the maintained graph (folder kinds), the scan paths (cause roots), and which books were
        asked about. Any write bumps a generation, which drops every entry."""
        gen = (self.ctx.books.generation, self.ctx.library_graph.generation,
               tuple(str(p) for p in self.ctx.config.scan_paths))
        if gen != self._queue_cache_gen or len(self._queue_cache) >= self._QUEUE_MEMO_MAX:
            self._queue_cache_gen, self._queue_cache = gen, {}
        key = (view, None if books is None else tuple(b.id for b in books))
        if key not in self._queue_cache:
            self._queue_cache[key] = build(self.ctx.books.list_all() if books is None else books)
        return self._queue_cache[key]  # type: ignore[return-value]

    def review_queue(self, books: list[BookUnit] | None = None) -> Queue:
        """The books that need a person, grouped by probable cause (see core/queue.py). `books`
        narrows it (the Library passes its filtered set); None means the whole library. Memoized."""
        return self._queue_memo(("queue",), books, lambda pool: build_queue(
            pool, root_for=self._scan_root_for_path, kind_of=self.folder_classification))

    def books_to_check_matches(self, books: list[BookUnit] | None = None) -> list[BookUnit]:
        """Matched books whose provider fit stayed under the Ready threshold, worst first. Memoized."""
        threshold = self.ctx.config.review_threshold
        return self._queue_memo(("check", threshold), books,
                                lambda pool: check_matches(pool, threshold))

    def books_to_check_quality(self, books: list[BookUnit] | None = None) -> list[BookUnit]:
        """Books whose files differ in audio quality, by title. Memoized."""
        return self._queue_memo(("quality",), books, check_quality)

    def books_to_check_edition(self, books: list[BookUnit] | None = None) -> list[BookUnit]:
        """Books whose length disagrees with the edition their Audible ID names, furthest off first.
        Memoized."""
        def _build(pool: list[BookUnit]) -> list[BookUnit]:
            # Against the whole library: the other part of a split book may be outside `pool`.
            partial = {b.id for r in find_repeats(self.ctx.books.list_all()) if r.kind == "parts"
                       for b in r.books}
            return check_editions(pool, self.ctx.editions.all(), partial)
        return self._queue_memo(("edition", self.ctx.editions.generation), books, _build)

    def edition_notes(self, books: list[BookUnit]) -> dict[str, str]:
        """The two lengths and the listed narrator, per book id, for the Check edition list."""
        listed = self.ctx.editions.all()
        return {b.id: edition_note(b, listed[b.asin]) for b in books if b.asin in listed}

    def keep_edition(self, book: BookUnit) -> None:
        """Confirm the book's Audible ID. Another ID on this book is asked about again."""
        self.acknowledge_finding(book, edition_key(book))

    def _edition_source(self) -> MetadataSource | None:
        return next((s for s in self.ctx.sources if s.name == "audnexus"), None)

    def editions_to_look_up(self, books: list[BookUnit] | None = None) -> list[str]:
        """Audible IDs whose listed length is not known yet. Empty when that source is turned off."""
        if self._edition_source() is None:
            return []
        return self._queue_memo(("edition ids", self.ctx.editions.generation), books,
                                lambda pool: ids_to_look_up(pool, self.ctx.editions.all()))

    async def look_up_editions(
        self, books: list[BookUnit] | None = None,
        progress: Callable[[int, int], None] | None = None,
    ) -> EditionLookup:
        """Ask Audible how long each unknown edition is and who reads it. Only the IDs are sent. IDs
        that could not be asked stay unknown, so a later run retries them."""
        source, ids = self._edition_source(), self.editions_to_look_up(books)
        done = EditionLookup()
        if source is None:
            return done
        breaker = SourceBreaker()
        for start in range(0, len(ids), _EDITION_BATCH):
            batch = ids[start:start + _EDITION_BATCH]
            answers = await asyncio.gather(*(
                gather_matches([source], SourceQuery(asin=asin), breaker=breaker) for asin in batch))
            for asin, answer in zip(batch, answers, strict=True):
                if answer.unavailable:
                    done.unavailable += 1
                    continue
                found = next((r for r in answer.results if r.asin == asin), None)
                self.ctx.editions.set(asin, ListedEdition(
                    runtime_ms=found.runtime_ms, narrators=found.narrators) if found else ListedEdition())
                done.looked_up += 1
            if progress is not None:
                progress(start + len(batch), len(ids))
        return done

    def acknowledge_finding(self, book: BookUnit, key: str) -> None:
        """Dismiss ONE advisory finding so a re-scan won't resurface it.

        `key` is a `Finding.key` — the code AND what the finding says — not a bare code. A book can
        hold several findings under one code (METADATA_CONFLICT is raised by three unrelated
        checks), and dismissing one must leave the others standing.
        """
        if key not in book.acknowledged_findings:
            book.acknowledged_findings = [*book.acknowledged_findings, key]
            # Dismissing a title or author doubt releases the book it was holding for review.
            resync_state(book, ready_threshold=self.ctx.config.review_threshold)
            book.touch()
            self.ctx.books.upsert(book)

    def dismiss_repeat(self, books: list[BookUnit], key: str) -> None:
        """Keep every book of a repeated set as it is. `key` is `Repeat.key`, which names the set,
        so another copy appearing later is asked about again."""
        for book in books:
            self.acknowledge_finding(book, key)

    def can_combine(self, books: list[BookUnit]) -> bool:
        """Whether combining their folder would join exactly these books and no other."""
        folders = {b.source_folder for b in books}
        return len(folders) == 1 and (
            {b.id for b in self.folder_books(next(iter(folders)))} == {b.id for b in books})

    def apply_finding_suggestion(self, book: BookUnit, key: str) -> BookUnit:
        """Fix a conflict finding with the folder's value: write `suggested` into the finding's field
        as a manual edit (the detail editor's Save path, so it is undoable), then acknowledge it.

        The acknowledgement is needed because the album check compares the file's own tag, which a
        book edit does not change; the next Write tags fixes the file. Returns the updated book,
        followed to its current id in case the scoped re-derive churned it."""
        finding = next((f for f in self._active_findings(book) if f.key == key), None)
        if finding is None or finding.field not in _SUGGESTION_FIELDS or not finding.suggested:
            raise ValueError(f"no folder value to apply for finding {key!r}")
        self.save_fields(book, {_SUGGESTION_FIELDS[finding.field]: finding.suggested})
        # save_fields' re-derive may have written a fresh copy; acknowledge on the stored book so the
        # upsert does not overwrite that copy with this stale object.
        updated = self.get_book(self.resolve_detail_target(book) or book.id) or book
        self.acknowledge_finding(updated, key)
        return updated

    def tag_plan(self, book: BookUnit) -> TagPlan:
        """The dry-run preview of writing this book's metadata into its files."""
        return plan_tag(self._canonical_book(book))

    async def write_tags(self, book: BookUnit) -> TagCommitResult:
        """Write tags into one book's files. See write_tags_books."""
        (result,) = await self.write_tags_books([book])
        return result

    async def write_tags_books(
        self, books: list[BookUnit],
        progress: Callable[[int, BookUnit, TagCommitResult], None] | None = None,
    ) -> list[TagCommitResult]:
        """Fetch+cache each book's cover (best effort), then write tags into its
        files on a worker thread, logging every write for recovery. All books share
        one batch id, so a single undo reverts the whole selection. `progress`, when
        given, is called after each book as (done_count, book, result) so the UI can
        show per-book status."""
        batch_id = new_batch_id()
        results: list[TagCommitResult] = []
        for book in books:
            # Backstop: never write tags into a book with a blocking error (missing/corrupt files) —
            # the write would fail. Report it as a no-op so counts stay truthful.
            if has_blocking_error(book):
                results.append(TagCommitResult(book_id=book.id))
                if progress is not None:
                    progress(len(results), book, results[-1])
                continue
            await ensure_cached_cover(book, dest_dir=book.source_folder)
            self.ctx.books.upsert(book)
            result = await asyncio.to_thread(
                commit_tag, self._canonical_book(book),
                operations=self.ctx.operations, batch_id=batch_id,
            )
            results.append(result)
            # A clean write (every file written, none failed) makes the on-disk tags
            # current, so the Tag phase is fresh. A partial/failed write leaves it as-is
            # so it doesn't read as fully tagged. Later field edits re-stale it via invalidate().
            if result.ok and result.written > 0:
                # The on-disk tags just changed; drop the cache so the next scan/re-identify re-reads.
                book.source_files = [sf.model_copy(update={"tags": None}) for sf in book.source_files]
                # The written tags are now authoritative, so the "embedded tags name a different
                # book" conflict is resolved. Clear it before re-deriving state; a genuine
                # structural title/folder contradiction honestly re-derives on the next recompute.
                book.findings = [f for f in book.findings if f.code != FindingCode.METADATA_CONFLICT]
                if not book.phases:
                    ensure_phases(book)
                mark(book, Phase.TAG, PhaseState.FRESH)
                resync_state(book)
                self.ctx.books.upsert(book)
            if progress is not None:
                progress(len(results), book, result)
        return results

    def undo_tag_batch(self) -> bool:
        """Revert the most recent tag batch. Returns False if there is none."""
        batch_id = self.ctx.operations.latest_batch_id()
        if batch_id is None:
            return False
        revert_tag_batch(self.ctx.operations, batch_id)
        return True

    def remap(self, book: BookUnit, *, src: str, dst: str, clear_source: bool) -> str:
        batch = remap_field(self.ctx.books, self.ctx.history, book, src=src, dst=dst, clear_source=clear_source)
        return batch

    def remap_embedded(self, book: BookUnit, *, tag: str, dst: str) -> str | None:
        """Move the book's own embedded `tag` (e.g. 'artist') into the `dst` field. Returns the undo
        batch id, or None when the file carries no such tag (nothing to move)."""
        tags = self.embedded_tags(book)
        value = embedded_value(tags, tag) if tags is not None else None
        if value is None:
            return None
        batch = set_field_value(self.ctx.books, self.ctx.history, book, dst, value)
        self.invalidate(book, Phase.TAG)
        return batch

    def bulk_remap_embedded(self, books: list[BookUnit], *, tag: str, dst: str) -> str:
        """Move each book's own embedded `tag` into `dst`, one undoable batch. Books whose file
        carries no such tag are skipped."""
        def value_for(b: BookUnit) -> str | None:
            tags = self.embedded_tags(b)
            return embedded_value(tags, tag) if tags is not None else None

        batch = bulk_remap_embedded_field(
            self.ctx.books, self.ctx.history, books, dst=dst, value_for=value_for
        )
        for book in books:
            self.invalidate(book, Phase.TAG)
        return batch

    def bulk_edit(self, books: list[BookUnit], field: str, value: str | None) -> str:
        batch = _svc_bulk_set_field(self.ctx.books, self.ctx.history, books, field, value)
        for book in books:
            self.invalidate(book, Phase.TAG)
        return batch

    def bulk_normalize(self, books: list[BookUnit], fields: list[str]) -> str:
        """Normalize the given text `fields` across `books` in one undoable batch."""
        batch = _svc_bulk_normalize(
            self.ctx.books, self.ctx.history, books, fields, genre_policy=self.genre_policy()
        )
        for book in books:
            self.invalidate(book, Phase.TAG)
        return batch

    def bulk_remap(self, books: list[BookUnit], *, src: str, dst: str, clear_source: bool) -> str:
        batch = _svc_bulk_remap(self.ctx.books, self.ctx.history, books, src=src, dst=dst, clear_source=clear_source)
        for book in books:
            self.invalidate(book, Phase.TAG)
        return batch

    def swap(self, book: BookUnit, *, field_a: str, field_b: str) -> str:
        return swap_fields(self.ctx.books, self.ctx.history, book, field_a, field_b)

    def bulk_swap(self, books: list[BookUnit], *, field_a: str, field_b: str) -> str:
        batch = _svc_bulk_swap(self.ctx.books, self.ctx.history, books, field_a=field_a, field_b=field_b)
        for book in books:
            self.invalidate(book, Phase.TAG)
        return batch

    def batch_changes(self, batch_id: str) -> list[EditChange]:
        """Return the recorded changes for `batch_id` (empty if none)."""
        return self.ctx.history.list_batch(batch_id)

    def undo(self, batch_id: str) -> None:
        undo_batch(self.ctx.books, self.ctx.history, batch_id)

    def undo_last(self) -> bool:
        batch_id = self.ctx.history.latest_batch_id()
        if batch_id is None:
            return False
        self.undo(batch_id)
        return True

    def mark_ready(self, book: BookUnit) -> int:
        """Mark a book Ready by human approval: the user has reviewed it and says it is right.

        That settles it, so the book is flagged manually confirmed (identity reads 100 of a possible
        100) and its open advisory findings are acknowledged: saying "this book is right" answers
        the concerns that asked whether it was. The match score is left alone; it measures how well
        a source record fitted, and a confirmation is not a match.

        A book with a blocking error (a missing folder, a corrupt file) cannot be confirmed: no edit
        in the app fixes those, and acknowledging them would hide the fault.

        Returns how many findings it settled, so the caller can say so: settling them silently hid a
        real title conflict behind a bare "Marked ready"."""
        if has_blocking_error(book):
            raise ValueError(f"cannot mark ready: {blocking_reason(book)}")
        book.manually_confirmed = True
        settled = [f.key for f in self._active_findings(book)
                   if f.key not in book.acknowledged_findings]
        book.acknowledged_findings = [*book.acknowledged_findings, *settled]
        self._restamp_identity(book)
        mark(book, Phase.IDENTIFY, PhaseState.FRESH)
        resync_state(book, ready_threshold=self.ctx.config.review_threshold)
        book.touch()
        self.ctx.books.upsert(book)
        return len(settled)

    def mark_ready_books(self, books: list[BookUnit]) -> int:
        """Mark every book in `books` Ready by human approval, skipping any with a blocking error
        (see mark_ready). Returns the number marked."""
        marked = [b for b in books if not has_blocking_error(b)]
        for book in marked:
            self.mark_ready(book)
        return len(marked)

    @staticmethod
    def _restamp_identity(book: BookUnit) -> None:
        """Recompute identity confidence after a change to what settles the book (a confirmation
        made or withdrawn). The score reads no graph, so this needs no re-derive."""
        book.identity_confidence = book_identity_confidence(book)

    async def recheck_confidence(self, book: BookUnit) -> list[str]:
        """Revert to auto confidence: re-query all sources, rescore, clear the
        manual flag, and persist. Returns the names of sources that could not answer."""
        book = self._apply_confirmed([book])[0]
        book.manually_confirmed = False
        self._restamp_identity(book)
        gathered = await gather_matches(self.ctx.sources, query_for_book(book))
        self._rescore_after_match(book, gathered.results, complete=not gathered.unavailable)
        book.touch()
        self.ctx.books.upsert(book)
        return gathered.unavailable

    # --- match review / apply (FR-2.4, FR-3.3) ---
    def _apply_confirmed(self, books: list[BookUnit]) -> list[BookUnit]:
        """Return `books` with empty/weak author/series filled from confirmed (manual)
        folder classifications, so the workbench's confirmations reach the provider query
        without a fresh full scan. A filled book is returned as a copy (the store cache,
        which `list_all` hands out by reference, is never mutated); read-only callers
        (get_matches, identify_preview) persist nothing, while a persisting caller
        (apply_identify / recheck) saves the returned copy, per the W4b design."""
        overrides = self.ctx.overrides.all()
        if not overrides:
            return books
        return apply_confirmed_overrides(
            books, overrides, root_for=lambda b: self._scan_root_for_path(b.source_folder)
        )

    async def get_matches(self, book: BookUnit) -> list[SourceResult]:
        """Re-query all sources for `book` and return candidate matches, best first."""
        book = self._apply_confirmed([book])[0]
        gathered = await gather_matches(self.ctx.sources, query_for_book(book))
        return self._score(book, gathered.results).ranked

    def identify_candidates(self) -> list[BookUnit]:
        """Books eligible for Identify: not manually confirmed, not organized, with a
        title to query, and not already matched (MATCH fresh). Multi-book folders are
        split into per-work leaves at scan, so each leaf is matched on its own."""
        return [
            b for b in self.ctx.books.list_all()
            if not b.manually_confirmed
            and b.output_path is None
            and b.title
            and not b.missing
            and state_of(b, Phase.MATCH) is not PhaseState.FRESH
        ]

    async def identify_preview(
        self, books: list[BookUnit] | None = None,
        *, progress: Callable[[str, str], None] | None = None,
    ) -> IdentifyPlan:
        """Query all sources for every candidate and partition by the review threshold,
        without persisting anything. `books` scopes the match (default: identify_candidates());
        `progress(book_id, kind)` streams per-book outcomes."""
        candidates = self.identify_candidates() if books is None else books
        candidates = self._apply_confirmed(candidates)
        skipped = len(self.ctx.books.list_all()) - len(candidates)
        source_names = [s.name for s in self.ctx.sources]
        proposals = await self.quick_match_scan(candidates, source_names, progress=progress)
        return self._identify_plan(proposals, skipped)

    def _identify_plan(self, proposals: list[QuickMatchProposal], skipped: int) -> IdentifyPlan:
        """Partition scanned proposals into the IdentifyPlan counts (shared by preview/retry)."""
        threshold = self.ctx.config.review_threshold
        to_apply = sum(1 for p in proposals if self._is_confident(p, threshold))
        unchecked = sum(1 for p in proposals if self._is_unchecked(p, threshold))
        return IdentifyPlan(
            proposals=proposals, threshold=threshold, to_apply=to_apply,
            to_review=len(proposals) - to_apply - unchecked, unchecked=unchecked, skipped=skipped,
        )

    @staticmethod
    def _is_confident(p: QuickMatchProposal, threshold: float) -> bool:
        """Whether Identify applies this proposal without review."""
        return p.best is not None and p.confidence >= threshold and not p.author_inferred

    @classmethod
    def _is_unchecked(cls, p: QuickMatchProposal, threshold: float) -> bool:
        """Whether an outage left this proposal undecided: nothing confident was found, but a source
        that might have known the book could not answer."""
        return bool(p.unavailable) and not cls._is_confident(p, threshold)

    async def retry_identify(
        self, plan: IdentifyPlan, book_ids: list[str],
        *, progress: Callable[[str, str], None] | None = None,
    ) -> IdentifyPlan:
        """Re-query the books in `book_ids`, replace their proposals in `plan`, and recompute
        the partition. Books not in `book_ids` keep their existing proposals."""
        wanted = set(book_ids)
        targets = [p.book for p in plan.proposals if p.book.id in wanted]
        targets = self._apply_confirmed(targets)
        source_names = [s.name for s in self.ctx.sources]
        fresh = await self.quick_match_scan(targets, source_names, progress=progress)
        fresh_by_id = {p.book.id: p for p in fresh}
        merged = [fresh_by_id.get(p.book.id, p) for p in plan.proposals]
        return self._identify_plan(merged, plan.skipped)

    def apply_identify(self, plan: IdentifyPlan) -> IdentifySummary:
        """Fill-empty apply the confident proposals (Ready) and re-score the rest
        (Unsure), in one undo batch. Manually-confirmed and organized books
        are not in the plan and are never touched. A book left undecided by a source
        outage is not touched either, so it stays a candidate for the next run."""
        items: list[tuple[BookUnit, dict[str, str | None], str]] = []
        for p in plan.proposals:
            if p.best is not None and self._is_confident(p, plan.threshold):
                unchecked = self.unchecked_match_fields(p.best)
                updates = {
                    k: v for k, v in self.match_field_values(p.best).items()
                    if not get_field(p.book, k) and k not in unchecked
                }
                self._normalize_match_updates(updates)
                self._capture_match_signals(p.book, p.best, fill_empty=True)
                items.append((p.book, updates, p.best.provider))
        batch = bulk_apply_fields(self.ctx.books, self.ctx.history, items) if items else ""

        auto = 0
        decided = [p for p in plan.proposals if not self._is_unchecked(p, plan.threshold)]
        for p in decided:
            ready = self._rescore_and_persist(p)
            if ready and p.best is not None and p.confidence >= plan.threshold:
                auto += 1
        if items:
            self._resync_books([book for book, _updates, _provider in items])
        return IdentifySummary(
            auto_matched=auto, routed_to_review=len(decided) - auto,
            unchecked=len(plan.proposals) - len(decided), batch_id=batch,
        )

    async def quick_match_scan(
        self,
        books: list[BookUnit],
        source_names: list[str],
        search_fields: set[str] | None = None,
        *,
        progress: Callable[[str, str], None] | None = None,
    ) -> list[QuickMatchProposal]:
        """For each book, query the chosen sources, score the candidates, and
        return a proposal carrying the best result, all gathered results (for
        later re-scoring), and the scan confidence. Books are scanned concurrently.
        `search_fields` (when given) restricts which fields seed the query.
        `progress(book_id, kind)` fires once per book as it resolves, kind 'ok' when a
        source returned a candidate, 'unavailable' when none did and a source could not
        answer, else 'fail'."""
        chosen = [s for s in self.ctx.sources if s.name in source_names]
        sem = asyncio.Semaphore(_MATCH_CONCURRENCY)
        breaker = SourceBreaker()

        async def _scan(book: BookUnit) -> QuickMatchProposal:
            async with sem:
                gathered = await gather_matches(
                    chosen, query_for_book(book, search_fields), breaker=breaker
                )
                outcome = self._score(book, gathered.results)
                if progress is not None:
                    missed = "unavailable" if gathered.unavailable else "fail"
                    progress(book.id, "ok" if outcome.best is not None else missed)
                return QuickMatchProposal(
                    book=book, best=outcome.best, results=gathered.results,
                    confidence=outcome.confidence, author_inferred=outcome.author_inferred,
                    unavailable=gathered.unavailable,
                )

        return list(await asyncio.gather(*(_scan(b) for b in books)))

    def quick_match_apply(self, proposals: list[QuickMatchProposal]) -> QuickMatchSummary:
        """Apply the best result of each proposal (overwrite all present fields,
        capture cover) in one undoable batch, then re-score each updated book with
        its carried results and set confidence/state. Proposals without a best
        result are skipped. Returns a summary (applied, now_ready, batch_id)."""
        applicable = [p for p in proposals if p.best is not None]
        if not applicable:
            return QuickMatchSummary()

        items: list[tuple[BookUnit, dict[str, str | None], str]] = []
        for p in applicable:
            updates = self.match_field_values(p.best)
            for field in self.unchecked_match_fields(p.best):  # don't auto-pull unchecked edition fields
                updates.pop(field, None)
            self._merge_genre_tag_updates(p.book, p.best, updates)
            self._normalize_match_updates(updates)
            self._capture_match_signals(p.book, p.best, fill_empty=False)
            items.append((p.book, updates, p.best.provider))

        batch = bulk_apply_fields(self.ctx.books, self.ctx.history, items)

        now_ready = sum(self._rescore_and_persist(p) for p in applicable)

        self._resync_books([p.book for p in applicable])

        return QuickMatchSummary(
            applied_count=len(applicable), now_ready_count=now_ready, batch_id=batch
        )

    def _capture_match_signals(self, book: BookUnit, best: SourceResult, *, fill_empty: bool) -> None:
        """Capture the non-field match signals (cover URL, abridged) onto `book`.
        With `fill_empty`, only set a value the book is missing (Identify's
        non-destructive semantics); otherwise overwrite (Quick Match)."""
        if best.cover_url and (not fill_empty or (not book.cover_path and not book.cover_url)):
            book.cover_url = best.cover_url
        if best.abridged is not None and (not fill_empty or book.abridged is None):
            book.abridged = best.abridged

    def _rescore_and_persist(self, proposal: QuickMatchProposal) -> bool:
        """Re-score a proposal's book against its carried results, then persist the
        book and sync its datafile sidecar. Returns whether the book is now Ready."""
        ready = self._rescore_after_match(
            proposal.book, proposal.results, author_inferred=proposal.author_inferred
        )
        proposal.book.touch()
        self.ctx.books.upsert(proposal.book)
        return ready

    def _rescore_after_match(
        self, book: BookUnit, results: list[SourceResult], *, author_inferred: bool = False,
        complete: bool = True,
    ) -> bool:
        """Re-score `book` against `results`, set its confidence/signals, and mark the
        MATCH phase fresh (an online-source match). Returns True if it is now Ready.
        An `author_inferred` match never auto-readies (it routes to review). With
        `complete=False` (a source was down) a book that is not Ready is not marked as
        matched, so it stays a candidate for Identify. Confidence/
        state are persisted by the caller (not part of the undoable batch)."""
        outcome = self._score(book, results)
        book.confidence = outcome.confidence
        book.confidence_signals = outcome.signals
        has_identity = bool(book.authors) or bool(book.series)
        ready = (
            outcome.confidence >= self.ctx.config.review_threshold
            and has_identity and not author_inferred
        )
        if ready or complete:
            mark(book, Phase.MATCH, PhaseState.FRESH)
        # The match may have just added the author or title that looks wrong.
        refresh_identity_doubts(book)
        resync_state(book, ready_threshold=self.ctx.config.review_threshold)
        return ready and not has_identity_doubt(book)

    def _authority_map(self) -> dict[str, int]:
        """provider name -> authority rank (0 = most authoritative), from the
        enabled sources in their arranged order."""
        return {s.name: i for i, s in enumerate(self.ctx.sources)}

    def _score(self, book: BookUnit, results: list[SourceResult]) -> IdentificationOutcome:
        return score_identification(book, results, authority=self._authority_map())

    def available_sources(self) -> list[tuple[str, str]]:
        """The configured metadata sources as (name, display label), in priority
        order, so the search dialog can list exactly the available services."""
        return [(s.name, _label_for(s)) for s in self.ctx.sources]

    def source_settings(self) -> list[tuple[str, str, bool]]:
        """(name, label, enabled) for every currently-known source: enabled ones in
        authority order first, then known-but-disabled providers. Re-discovers
        abs-agg so newly-available providers appear and stale ones drop."""
        enabled_names = {s.name for s in self.ctx.sources}
        rows = [(s.name, _label_for(s), True) for s in self.ctx.sources]
        rows += [
            (s.name, _label_for(s), False)
            for s in build_all_sources(self.ctx.config)
            if s.name not in enabled_names
        ]
        return rows

    def source_label(self, name: str) -> str:
        """Human-facing label for a provenance/source name. A local provenance tier
        (tag/datafile/directory/filename/graphing/manual) gets a fixed label; a match
        source (audnexus/…) gets its live source label."""
        local = provenance_label(name)
        if local is not None:
            return local
        for s in self.ctx.sources:
            if s.name == name:
                return _label_for(s)
        return _SOURCE_LABELS.get(name, name.replace("_", " ").title())

    def graph_roots(self) -> list[Path]:
        """The configured scan paths, for the graph-view root selector."""
        return list(self.ctx.config.scan_paths)

    def graph_for(
        self, root: Path, *, fresh: bool = False,
        progress: Callable[[int, int, str], None] | None = None,
    ) -> Graph:
        """Build (without persisting) the entity graph for one scan root and run the
        directory classification + author inheritance, caching by (root, fresh) so the
        diagnostic view need not rebuild on every visit. `fresh` ignores persisted book
        state (builds from disk-derived identity only). `progress(done, total, label)` fires
        per folder. Blocking — call via asyncio.to_thread / graph_for_streamed."""
        graph = build_graph(
            self.ctx.books, root,
            template=self.ctx.config.filename_template,
            directory_scheme=self.ctx.config.directory_scheme,
            fresh=fresh, progress=progress,
            single_book_folders=self.ctx.grouping.single_folders(),
            partitioned_folders=self.ctx.grouping.partitioned_folders(),
        )
        classify_graph(graph, root=root)
        classify_nodes(graph, [bn.book for bn in graph.books.values()], root=root,
                       overrides=self.ctx.overrides.all(),
                       known_franchises=self.ctx.franchises.active(),
                       directory_scheme=self.ctx.config.directory_scheme,
                       filename_template=self.ctx.config.filename_template)
        self._graph_cache[(str(root), fresh)] = graph
        return graph

    def classic_tree_graph(self, root: Path) -> Graph:
        """The classification tree as a view of the maintained `library_graph`: reconstructed and
        RE-CLASSIFIED in memory (no disk walk), memoized by the graph + book generations. Re-deriving
        on read (rather than restoring the persisted classification) means the tree always reflects
        the current best classification, never a stale scan-time snapshot. Classify runs on book
        COPIES so its fill_down never mutates the stored books. Rebuild / From scratch remains the
        deliberate reconcile-with-disk path."""
        key = (str(root), self.ctx.library_graph.generation, self.ctx.books.generation)
        if self._classic_graph_cache is not None and self._classic_graph_cache[0] == key:
            return self._classic_graph_cache[1]
        r = str(root)
        lib = self.ctx.library_graph
        nodes = [n for n in lib.nodes.values() if n.root == r]
        edges = [e for e in lib.edges if e.root == r]
        books_by_id = {b.id: b.model_copy(deep=True) for b in self.ctx.books.list_all()}
        graph = graph_from_records(nodes, edges, books_by_id, root=root)
        classify_graph(graph, root=root)
        classify_nodes(graph, [bn.book for bn in graph.books.values()], root=root,
                       overrides=self.ctx.overrides.all(),
                       known_franchises=self.ctx.franchises.active(),
                       directory_scheme=self.ctx.config.directory_scheme,
                       filename_template=self.ctx.config.filename_template)
        self._classic_graph_cache = (key, graph)
        return graph

    def preview_node_classification(
        self, path: Path, kind: str, value: str | None = None,
    ) -> ReclassifyPreview:
        """Compute, without persisting, the blast radius of reclassifying `path` as `kind`/`value`:
        which books' authors/state THIS reclassify would change (before -> after). Runs the SAME
        re-derivation `set_node_classification` triggers (`_rederive_root_books`) twice — once with the
        pending override merged, once without — and diffs the two, so only the override's own delta is
        reported (not any pre-existing stored drift a plain resync would have corrected anyway) and
        preview cannot drift from apply."""
        root = self._scan_root_for_path(path)
        baseline, _ = self._rederive_root_books({root})
        pending: dict[str, NodeOverride] = dict(self.ctx.overrides.all())
        pending[str(path)] = NodeOverride(kind=kind, value=value)
        changed_books, _ = self._rederive_root_books({root}, overrides=pending)
        changes: list[ReclassifyChange] = []
        changed_ids: set[str] = set()
        # series is not written onto the re-derived books (only authors/franchise/confidence/state
        # are), so it never differs here — authors and state are the fields a reclassify moves.
        fmts = (
            ("authors", lambda b: ", ".join(b.authors)),
            ("state", lambda b: b.state.value),
        )
        for bid, new in changed_books.items():
            cur = baseline.get(bid)
            if cur is None:
                continue
            for field, fmt in fmts:
                before, after = fmt(cur), fmt(new)
                if before != after:
                    changes.append(ReclassifyChange(
                        book_id=bid,
                        title=cur.title or cur.source_folder.name,
                        field=field,
                        before=before,
                        after=after,
                    ))
                    changed_ids.add(bid)
        return ReclassifyPreview(changes=changes, book_count=len(changed_ids))

    def set_node_classification(self, path: Path, kind: str, value: str | None = None) -> None:
        """Persist a manual classification for the folder `path` and invalidate the graph
        cache so the next /graph load rebuilds with it applied."""
        self.ctx.overrides.set(str(path), kind, value)
        self._graph_cache.clear()
        self._resync_roots({self._scan_root_for_path(path)})

    def accept_folder_name(self, path: Path) -> None:
        """Take an author folder's own name as its author: the reverse of accepting what its books'
        tags elected. A manual classification, so every book under it follows the folder."""
        self.set_node_classification(path, "author", path.name)

    def accept_folder_name_for(self, book: BookUnit) -> None:
        """`accept_folder_name` for the author folder a book sits under (its nearest ancestor
        classified author, the folder its folder-name finding is about). Resolved now rather than
        stored on the finding, so a moved or reclassified library never acts on a stale path."""
        root = self._scan_root_for_path(book.source_folder)
        folder = nearest_classified(book.source_folder, root, self.folder_classification, {"author"})
        if folder is None:
            raise ValueError(f"no author folder above {book.source_folder}")
        self.accept_folder_name(folder)

    def confirm_node_classification(self, path: Path) -> bool:
        """Confirm the folder's CURRENT classification as right (the Tree view's one-click Confirm):
        persist its present kind and value as a manual override, which re-derives its books so the
        value it supplies counts as the user's word. False when the folder has no classified node."""
        node = self.ctx.library_graph.nodes.get(DirectoryNode.id_for(path))
        kind = str(node.attrs.get("kind", "")) if node is not None else ""
        if not kind or kind == "unknown":
            return False
        value = node.attrs.get("kind_value")
        self.set_node_classification(path, kind, str(value) if value else None)
        return True

    def clear_node_classification(self, path: Path) -> None:
        """Remove the manual classification for `path` (revert to auto) and invalidate cache."""
        self.ctx.overrides.clear(str(path))
        self._graph_cache.clear()
        self._resync_roots({self._scan_root_for_path(path)})

    def folder_classification(self, path: Path) -> str:
        """The maintained graph's current kind for the directory `path` (e.g. 'author', 'title'),
        or '' when the folder has no node. Used to show a book's folder classification before a
        reclassify."""
        node = self.ctx.library_graph.nodes.get(DirectoryNode.id_for(path))
        return str(node.attrs.get("kind", "")) if node is not None else ""

    def directory_node(self, node_id: str) -> tuple[Path, str] | None:
        """Resolve a graph node id to its (path, kind) when it is a directory node — the only kind
        that is classifiable. Returns None for book/file/entity nodes (nothing to reclassify)."""
        node = self.ctx.library_graph.nodes.get(node_id)
        if node is None or node.physical != "directory":
            return None
        return Path(str(node.attrs["path"])), str(node.attrs.get("kind", ""))

    def folder_books(self, folder: Path) -> list[BookUnit]:
        """Every stored book whose files live directly in `folder` (a folder over-split into
        several books has more than one)."""
        return [b for b in self._hydrate(self.ctx.books.list_all()) if b.source_folder == folder]

    def combine_folder(self, folder: Path) -> BookUnit:
        """Combine all of `folder`'s books into one multi-file book (files become ordered
        chapters), persisting a grouping override so it survives a rescan. Returns the merged
        book."""
        merged = _svc_combine(self.ctx.books, self.ctx.grouping, folder, self.folder_books(folder))
        self._graph_cache.clear()
        self.invalidate(merged, Phase.IDENTIFY)  # re-derive fields/chapters over the new file set
        self._resync_scope({folder})  # grouping change is folder-local — scope the re-derive to it
        return self._hydrate([self.ctx.books.get(merged.id)])[0]

    def reassign_file(self, book: BookUnit, path: Path) -> BookUnit:
        """Move `path` into `book` from its current sibling owner in the same folder, persisting the
        folder's partition so a rescan keeps it. Returns the refreshed target book."""
        from colophon.services.reassign import reassign_file as _svc_reassign

        target = _svc_reassign(self.ctx.books, self.ctx.grouping, book.source_folder, path, book.id)
        self._graph_cache.clear()
        self._resync_scope({book.source_folder})
        return self._hydrate([self.ctx.books.get(target.id)])[0]

    def path_within_scan_paths(self, path: Path) -> bool:
        """True if `path` is inside (or equal to) a configured scan path — i.e. a file moved there
        stays in the tracked library. Drives the move dialog's out-of-scope warning and
        relocate_file's re-derive decision."""
        p = Path(path)
        return any(p == root or root in p.parents for root in self.ctx.config.scan_paths)

    def relocate_file(
        self, book: BookUnit, path: Path, dest_dir: Path, new_name: str | None = None
    ) -> RelocateResult:
        """Rename `path` and/or move it into `dest_dir` (created if missing) on disk, keeping the
        library consistent. Same folder -> a plain rename. A different folder under a scan root ->
        move, then re-derive the affected scan roots from disk (source book loses the file,
        destination's book gains it or a new book forms). A folder outside every scan root -> move,
        then drop the file from the library. Never overwrites. See RelocateResult for the contract;
        ids change when a file set changes, so callers navigate to result.book_id."""
        name = (new_name or path.name).strip()
        if not name:
            return RelocateResult("error", None, book.id, error="Filename must not be empty")
        src_folder = book.source_folder
        dest_dir = Path(dest_dir)
        same_folder = dest_dir == src_folder
        if same_folder and name == path.name:
            return RelocateResult("renamed", path, book.id)  # nothing to do

        try:
            new_path = file_ops.move_on_disk(path, dest_dir, name)
        except ValueError:
            return RelocateResult(
                "error", None, book.id, error="Filename must not contain a path separator"
            )
        except FileExistsError:
            return RelocateResult(
                "error", None, book.id, error="A file with that name already exists at the destination"
            )
        except OSError as e:
            logger.warning(f"relocate_file: move failed for {path} -> {dest_dir}: {e}")
            return RelocateResult(
                "error", None, book.id, error="Could not move the file (permission or path error)"
            )

        # Re-derive only the affected FOLDERS, not their whole scan roots — a single rename/move
        # must not os.walk the entire library. scan_preview scopes the walk to each path it is
        # given (using its scan root only for directory-depth inference), so passing the folders
        # is folder-scoped, exactly like reidentify/plan_rescan_folders; replace_subgraph reclaims
        # the folder's nodes/edges from the scan-root subgraph so the persisted graph stays whole.
        under_scan_root = self.path_within_scan_paths(dest_dir)
        folders = {src_folder}
        if under_scan_root:
            folders.add(dest_dir)
        self.apply_scan(self.scan_preview(list(folders)))
        self._graph_cache.clear()

        # The book the user was on keeps its other files; the re-derive may have changed its id.
        # Navigate to whichever book in the source folder now owns those files — deterministic even
        # in a multi-book folder (only one book holds them), or None if the move emptied the book.
        expected = {sf.path for sf in book.source_files if sf.path != path}
        if same_folder:
            expected.add(new_path)  # the renamed file stays in the source folder
        nav_id = None
        for bid in self.ctx.books.ids_in_folder(src_folder):
            b = self.ctx.books.get(bid)
            if b is not None and any(sf.path in expected for sf in b.source_files):
                nav_id = bid
                break
        status = "renamed" if same_folder else ("regrouped" if under_scan_root else "left_library")
        return RelocateResult(status, new_path, nav_id)

    def folder_sibling_files(self, book: BookUnit) -> list[tuple[Path, BookUnit]]:
        """The audio files in `book`'s folder owned by *other* books, each with its owning book —
        the candidates a user can pull into `book`. Empty unless the folder holds sibling books."""
        out: list[tuple[Path, BookUnit]] = []
        for other_id in self.ctx.books.ids_in_folder(book.source_folder):
            if other_id == book.id:
                continue
            other = self.ctx.books.get(other_id)
            if other is None:
                continue
            for sf in other.source_files:
                out.append((sf.path, other))
        return out

    def uncombine_folder(self, folder: Path) -> list[BookUnit]:
        """Reverse a combine on `folder`: clear the grouping override and restore the separate
        books from the snapshot. Returns the restored books."""
        restored = _svc_uncombine(self.ctx.books, self.ctx.grouping, folder)
        self._graph_cache.clear()
        self._resync_scope({folder})  # grouping change is folder-local — scope the re-derive to it
        return restored

    def folder_is_combined(self, folder: Path) -> bool:
        """Whether `folder` has a 'single book' grouping override (from a Combine)."""
        return self.ctx.grouping.is_single(str(folder))

    def set_entity_alias(self, kind: str, source_name: str, canonical_name: str) -> None:
        """Merge or rename an author/series/franchise entity: alias `source_name` to
        `canonical_name`. Merge = canonical is an existing entity; rename = canonical is
        a new display name. Honored live by the navigator; book fields are never rewritten."""
        self.ctx.aliases.set(kind, _name_key(source_name), canonical_name)

    def clear_entity_alias(self, kind: str, source_name: str) -> None:
        """Remove an entity alias (revert `source_name` to its auto-derived entity)."""
        self.ctx.aliases.clear(kind, _name_key(source_name))

    def _canonical_book(self, book: BookUnit) -> BookUnit:
        """The book as the graph names it: author/series names resolved to their
        canonical entity names (merge/rename overrides). Non-destructive — for
        projecting to disk, never persisted."""
        return canonical_book(book, self.ctx.aliases.all())

    def confirm_hint_cohort(self, root: Path, hint: str) -> int:
        """Confirm every grouping under `root` hinted `hint` (author/series) as that kind,
        each with its folder name as the value. Excludes the root. Returns the count."""
        graph = self.graph_for(root)
        nodes = grouping_cohort(graph, root=root, hint=hint)
        self.ctx.overrides.set_many([(str(n.path), hint, n.path.name) for n in nodes])
        self._graph_cache.clear()
        self._resync_roots({root})
        return len(nodes)

    def list_franchises(self) -> list[str]:
        """User-declared franchise display names, sorted case-insensitively (the removable
        entries in Manage -> Franchises). Built-in seeds are listed separately; see
        `builtin_franchises`."""
        return sorted(self.ctx.franchises.all().values(), key=str.casefold)

    def builtin_franchises(self) -> list[str]:
        """The always-on, built-in franchise names, sorted case-insensitively. Shown read-only
        in Manage -> Franchises so a user can see what is recognized without declaring it."""
        from colophon.core.franchise_seeds import DEFAULT_FRANCHISE_NAMES
        return sorted(DEFAULT_FRANCHISE_NAMES, key=str.casefold)

    def known_franchises(self) -> list[str]:
        """Franchise names for autocomplete: declared + built-in + any already assigned to a
        book. Sorted case-insensitively."""
        names = set(self.list_franchises()) | set(self.builtin_franchises())
        names |= {b.franchise for b in self.ctx.books.list_all() if b.franchise}
        return sorted(names, key=str.casefold)

    def add_franchise(self, name: str) -> None:
        """Declare a franchise; invalidate the graph cache so the next build reclassifies."""
        name = name.strip()
        if not name:
            return
        self.ctx.franchises.add(name)
        self._graph_cache.clear()

    def remove_franchise(self, name: str) -> None:
        """Undeclare a franchise; invalidate the graph cache so the next build reclassifies."""
        self.ctx.franchises.remove(name)
        self._graph_cache.clear()

    def cached_graph(self, root: Path, *, fresh: bool = False) -> Graph | None:
        """The previously-built graph for `(root, fresh)`, or None if not built this
        session. A snapshot — not invalidated by scans/edits; Rebuild refreshes it."""
        return self._graph_cache.get((str(root), fresh))

    async def graph_for_streamed(
        self, root: Path, *, fresh: bool = False,
        progress: Callable[[int, int, str], None] | None = None,
    ) -> Graph:
        """Run graph_for off the event loop, marshaling per-folder progress back onto it so
        a live UI indicator updates safely from the worker thread."""
        loop = asyncio.get_running_loop()

        def safe(done: int, total: int, label: str) -> None:
            if progress is not None:
                loop.call_soon_threadsafe(progress, done, total, label)

        return await asyncio.to_thread(self.graph_for, root, fresh=fresh, progress=safe)

    def source_tooltip(self, name: str) -> str:
        """Hover explanation for a provenance badge: a fixed sentence for a local tier,
        or 'Matched from <source>' for an external match source."""
        local = provenance_tooltip(name)
        if local is not None:
            return local
        return f"Matched from {self.source_label(name)}"

    def review_threshold(self) -> float:
        """The confidence threshold above which a match is auto-checked / a book is Ready."""
        return self.ctx.config.review_threshold

    async def search_matches(
        self,
        book: BookUnit,
        *,
        title: str | None,
        author: str | None,
        series: str | None,
        asin: str | None,
        isbn: str | None = None,
        source_name: str,
    ) -> list[SourceResult]:
        """Query a single chosen source with the (user-edited) fields and return
        the results ranked against `book`. An unknown source name or an unexpected source
        error yields an empty list (logged); `SourceUnavailable` is raised so the caller can
        report the outage instead of "no matches"."""
        source = next((s for s in self.ctx.sources if s.name == source_name), None)
        if source is None:
            logger.warning(f"search_matches: unknown source {source_name!r}")
            return []
        query = SourceQuery(
            title=(title or "").strip() or None,
            author=(author or "").strip() or None,
            series=(series or "").strip() or None,
            asin=(asin or "").strip() or None,
            isbn=(isbn or "").strip() or None,
        )
        try:
            results = await source.search(query)
        except SourceUnavailable:
            raise
        except Exception as e:  # a source failing must not crash the search (BLE001 intentional)
            logger.warning(f"source {source_name} failed in search_matches: {e}")
            return []
        # The browse list leads with the closest-runtime edition (Audible returns per-edition
        # candidates); score still orders equally-close runtimes and any runtime-less results.
        return sort_by_runtime_closeness(book, self._score(book, results).ranked)

    @staticmethod
    def match_field_values(result: SourceResult) -> dict[str, str | None]:
        """Map a source result's present fields to editable-field updates. The
        single source of truth for which fields a match offers (the UI picker and
        apply both consume this), so the two cannot drift."""
        updates: dict[str, str | None] = {}
        if result.title:
            updates["title"] = result.title
        if result.subtitle:
            updates["subtitle"] = result.subtitle
        if result.authors:
            updates["author"] = "; ".join(result.authors)
        if result.narrators:
            updates["narrator"] = "; ".join(result.narrators)
        if result.series_name:
            updates["series"] = result.series_name
        if result.series_sequence is not None:
            updates["sequence"] = str(result.series_sequence)
        if result.publish_year is not None:
            updates["year"] = str(result.publish_year)
        # Only take an ASIN from an audiobook source: a physical/Kindle ASIN (e.g. from Hardcover)
        # is the wrong product for an audiobook and would dead-end the later Audible/Audnexus lookup.
        if result.asin and result.provider in AUDIOBOOK_PROVIDERS:
            updates["asin"] = result.asin
        if result.isbn:
            updates["isbn"] = result.isbn
        if result.publisher:
            updates["publisher"] = result.publisher
        if result.language:
            updates["language"] = result.language
        if result.description:
            updates["description"] = result.description
        if result.genres:
            updates["genre"] = "; ".join(result.genres)
        if result.tags:
            updates["tag"] = "; ".join(result.tags)
        return updates

    def unchecked_match_fields(self, result: SourceResult) -> set[str]:
        """Fields the match picker should offer but leave UNCHECKED by default (and auto-apply
        should skip): edition-specific fields (publisher, ISBN) from a non-audiobook source, per
        `config.strict_source_fields`. Empty when the setting is off or the source is audiobook."""
        return unchecked_edition_fields(
            result.provider, self.match_field_values(result).keys(),
            strict=self.ctx.config.strict_source_fields,
        )

    def _merge_genre_tag_updates(
        self, book: BookUnit, result: SourceResult, updates: dict[str, str | None]
    ) -> None:
        """Rewrite any genre/tag entries in `updates` to merge with the book's
        existing genres/tags (union, deduped) so applying a match never clobbers
        curated entries. Mutates `updates` in place. Genres dedupe
        case-insensitively (normalize_genres); tags dedupe exactly, order-preserving
        (merge_preserve)."""
        if "genre" in updates:
            incoming = self.genre_policy().canonicalize(result.genres)
            updates["genre"] = "; ".join(normalize_genres(book.genres + incoming)) or None
        if "tag" in updates:
            updates["tag"] = "; ".join(merge_preserve(book.tags, result.tags)) or None

    def _normalize_match_updates(self, updates: dict[str, str | None]) -> None:
        """Run the configured auto-normalize fields (config.normalize_on_match)
        through FIELD_NORMALIZERS in place. No-op for fields not selected, absent,
        None, or without a normalizer."""
        for field in self.ctx.config.normalize_on_match:
            normalizer = FIELD_NORMALIZERS.get(field)
            value = updates.get(field)
            if normalizer is not None and value:
                updates[field] = normalizer(value)

    def apply_match_fields(self, book: BookUnit, result: SourceResult, fields: set[str]) -> str:
        """Apply only the chosen fields from `result` (per-field selection), stamping
        the source as provenance. Returns the batch id of the editable-field changes
        (undoable). The pseudo-field "cover" captures result.cover_url onto the book
        (fetched/embedded later); that capture is persisted but is NOT part of the
        undoable batch."""
        if "cover" in fields and result.cover_url:
            book.cover_url = result.cover_url
        if result.abridged is not None:
            book.abridged = result.abridged
        updates = {k: v for k, v in self.match_field_values(result).items() if k in fields}
        self._merge_genre_tag_updates(book, result, updates)
        self._normalize_match_updates(updates)
        if "asin" in updates and result.asin and result.runtime_ms:
            self.ctx.editions.set(result.asin, ListedEdition(
                runtime_ms=result.runtime_ms, narrators=result.narrators))
        batch = apply_fields(self.ctx.books, self.ctx.history, book, updates, provenance=result.provider)
        # Re-score against the applied result so the book's confidence and state
        # reflect the match, consistent with Quick Match. This records the MATCH phase.
        self._rescore_after_match(book, [result])
        book.touch()
        self.ctx.books.upsert(book)
        self.invalidate(book, Phase.TAG)
        self._resync_books([book])
        return batch

    def apply_match(self, book: BookUnit, result: SourceResult) -> str:
        """Apply all present fields from a chosen source result (and its cover)."""
        fields = set(self.match_field_values(result))
        if result.cover_url:
            fields.add("cover")
        return self.apply_match_fields(book, result, fields)

    # --- chapters ---
    async def apply_audnexus_chapters(
        self, book: BookUnit, asin: str | None = None
    ) -> ChapterApplyResult:
        """Fetch named chapters from Audnexus for `asin` (or book.asin), store them
        on the book, and report a runtime mismatch vs the source files."""
        target = (asin or book.asin or "").strip()
        if not target:
            return ChapterApplyResult(ok=False, error="no ASIN")
        source = next((s for s in self.ctx.sources if s.name == "audnexus"), None)
        fetch_chapters = getattr(source, "fetch_chapters", None)
        if fetch_chapters is None:
            return ChapterApplyResult(ok=False, error="Audible source not available")
        fetch = await fetch_chapters(target)
        if fetch is None or not fetch.chapters:
            return ChapterApplyResult(ok=False, error="no chapters found")
        book.chapters = fetch.chapters
        book.touch()
        self.ctx.books.upsert(book)
        source_runtime_ms = book.duration_ms
        return ChapterApplyResult(
            ok=True,
            count=len(fetch.chapters),
            audible_runtime_ms=fetch.runtime_ms,
            source_runtime_ms=source_runtime_ms,
            mismatch=runtime_mismatch(source_runtime_ms, fetch.runtime_ms),
        )

    def reset_chapters(self, book: BookUnit) -> None:
        """Clear stored chapters (revert to the file-boundary default)."""
        book.chapters = []
        book.touch()
        self.ctx.books.upsert(book)

    def save_chapters(self, book: BookUnit, chapters: list[Chapter]) -> None:
        """Persist hand-edited chapters, sorting by start and recomputing the ends
        against the book runtime so the stored timeline stays consistent."""
        book.chapters = normalize_chapters(chapters, book.duration_ms)
        book.touch()
        self.ctx.books.upsert(book)

    # --- encode + organize ---
    def ready_books(self) -> list[BookUnit]:
        return self.ctx.books.list_by_state(BookState.READY)

    def pipeline_counts(self) -> dict[str, int]:
        """Cheap per-stage readiness counts for the header stepper: books locally identified and
        awaiting a match, and books Ready to persist. From the indexed state column, no hydration."""
        by_state = self.ctx.books.count_by_state()
        return {
            "identified": by_state.get(BookState.IDENTIFIED.value, 0),
            "ready": by_state.get(BookState.READY.value, 0),
        }

    def scope_counts(self, *, ready_state: BookState = BookState.READY) -> dict[str, int]:
        """Cheap ready-tier and total counts for the scope selector, from the indexed state column
        (no hydration). `ready_state` selects which state the 'ready' chip counts: READY for
        Persist, IDENTIFIED for Match, so the toggle label always agrees with the set that scope
        resolves to."""
        by_state = self.ctx.books.count_by_state()
        return {"ready": by_state.get(ready_state.value, 0), "total": sum(by_state.values())}

    @timed("books_for_scope")
    def books_by_ids(self, ids: Iterable[str]) -> list[BookUnit]:
        """The books for `ids` (hydrated), skipping any that are gone. Batched through the store's
        warm cache — the bulk editor resolves the whole selection every time it rebuilds."""
        return self._hydrate(self.ctx.books.get_many(ids))

    def books_for_scope(
        self, scope: str, selected_ids: set[str] | None = None,
        *, ready_state: BookState = BookState.READY,
    ) -> list[BookUnit]:
        """Resolve a Match/Persist scope to a concrete book list (hydrated). 'selected' = the given
        ids; 'ready' = books in `ready_state` (READY for Persist, IDENTIFIED for Match); anything
        else ('all') = the whole library. The ready scope reads the same stored `state` column as
        the header counts, so the header count and the resolved set always agree."""
        if scope == "ready":
            return self._hydrate(self.ctx.books.list_by_state(ready_state))
        if scope == "selected":
            stored = (self.ctx.books.get(i) for i in (selected_ids or set()))
            return self._hydrate([b for b in stored if b is not None])
        return self._hydrate(self.ctx.books.list_all())

    def _encode_target(self, book: BookUnit) -> Path:
        """In-place output path for an encode: <source_folder>/<sanitized title>.m4b
        (falls back to the book id when there's no usable title)."""
        stem = sanitize_name(book.title or book.id) or book.id
        return book.source_folder / f"{stem}.m4b"

    def organize_targets(
        self, books: list[BookUnit], *, patterns: PathPatterns | None = None
    ) -> list[tuple[str, Path]]:
        """Pure dry-run: the (book_id, target_path) each book would organize to, computed
        from `patterns` (or the saved patterns). Encodes/moves nothing."""
        pats = patterns or self.ctx.patterns
        root = self.ctx.config.library_root or (default_db_path().parent / "library")
        return [(b.id, build_target_path(root, pats, self._canonical_book(b))) for b in books]

    def duplicate_destinations(
        self, *, patterns: PathPatterns | None = None
    ) -> list[DuplicateDestination]:
        """Library books that would organize to the same destination under the saved settings —
        the persist dry-run (`organize_targets`) over the whole library, grouped by colliding
        target path so a human can resolve the clash before organizing. In-library only: it
        compares previewed targets, not what already exists on disk."""
        # A titleless book has no real target (it collapses to a degenerate "…/.m4b") and would never
        # be persisted, so it can't be a genuine "when persisted" clash — exclude it from the compare.
        books = [b for b in self._hydrate(self.ctx.books.list_all()) if (b.title or "").strip()]
        by_id = {b.id: b for b in books}
        return [
            DuplicateDestination(
                target=path,
                books=[
                    CollidingBook(bid, by_id[bid].title or "(untitled)", by_id[bid].source_folder)
                    for bid in ids
                ],
            )
            for path, ids in duplicate_targets(self.organize_targets(books, patterns=patterns))
        ]

    def organize_preview(
        self, books: list[BookUnit], *, patterns: PathPatterns | None = None, encode: bool = True
    ) -> list[OrganizePreviewRow]:
        """Dry-run rows for the Persist preview: each book's organize destination and disposition
        (move / placed / clash), plus whether a blocking error will skip it. Writes nothing, and uses
        the same per-file `organize_disposition` the executor uses so the two cannot drift. When
        `encode` the destination is the produced M4B file; without encode it is the book folder the
        original files reorganize into."""
        pats = patterns or self.ctx.patterns
        library_root = self.ctx.config.library_root or (default_db_path().parent / "library")
        targets = dict(self.organize_targets(books, patterns=patterns))
        rows: list[OrganizePreviewRow] = []
        for b in books:
            target = targets[b.id]
            if encode:
                dest = target
                disp = organize_disposition([(b.output_path, target)])
            else:
                dest = target.parent
                disp = organize_disposition(self._reorg_pairs(b, pats, library_root))
            rows.append(
                OrganizePreviewRow(
                    book_id=b.id,
                    title=b.title or "(untitled)",
                    target=dest,
                    disposition=disp,
                    blocked=has_blocking_error(b),
                )
            )
        return rows

    def _reorg_pairs(
        self, book: BookUnit, patterns: PathPatterns, library_root: Path
    ) -> list[tuple[Path | None, Path]]:
        """The (current, target) file pairs a no-encode reorg of `book` would produce — the same
        computation `_persist_book` uses, for the preview's disposition. If the part order is
        ambiguous (missing/duplicate track numbers) the per-file targets are unknown, so fall back to
        the book folder as a single pair so the preview still reads move/clash without crashing."""
        cbook = self._canonical_book(book)
        tracks = _part_tracks(book)
        ordered = resolve_part_order(book.source_files, tracks)
        if ordered is None:
            return [(None, build_target_path(library_root, patterns, cbook).parent)]
        targets = build_reorg_targets(library_root, patterns, cbook, ordered)
        return [(sf.path, dst) for sf, dst in zip(ordered, targets, strict=True)]

    def _process_book(self, book: BookUnit, options: EncodeJobOptions,
                      encode_progress: Callable[[float], None] | None = None) -> BookProcessResult:
        """Persist one book, guaranteeing a readable reason on any failure. Wraps the worker so an
        unexpected error (permissions, disk, a bad path, a tag-write blow-up) is caught and recorded
        as a FAILED phase with its message — surfaced on At a Glance — instead of escaping the run
        and leaving the persist with no explanation. `encode_progress` receives the ffmpeg completion
        fraction [0, 1] while the encode runs."""
        try:
            return self._persist_book(book, options, encode_progress)
        except Exception as exc:  # persist must always report a reason, never crash the run
            logger.exception(f"persist failed for book {book.id} [{book.title!r}]")
            # Fail whichever phase was mid-flight (encode marks ENCODE running), else the organize
            # umbrella, so the failed step and its reason show up on the book.
            phase = Phase.ENCODE if state_of(book, Phase.ENCODE) is PhaseState.RUNNING else Phase.ORGANIZE
            return self._fail_persist(book, phase, f"{type(exc).__name__}: {exc}")

    def _fail_persist(self, book: BookUnit, phase: Phase, reason: str,
                      *, output_folder: Path | None = None) -> BookProcessResult:
        """Record a persist failure: mark `phase` FAILED with `reason`, persist it (so the failed
        step + its reason show on At a Glance), and return the matching failed result.

        `output_folder` is set when the failure happened AFTER the files were placed — tagging is
        the last step, so an organize can fail with its parts already at the destination. The
        post-move bookkeeping keys on it, and dropping it would strand moved files."""
        mark(book, phase, PhaseState.FAILED, detail=reason)
        resync_state(book)
        book.touch()
        self.ctx.books.upsert(book)
        return BookProcessResult(book_id=book.id, status="failed", detail=reason,
                                 output_folder=output_folder)

    def _persist_book(self, book: BookUnit, options: EncodeJobOptions,
                      encode_progress: Callable[[float], None] | None = None) -> BookProcessResult:
        """Run the selected operations for one book: encode (in place, untagged) ->
        organize (move) -> tag once at the resting path -> optional source delete."""
        # Backstop: a book with a blocking error (missing/corrupt files) can't be persisted — no
        # in-app edit fixes it and attempting would error. Skip it even if a stale UI let it through.
        if has_blocking_error(book):
            return BookProcessResult(book_id=book.id, status="skipped", detail="blocking error")

        if not options.encode:
            # No-encode reorg: copy/rename the original source files into the library,
            # naming multi-part books one file per part. No transcoding.
            if not book.source_files:
                return BookProcessResult(book_id=book.id, status="skipped", detail="no source files")
            if not options.organize:
                return BookProcessResult(book_id=book.id, status="done")
            library_root = self.ctx.config.library_root or (default_db_path().parent / "library")
            cbook = self._canonical_book(book)
            tracks = _part_tracks(book)
            ordered = resolve_part_order(book.source_files, tracks)
            if ordered is None:
                reason = (f"couldn't order {len(book.source_files)} part(s) — track numbers are "
                          "missing or duplicated, so the file order is ambiguous")
                return self._fail_persist(book, Phase.ORGANIZE, reason)
            targets = build_reorg_targets(
                library_root, options.patterns or self.ctx.patterns, cbook, ordered
            )
            pairs = list(zip([sf.path for sf in ordered], targets, strict=True))
            if organize_disposition([(s, d) for s, d in pairs]) == "clash":
                return BookProcessResult(book_id=book.id, status="skipped",
                                         detail="destination occupied by a different file")
            org = organize_book_parts(
                self.ctx.books, book, pairs,
                delete_sources=options.delete_sources,
            )
            if not org.moved or org.target_path is None:
                # a race collision after the disposition check -> skip, don't fail
                return BookProcessResult(book_id=book.id, status="skipped",
                                         detail=_organize_fail_detail(org))
            total = len(ordered)
            batch_id = new_batch_id()
            untagged: list[Path] = []
            for idx, dst in enumerate(targets, start=1):
                self.ctx.operations.record(OperationRecord(
                    batch_id=batch_id, book_id=book.id, op_type=_OP_ORGANIZE,
                    target=str(dst), before=None, outcome="ok",
                ))
                if not tag_file(
                    dst, cbook, operations=self.ctx.operations, batch_id=batch_id,
                    track=(idx if total > 1 else None),
                ):
                    # Keep going: the remaining parts should still get their tags. The verdict is
                    # per BOOK, taken once every part has been attempted.
                    logger.warning(f"track tag write failed for {dst} (book {book.id})")
                    untagged.append(dst)
            if untagged:
                # A failure on any file is a failure of the book. The parts are placed, so the
                # result still carries output_folder and the post-move bookkeeping runs — but
                # reporting "done" would hide a book whose files kept their old tags.
                return self._fail_persist(
                    book, Phase.TAG, _untagged_detail(untagged, total),
                    output_folder=targets[0].parent,
                )
            return BookProcessResult(
                book_id=book.id, status="done", output_folder=targets[0].parent
            )

        # Encode path: transcode all source files into a single VERIFIED m4b, then place it at its
        # settings-derived library path (folder pattern + naming) and tag it. An encoded book ALWAYS
        # rests at that path -- the same location Organize computes -- because an .m4b's home is the
        # library; the Organize toggle only governs the no-encode reorg of the original files above.
        # We still stage the encode in-place and move the verified file, so the library only ever
        # receives a complete, duration-verified m4b.
        # Gate on the target's disposition before encoding: a clash is a benign skip (don't encode an
        # unplaceable m4b); an already-placed m4b needs no re-encode, just a tag refresh.
        library_root = self.ctx.config.library_root or (default_db_path().parent / "library")
        org_target = build_target_path(
            library_root, options.patterns or self.ctx.patterns, self._canonical_book(book)
        )
        disp = organize_disposition([(book.output_path, org_target)])
        if disp == "clash":
            return BookProcessResult(book_id=book.id, status="skipped",
                                     detail="destination occupied by a different file")
        if disp == "placed":
            mark(book, Phase.ORGANIZE, PhaseState.FRESH)
            resync_state(book)
            book.touch()
            self.ctx.books.upsert(book)
            return self._tag_and_finish(book, book.output_path)

        target = self._encode_target(book)
        if target.exists() and target != book.output_path:
            return self._fail_persist(
                book, Phase.ENCODE, f"an encoded file already exists at the output path: {target}"
            )
        mark(book, Phase.ENCODE, PhaseState.RUNNING)
        resync_state(book)
        self.ctx.books.upsert(book)
        enc = encode_book(
            book, target, bitrate=self.ctx.config.transcode_bitrate,
            delete_sources=options.delete_sources, confirm_delete=options.delete_sources,
            chapters=book.chapters or None, progress=encode_progress,
        )
        if not enc.verified or enc.output_path is None:
            return self._fail_persist(book, Phase.ENCODE, f"encode failed: {enc.error or 'unknown error'}")
        book.output_path = enc.output_path
        mark(book, Phase.ENCODE, PhaseState.FRESH)
        resync_state(book)
        book.touch()
        self.ctx.books.upsert(book)

        # Always place the verified m4b at its library home (honor the settings path + naming), even
        # when Organize was not ticked -- an encoded book belongs in the library, not beside its
        # sources. organize_book is a no-op when the file is already at the target.
        org = organize_book(self.ctx.books, book, book.output_path, target=org_target)
        if not org.moved or org.target_path is None:
            # a race collision after the pre-encode disposition check -> skip, don't fail
            return BookProcessResult(book_id=book.id, status="skipped",
                                     detail=_organize_fail_detail(org))

        return self._tag_and_finish(book, book.output_path)

    def _tag_and_finish(self, book: BookUnit, resting: Path) -> BookProcessResult:
        """Record the resting-path operation, tag the file, and report the persist done."""
        batch_id = new_batch_id()
        self.ctx.operations.record(OperationRecord(
            batch_id=batch_id, book_id=book.id, op_type=_OP_ORGANIZE,
            target=str(resting), before=None, outcome="ok",
        ))
        if not tag_file(
            resting, self._canonical_book(book),
            operations=self.ctx.operations, batch_id=batch_id,
        ):
            logger.warning(f"tag write failed for {resting} (book {book.id})")
            return self._fail_persist(
                book, Phase.TAG, _untagged_detail([resting], 1), output_folder=resting.parent,
            )
        return BookProcessResult(
            book_id=book.id, status="done", output_folder=resting.parent
        )

    def _rederive_after_move(self, results: list[BookProcessResult]) -> None:
        """After a move (delete_sources) job, remove source book records and re-derive any
        scan roots that received the moved files. Keyed on `output_folder` — "were the files
        placed?" — not on the verdict: a book that organized but failed to tag still moved, and
        skipping its bookkeeping would leave a record pointing at sources that no longer exist. A
        failure BEFORE placement carries no output_folder, and a no-op combo (delete_sources
        without organize/encode) never moved anything, so both keep their records."""
        done_ids: list[str] = []
        dest_folders: set[Path] = set()
        for res in results:
            if res.output_folder is None:
                continue
            done_ids.append(res.book_id)
            if self.path_within_scan_paths(res.output_folder):
                # Re-derive the destination FOLDER, not its whole scan root — scoping the walk to
                # the organized folder(s) avoids os.walking the entire library after a move.
                dest_folders.add(res.output_folder)
        if done_ids:
            self.cleanup_remove(done_ids)
        if dest_folders:
            self.apply_scan(self.scan_preview(list(dest_folders)))
            self._graph_cache.clear()

    def _remove_empty_source_folders(self, books: list[BookUnit],
                                     results: list[BookProcessResult]) -> None:
        """After a move, delete each moved book's source folder if it is now completely empty. A
        folder still holding non-audio leftovers (cover art, .nfo) is left for an explicit delete."""
        by_id = {b.id: b for b in books}
        for res in results:
            if res.output_folder is not None:
                book = by_id.get(res.book_id)
                if book is not None:
                    file_ops.remove_if_empty(book.source_folder)

    async def run_encode_job(
        self,
        books: list[BookUnit],
        options: EncodeJobOptions,
        *,
        progress: Callable[[str, str], None] | None = None,
        cancel: CancelToken | None = None,
    ) -> EncodeJobResult:
        """Run the selected encode/organize/delete operations across `books` with
        bounded concurrency. Graceful cancel: a book not yet started after the token
        is set is reported 'cancelled'; in-flight books finish. `progress(book_id,
        status)` is called as each book moves through its steps."""
        sem = asyncio.Semaphore(max(1, options.concurrency))
        _terminal = {"encoded", "organized", "failed", "cancelled", "skipped"}

        with self.ctx.jobs.track("Encode + organize" if options.encode else "Organize") as job:
            counted = {"n": 0}
            job.progress(0, len(books), "")

            def _emit(book_id: str, status: str) -> None:
                if status in _terminal:
                    counted["n"] += 1
                    job.progress(counted["n"], len(books), status)
                if progress is not None:
                    progress(book_id, status)

            async def _one(book: BookUnit) -> BookProcessResult:
                if cancel is not None and cancel.cancelled:
                    _emit(book.id, "cancelled")
                    return BookProcessResult(book_id=book.id, status="cancelled")
                async with sem:
                    if cancel is not None and cancel.cancelled:
                        _emit(book.id, "cancelled")
                        return BookProcessResult(book_id=book.id, status="cancelled")
                    _emit(book.id, "encoding" if options.encode else "organizing")
                    if options.encode:
                        await self.ensure_cover_cached(book)

                    # Surface the running book's ffmpeg completion on the shared job panel, so a long
                    # single-book encode shows live progress instead of a frozen "encoding".
                    def _encode_progress(frac: float, _bid: str = book.id) -> None:
                        job.progress(counted["n"], len(books), f"encoding {_bid[:8]} {int(frac * 100)}%")

                    result = await asyncio.to_thread(
                        self._process_book, book, options,
                        _encode_progress if options.encode else None,
                    )
                    _emit(book.id, result.status)
                    return result

            results = list(await asyncio.gather(*(_one(b) for b in books)))
            if options.delete_sources:
                await asyncio.to_thread(self._rederive_after_move, results)
                await asyncio.to_thread(self._remove_empty_source_folders, books, results)
            return EncodeJobResult(results=results)

    def process_one(self, book: BookUnit, *, confirm_delete: bool = False) -> ProcessResult:
        """Encode + organize a single book (delegates to the unified worker, which
        handles encode-in-place, single-tag, and optional source delete)."""
        res = self._process_book(
            book, EncodeJobOptions(encode=True, organize=True, delete_sources=confirm_delete),
        )
        organized = res.status == "done" and book.state == BookState.ORGANIZED
        return ProcessResult(
            book_id=book.id,
            encoded=book.state in (BookState.ENCODED, BookState.ORGANIZED),
            organized=organized,
            detail=res.detail,
        )

    def process_ready(
        self,
        *,
        confirm_delete: bool = False,
        progress: Callable[[int, int, str], None] | None = None,
    ) -> list[ProcessResult]:
        ready = self.ready_books()
        total = len(ready)
        results: list[ProcessResult] = []
        for i, book in enumerate(ready, start=1):
            results.append(self.process_one(book, confirm_delete=confirm_delete))
            if progress is not None:
                progress(i, total, book.title or book.id)
        return results

    # --- external integrations (FR-7) ---
    async def trigger_abs_scan(self) -> bool:
        """Trigger an AudiobookShelf library scan. Returns False if ABS isn't
        configured or the scan failed (graceful degradation, FR-7.4)."""
        client = self.ctx.abs_client
        library_id = self.ctx.config.audiobookshelf_library_id
        if client is None or not library_id:
            return False
        try:
            await client.scan_library(library_id)
            return True
        except Exception as e:  # never let an integration failure crash the caller
            logger.warning(f"ABS scan failed: {e}")
            return False

    @staticmethod
    def import_ll_patterns(config_ini: Path) -> str:
        """Read the folder organize pattern from a LazyLibrarian config.ini, for
        the Settings importer. Returns the folder pattern; raises FileNotFoundError
        when the path does not exist. File/multi-part naming is Colophon's own and
        is not imported."""
        if not config_ini.exists():
            raise FileNotFoundError(config_ini)
        return read_audiobook_patterns(config_ini).folder
