"""Ingest service: scan a directory into persisted BookUnit candidates.

Scanning is non-destructive: an already-known folder keeps all of its app state
(cover, confidence, state, chapters, genres/tags, manual confirmation) and edited
fields; only empty fields are filled and the on-disk file list is refreshed.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

from colophon.adapters.audio import read_audio_metadata
from colophon.adapters.repository.store import BookUnitRepo, GraphStore
from colophon.adapters.scan import BookUnitFiles, group_book_units
from colophon.core.audio_quality import mixed_quality_finding
from colophon.core.classify import FileFeatures, classify
from colophon.core.dirinfer import parse_scheme
from colophon.core.filename_parser import compile_template
from colophon.core.graph import DirectoryNode
from colophon.core.graph_records import EdgeRecord, NodeRecord, graph_records
from colophon.core.identity_doubts import refresh_identity_doubts
from colophon.core.models import (
    WEAK_PROV,
    BookUnit,
    NodeOverride,
    Phase,
    PhaseState,
    Provenance,
    SourceFile,
)
from colophon.core.phases import LOCAL, invalidate_from, mark, resync_state, state_of
from colophon.core.reassociate import is_missing, reassociate
from colophon.services.identify import (
    Evidence,
    gather,
    identify_hard,
    identify_weak,
    run_identify,
)

logger = logging.getLogger(__name__)
progress_logger = logging.getLogger("colophon.progress")

_RECONCILED_FIELDS = (
    "title", "subtitle", "authors", "narrators", "series",
    "publish_year", "publisher", "description", "asin", "isbn",
)


@dataclass
class WarmCache:
    """A path -> cached SourceFile map for a warm SEARCH. `take(path)` returns the cached SourceFile
    (tags, duration, everything) ONLY when the on-disk file is unchanged (same mtime_ns + size) and
    carries tags; otherwise None (the caller cold-reads). Counts warm hits vs cold misses for metrics.
    take() returns a SHARED reference to the cached SourceFile, callers must not mutate it in place (the
    codebase updates SourceFiles copy-on-write via model_copy)."""
    by_path: dict[str, SourceFile]
    warm: int = 0
    cold: int = 0

    @classmethod
    def build(cls, repo) -> WarmCache:
        return cls({str(sf.path): sf
                    for b in repo.list_all() for sf in b.source_files if sf.tags is not None})

    def take(self, path: Path) -> SourceFile | None:
        cached = self.by_path.get(str(path))
        if cached is not None and cached.tags is not None:
            try:
                st = path.stat()
            except OSError:
                st = None
            if st is not None and cached.mtime_ns == st.st_mtime_ns and cached.size == st.st_size:
                self.warm += 1
                return cached
        self.cold += 1
        return None


@dataclass
class ScanPlan:
    units: list[BookUnit] = field(default_factory=list)
    new_books: int = 0
    existing_books: int = 0
    fields_filled: int = 0
    files_added: int = 0
    reconciled_folders: set[Path] = field(default_factory=set)
    graph_nodes: list[NodeRecord] = field(default_factory=list)
    graph_edges: list[EdgeRecord] = field(default_factory=list)


def auto_scan_needs_confirmation(plan: ScanPlan) -> bool:
    """A scan-on-open result is auto-applied only when it adds no new books; a result that
    discovers new books is held for the user to confirm (it changes the library's size).
    Existing-book updates are non-destructive fill-empty, so they never need confirmation."""
    return plan.new_books > 0


class ScanScope(StrEnum):
    NEW_ONLY = "new_only"   # add newly-discovered books; skip already-known ones
    UPDATE = "update"       # known books: re-run selected phases where stale/pending
    REFRESH = "refresh"     # known books: force selected phases even if fresh


@dataclass
class ScanOptions:
    scope: ScanScope = ScanScope.NEW_ONLY
    phases: frozenset[Phase] = field(default_factory=lambda: frozenset(LOCAL))
    book_ids: set[str] | None = None   # reserved for the selection-scoped follow-up


def _with_quality_finding(book: BookUnit) -> None:
    """Append the MIXED_QUALITY finding (if any) to a fully-scanned book, from its source files."""
    mq = mixed_quality_finding(book.source_files)
    if mq is not None:
        book.findings = [*book.findings, mq]


def _empty_fields(book: BookUnit) -> set[str]:
    out: set[str] = set()
    for name in _RECONCILED_FIELDS:
        value = getattr(book, name)
        if value is None or value == "" or value == []:
            out.add(name)
    return out


def _files_changed(book: BookUnit, current_paths: list[Path]) -> bool:
    """True if the book's files on disk differ from its stored fingerprint — a file added or removed,
    or any file's (mtime_ns, size) changed since the last scan. An un-stat-able path counts as
    changed (conservative: never silently keep stale metadata). Cheap: one stat per file, no parse."""
    stored = {sf.path: (sf.mtime_ns, sf.size) for sf in book.source_files}
    if set(current_paths) != set(stored):
        return True
    for p in current_paths:
        try:
            st = p.stat()
        except OSError:
            return True
        if (st.st_mtime_ns, st.st_size) != stored[p]:
            return True
    return False


def _run_local(
    book: BookUnit,
    phase: Phase,
    *,
    root: Path,
    pattern: object,
    scheme: object,
    unit_files: list[Path] | None = None,
    single_book_folders: frozenset[str] = frozenset(),
    partitioned_folders: dict[str, list[list[str]]] | None = None,
    warm: WarmCache | None = None,
) -> None:
    """Execute one local phase's work for `book`.

    SEARCH: re-probe source_files from on-disk audio (requires unit_files).
    CATEGORIZE: build FileFeatures and run classify; sets classification fields.
    IDENTIFY: read embedded/datafile/filename/directory fields; calls reconcile.

    Raises on failure — callers decide how to mark the phase (FRESH or FAILED).
    `unit_files` is required for SEARCH; ignored for CATEGORIZE and IDENTIFY.
    """
    if phase is Phase.SEARCH:
        if unit_files is None:
            raise ValueError("unit_files required for SEARCH phase")
        book.source_files = []
        for p in unit_files:
            cached = warm.take(p) if warm is not None else None
            if cached is not None:
                book.source_files.append(cached)              # warm: reuse tags/duration/all
            else:
                sf, tags = read_audio_metadata(p)             # cold: new or changed file
                book.source_files.append(sf.model_copy(update={"tags": tags}))
        logger.debug(f"scan {book.source_folder}: SEARCH probed {len(book.source_files)} files")

    elif phase is Phase.CATEGORIZE:
        features = [
            FileFeatures(
                path=sf.path, ext=sf.ext, duration_seconds=sf.duration_seconds,
                tags=sf.tags if sf.tags is not None else read_audio_metadata(sf.path)[1],
                true_ext=sf.true_ext,
            )
            for sf in book.source_files
        ]
        result = classify(book.source_folder, root, features,
                          template_pattern=pattern, scheme_patterns=scheme,
                          force_single=str(book.source_folder) in single_book_folders,
                          partition=(partitioned_folders or {}).get(str(book.source_folder)))
        book.content_kind = result.content_kind
        book.folder_kind = result.folder_kind
        book.classification_confidence = result.confidence
        book.classification_signals = result.signals
        book.findings = result.findings
        _with_quality_finding(book)
        book.detected_works = result.detected_works
        if logger.isEnabledFor(logging.DEBUG):
            logger.debug(
                f"scan {book.source_folder}: CATEGORIZE content_kind={book.content_kind.value} "
                f"folder_kind={book.folder_kind.value} works={len(book.detected_works)} "
                f"signals={[(s.name, s.points) for s in book.classification_signals]}"
            )

    elif phase is Phase.IDENTIFY:
        run_identify(book, root=root, pattern=pattern, scheme=scheme)

    else:
        raise ValueError(f"_run_local: unsupported phase {phase!r}")


def run_local_phases(
    book: BookUnit, phases: frozenset[Phase], *, force: bool,
    root: Path, pattern: object, scheme: object,
    unit_files: list[Path] | None = None,
    single_book_folders: frozenset[str] = frozenset(),
    partitioned_folders: dict[str, list[list[str]]] | None = None,
    warm: WarmCache | None = None,
) -> None:
    """Run the requested LOCAL phases for `book`, in pipeline order. A phase runs when
    `force` or its state is STALE/PENDING (so non-force mirrors the old refresh_local).
    FRESH on success; FAILED stops the chain. Always resyncs the derived state."""
    def _should(phase: Phase) -> bool:
        return phase in phases and (force or state_of(book, phase) in (PhaseState.STALE, PhaseState.PENDING))

    if unit_files is None and _should(Phase.SEARCH):
        units = group_book_units(root)
        match = next((u for u in units if u.folder == book.source_folder), None)
        unit_files = match.files if match else []

    for phase in (Phase.SEARCH, Phase.CATEGORIZE, Phase.IDENTIFY):
        if not _should(phase):
            continue
        try:
            _run_local(book, phase, root=root, pattern=pattern, scheme=scheme,
                       unit_files=unit_files, single_book_folders=single_book_folders,
                       partitioned_folders=partitioned_folders, warm=warm)
            mark(book, phase, PhaseState.FRESH)
        except Exception as e:  # a local phase must not crash the caller
            logger.warning(f"local phase {phase} failed for {book.source_folder}: {e}")
            mark(book, phase, PhaseState.FAILED, detail=str(e))
            break
    resync_state(book)


def refresh_local(book: BookUnit, *, root: Path, template: str, directory_scheme: str) -> None:
    """Re-run the STALE/PENDING local phases for one already-known book, in order.
    FRESH on success; FAILED stops the chain. Mirrors plan_scan's per-book body."""
    run_local_phases(
        book, frozenset(LOCAL), force=False,
        root=root, pattern=compile_template(template), scheme=parse_scheme(directory_scheme),
    )


def _forced_single(units: list[BookUnitFiles], single_book_folders: frozenset[str]) -> frozenset[str]:
    """The folders CATEGORIZE must treat as exactly one book.

    A folded unit — a book whose discs each sat in their own folder — is one book by structure, and
    structure is much harder evidence than the embedded tags. A real six-disc rip carried
    `Tom Chancy`/`Shadow Warriors`, then no artist and album `Disk3`, then
    `Tom Clancy Shadow Warriors Last Disk`: the grouping election read three different albums and
    split the folded book straight back apart along the tag boundary.

    So a fold makes the same assertion a user's manual Combine does, through the same input.
    """
    return single_book_folders | {str(u.folder) for u in units if u.folded}


def _scan_label(folder: Path, root: Path) -> str:
    """A readable per-folder progress label: the folder path relative to the scan root,
    or its bare name when it is not under root."""
    try:
        return str(folder.relative_to(root))
    except ValueError:
        return folder.name


def _plan_scan_all(repo: BookUnitRepo, root: Path, *, template: str, directory_scheme: str = "",
                   progress: Callable[[int, int, str], None] | None = None,
                   fresh: bool = False,
                   single_book_folders: frozenset[str] = frozenset(),
                   partitioned_folders: dict[str, list[list[str]]] | None = None,
                   warm: WarmCache | None = None) -> ScanPlan:
    """Compute what a scan of `root` would do, without writing anything."""
    pattern = compile_template(template)
    scheme = parse_scheme(directory_scheme)
    plan = ScanPlan()
    units = group_book_units(root)
    single_book_folders = _forced_single(units, single_book_folders)
    total = len(units)
    for i, unit in enumerate(units, start=1):
        if progress is not None:
            progress(i, total, _scan_label(unit.folder, root))
        existing = None if fresh else repo.get(BookUnit.id_for(unit.folder))
        book = existing if existing is not None else BookUnit.new(source_folder=unit.folder)

        # SEARCH phase — capture prior paths before probing for files_added accounting
        prior_paths = {sf.path for sf in book.source_files}
        _run_local(book, Phase.SEARCH, root=root, pattern=pattern, scheme=scheme,
                   unit_files=unit.files, warm=warm)
        mark(book, Phase.SEARCH, PhaseState.FRESH)
        plan.files_added += len({sf.path for sf in book.source_files} - prior_paths)

        # CATEGORIZE phase
        try:
            _run_local(book, Phase.CATEGORIZE, root=root, pattern=pattern, scheme=scheme,
                       single_book_folders=single_book_folders,
                       partitioned_folders=partitioned_folders)
            mark(book, Phase.CATEGORIZE, PhaseState.FRESH)
        except Exception as e:  # classification must never fail a scan
            logger.warning(f"classification failed for {unit.folder}: {e}")
            mark(book, Phase.CATEGORIZE, PhaseState.FAILED, detail=str(e))

        # IDENTIFY phase
        before_empty = _empty_fields(book) if existing is not None else set()
        _run_local(book, Phase.IDENTIFY, root=root, pattern=pattern, scheme=scheme)
        mark(book, Phase.IDENTIFY, PhaseState.FRESH)
        resync_state(book)

        if existing is not None:
            plan.existing_books += 1
            plan.fields_filled += len(before_empty - _empty_fields(book))
        else:
            plan.new_books += 1

        plan.units.append(book)
    if warm is not None:
        progress_logger.info(f"scan {root.name}: warm SEARCH reused {warm.warm} file(s), cold-read {warm.cold}")
    return plan


def plan_scan(repo: BookUnitRepo, root: Path, *, template: str, directory_scheme: str = "",
              options: ScanOptions | None = None, inference_root: Path | None = None,
              progress: Callable[[int, int, str], None] | None = None,
              fresh: bool = False,
              single_book_folders: frozenset[str] = frozenset(),
              partitioned_folders: dict[str, list[list[str]]] | None = None,
              warm: WarmCache | None = None) -> ScanPlan:
    """Compute what a scan of `root` would do, without writing anything.
    `options is None` keeps the legacy behavior (all books, all local phases).
    `inference_root` (default `root`) is the scan path used for classify/dir-inference depth.
    `single_book_folders` forces those folders' audio to one book (a user's Combine).
    `partitioned_folders` applies a stored manual split to those folders during classify.
    `progress(done, total, label)` fires once per folder as it is processed."""
    if options is None:
        return _plan_scan_all(repo, root, template=template,
                              directory_scheme=directory_scheme, progress=progress, fresh=fresh,
                              single_book_folders=single_book_folders,
                              partitioned_folders=partitioned_folders, warm=warm)
    if options.scope is ScanScope.NEW_ONLY:
        return _plan_scan_new_only(repo, root, options.phases, template=template,
                                   directory_scheme=directory_scheme,
                                   inference_root=inference_root, progress=progress,
                                   single_book_folders=single_book_folders,
                                   partitioned_folders=partitioned_folders, warm=warm)
    return _plan_scan_reprocess(repo, root, options.phases,
                                force=options.scope is ScanScope.REFRESH,
                                template=template, directory_scheme=directory_scheme,
                                inference_root=inference_root, progress=progress,
                                single_book_folders=single_book_folders,
                                partitioned_folders=partitioned_folders, warm=warm)


def _plan_scan_new_only(repo: BookUnitRepo, root: Path, phases: frozenset[Phase], *,
                        template: str, directory_scheme: str,
                        inference_root: Path | None = None,
                        progress: Callable[[int, int, str], None] | None = None,
                        single_book_folders: frozenset[str] = frozenset(),
                        partitioned_folders: dict[str, list[list[str]]] | None = None,
                        warm: WarmCache | None = None) -> ScanPlan:
    """Ingest only books not already known; run the selected local phases on each.
    SEARCH is always run for a new book (probing is intrinsic to discovery)."""
    pattern = compile_template(template)
    scheme = parse_scheme(directory_scheme)
    inf_root = inference_root or root
    plan = ScanPlan()
    units = group_book_units(root)
    single_book_folders = _forced_single(units, single_book_folders)
    total = len(units)
    for i, unit in enumerate(units, start=1):
        if progress is not None:
            progress(i, total, _scan_label(unit.folder, root))
        if repo.get(BookUnit.id_for(unit.folder)) is not None:
            continue
        book = BookUnit.new(source_folder=unit.folder)
        run_local_phases(book, phases | {Phase.SEARCH}, force=False,
                         root=inf_root, pattern=pattern, scheme=scheme, unit_files=unit.files,
                         single_book_folders=single_book_folders,
                         partitioned_folders=partitioned_folders, warm=warm)
        plan.new_books += 1
        plan.files_added += len(book.source_files)
        plan.units.append(book)
    if warm is not None:
        progress_logger.info(f"scan {root.name}: warm SEARCH reused {warm.warm} file(s), cold-read {warm.cold}")
    return plan


def _plan_scan_reprocess(repo: BookUnitRepo, root: Path, phases: frozenset[Phase], *,
                         force: bool, template: str, directory_scheme: str,
                         inference_root: Path | None = None,
                         progress: Callable[[int, int, str], None] | None = None,
                         single_book_folders: frozenset[str] = frozenset(),
                         partitioned_folders: dict[str, list[list[str]]] | None = None,
                         warm: WarmCache | None = None) -> ScanPlan:
    """UPDATE (force=False) / REFRESH (force=True): add new books and re-process known ones
    in `root`. New books run the selected phases (always incl. SEARCH); known books re-run
    the selected phases — only STALE/PENDING unless `force`."""
    pattern = compile_template(template)
    scheme = parse_scheme(directory_scheme)
    inf_root = inference_root or root
    plan = ScanPlan()
    units = group_book_units(root)
    single_book_folders = _forced_single(units, single_book_folders)
    total = len(units)
    for i, unit in enumerate(units, start=1):
        if progress is not None:
            progress(i, total, _scan_label(unit.folder, root))
        existing = repo.get(BookUnit.id_for(unit.folder))
        book = existing if existing is not None else BookUnit.new(source_folder=unit.folder)
        run_phases = phases if existing is not None else (phases | {Phase.SEARCH})
        before_empty = _empty_fields(book) if existing is not None else set()
        prior_paths = {sf.path for sf in book.source_files}

        # Disk change-detection: a known book whose files changed on disk (mtime/size, or a file
        # added/removed) is re-derived; an unchanged one keeps its FRESH phases and is skipped.
        # REFRESH (force) re-runs regardless, so this only bites the fast UPDATE path.
        if existing is not None and not force and _files_changed(book, unit.files):
            invalidate_from(book, Phase.SEARCH)

        run_local_phases(book, run_phases, force=force, root=inf_root,
                         pattern=pattern, scheme=scheme, unit_files=unit.files,
                         single_book_folders=single_book_folders,
                         partitioned_folders=partitioned_folders, warm=warm)

        plan.files_added += len({sf.path for sf in book.source_files} - prior_paths)
        if existing is not None:
            plan.existing_books += 1
            plan.fields_filled += len(before_empty - _empty_fields(book))
        else:
            plan.new_books += 1
        plan.units.append(book)
    if warm is not None:
        progress_logger.info(f"scan {root.name}: warm SEARCH reused {warm.warm} file(s), cold-read {warm.cold}")
    return plan


def _merge_plan(into: ScanPlan, other: ScanPlan) -> None:
    """Accumulate `other` into `into` (units, counters, and graph records)."""
    into.units.extend(other.units)
    into.new_books += other.new_books
    into.existing_books += other.existing_books
    into.fields_filled += other.fields_filled
    into.files_added += other.files_added
    into.reconciled_folders |= other.reconciled_folders
    into.graph_nodes.extend(other.graph_nodes)
    into.graph_edges.extend(other.graph_edges)


def plan_rescan_folders(
    repo: BookUnitRepo,
    folders: Iterable[Path],
    *,
    options: ScanOptions | None = None,
    template: str,
    directory_scheme: str = "",
    inference_root_for: Callable[[Path], Path],
    node_overrides: dict[str, NodeOverride] | None = None,
    known_franchises: dict[str, str] | None = None,
    single_book_folders: frozenset[str] = frozenset(),
    partitioned_folders: dict[str, list[list[str]]] | None = None,
    known_series: dict[str, str] | None = None,
    progress: Callable[[int, int, str], None] | None = None,
) -> ScanPlan:
    """Selection-scoped rebuild: re-scan each distinct `folder` through the full graph scan, so a
    book that shares a multi-book folder is re-clustered, split, and identified IN CONTEXT rather
    than re-probed to own its whole folder. (The old per-book path ballooned a single-file book into
    the entire folder and mis-read its author from the first file's tag.)

    Each folder is scanned as its own root with `inference_root_for(folder)` supplying the real scan
    root for directory inference. The scan is non-destructive (fill-empty, manual edits/app state
    preserved), so re-touching a folder's other books is safe."""
    combined = ScanPlan()
    for folder in dict.fromkeys(folders):   # de-dup, order-stable
        plan = plan_scan_graph(
            repo, folder, template=template, directory_scheme=directory_scheme,
            options=options, inference_root=inference_root_for(folder),
            node_overrides=node_overrides, known_franchises=known_franchises,
            single_book_folders=single_book_folders,
            partitioned_folders=partitioned_folders, known_series=known_series, progress=progress,
        )
        _merge_plan(combined, plan)
    return combined


# Durable app state carried across an id churn: a re-associated book keeps these from
# its prior record regardless of how its content re-clustered. Identity fields (title,
# authors, series, publisher, ...) are NOT here — they are re-derived every scan. Nor is
# `state` — it is a derived cache that resync_state recomputes from phases after adoption.
_DURABLE_APP_STATE = (
    "cover_path", "cover_url", "output_path", "chapters", "genres", "tags",
    "confidence", "confidence_signals", "manually_confirmed", "acknowledged_findings",
    "skipped",
)


def _adopt_app_state(unit: BookUnit, matched: BookUnit) -> None:
    """Transplant `matched`'s durable id, app state, and manual edits onto the freshly-
    derived `unit` in place. Used when re-association matches a projected book to a prior
    record with a *different* id (a true content churn): the durable record follows the
    content while the projection's just-derived identity stands for non-manual fields.
    `created_at` is frozen, so the heir keeps its own creation timestamp.

    Every field `matched` marked MANUAL (its value + provenance) is carried so a re-cluster
    never silently wipes a hand-curated title/author/asin/etc. Because only MANUAL fields
    carry, a rederived-away datafile field is not resurrected."""
    unit.id = matched.id
    for name in _DURABLE_APP_STATE:
        setattr(unit, name, getattr(matched, name))
    for key, src in matched.provenance.items():
        if src == Provenance.MANUAL.value and hasattr(unit, key):
            setattr(unit, key, getattr(matched, key))
            unit.provenance[key] = src


def _gather_for_weak(
    unit: BookUnit, *, root: Path, pattern: object, scheme: object, multi_folder: bool,
) -> Evidence | None:
    """Gather (read-only) Evidence for a FRESH container so the deferred weak pass can re-attribute
    it from its classified role. Never mutates identity; returns None if reading its files fails so
    the container simply keeps the identity build_graph already gave it."""
    try:
        return gather(unit, root=root, pattern=pattern, scheme=scheme, multi_folder=multi_folder)  # type: ignore[arg-type]
    except Exception as e:  # a container must persist even if its files can't be re-read
        logger.warning(f"container evidence gather failed for {unit.source_folder}: {e}")
        return None


def _adopt_and_identify_hard(
    unit: BookUnit, matched: BookUnit | None, *, root: Path, pattern: object,
    scheme: object, multi_folder: bool = False,
) -> tuple[BookUnit, Evidence | None]:
    """Adopt one projected BookUnit onto its prior record and run only the HARD identity
    stage (embedded tags + datafile), returning `(unit, evidence)` so the caller can run the
    WEAK stage after classification with the folder's classified role. Reassociation (FRESH-
    container vs leaf branches, durable-state adoption) works exactly as a full identify would;
    only the identify call is split into hard-now / weak-later.

    Two projection shapes are re-associated differently:

    - A FRESH container (plan_scan already identified it, and — for a stable same-id
      folder — already merged its prior state onto it) is authoritative on hard identity.
      When `matched` is the same record plan_scan loaded (`matched.id == unit.id`) the
      projection IS the merged record, so we keep it untouched. When `matched` is a
      different prior record (a true id churn), we transplant `matched`'s durable id and
      app state onto the freshly-derived container. Either way we still gather its Evidence
      and hand it to the deferred weak pass: build_graph's plan_scan ran the LEGACY (role=
      None) weak attribution, so a folder-echo title/author it produced must be re-attributed
      from the folder's now-classified role. `identify_weak` only fills empty/weak fields, so
      re-running it never disturbs a hard-sourced field.
    - A leaf (IDENTIFY not FRESH) is not yet identified at projection time, so `matched`
      is the base: keep its state and filled identity, refresh structural fields, fill
      empty identity, then run only the HARD IDENTIFY stage on its own file subset. The
      returned Evidence feeds the deferred weak pass.
    """
    if matched is not None and state_of(unit, Phase.IDENTIFY) is PhaseState.FRESH:
        if matched.id != unit.id:
            _adopt_app_state(unit, matched)  # true churn: carry the durable record over
        unit.missing = False  # re-seen -> clear any stale missing flag
        resync_state(unit)
        unit.touch()
        return unit, _gather_for_weak(unit, root=root, pattern=pattern, scheme=scheme,
                                      multi_folder=multi_folder)

    if state_of(unit, Phase.IDENTIFY) is PhaseState.FRESH:
        resync_state(unit)
        unit.touch()
        return unit, _gather_for_weak(unit, root=root, pattern=pattern, scheme=scheme,
                                      multi_folder=multi_folder)

    if matched is not None:
        # Leaf: `matched` is the base — keep its durable id, cover/confidence/state/manual
        # edits and filled identity; refresh the structural fields the new projection
        # brings and fill its empty identity from the projection.
        matched.source_files = unit.source_files
        matched.content_kind = unit.content_kind
        matched.detected_works = unit.detected_works
        # Findings are structural (from the same CATEGORIZE as content_kind/detected_works), so
        # refresh them too — else a stale container-level finding (e.g. "N distinct works in an
        # author folder") sticks to a leaf that has since been split into a clean single book.
        matched.findings = unit.findings
        _with_quality_finding(matched)
        # Fill empty identity from the projection, and also REFRESH a weak (folder/filename-derived)
        # value with the projection's fresher one. A leaf whose author was mislabeled from the
        # filename must upgrade to the tag the fan-out now reads, instead of the stale weak value
        # sticking across rescans (which forced its identity confidence to 0 until the book was
        # removed and re-scanned). Hard identity (tag/datafile/match/manual) the user or a source set
        # is never overwritten.
        def _refreshable(field: str) -> bool:
            return not getattr(matched, field) or matched.provenance.get(field) in WEAK_PROV
        if unit.title and _refreshable("title"):
            matched.title = unit.title
            matched.provenance["title"] = unit.provenance.get("title", "")
        if unit.authors and _refreshable("authors"):
            matched.authors = list(unit.authors)
            matched.provenance["authors"] = unit.provenance.get("authors", "")
        if unit.series and _refreshable("series"):
            matched.series = list(unit.series)
            matched.provenance["series"] = unit.provenance.get("series", "")
        matched.missing = False  # re-seen -> clear any stale missing flag
        unit = matched

    mark(unit, Phase.SEARCH, PhaseState.FRESH)      # files were probed at container level
    mark(unit, Phase.CATEGORIZE, PhaseState.FRESH)  # being SINGLE is its categorization
    try:
        evidence = identify_hard(unit, root=root, pattern=pattern, scheme=scheme,
                                 multi_folder=multi_folder)
    except Exception as e:  # a leaf must persist even if IDENTIFY fails (minimal identity)
        logger.warning(f"leaf IDENTIFY(hard) failed for {unit.source_folder} [{unit.title!r}]: {e}")
        mark(unit, Phase.IDENTIFY, PhaseState.FAILED, detail=str(e))
        resync_state(unit)
        unit.touch()
        return unit, None
    return unit, evidence


def _finish_identify_weak(unit: BookUnit, evidence: Evidence, *, role: str | None,
                          known_series: dict[str, str] | None = None) -> None:
    """Run the deferred WEAK identity stage for a leaf whose hard stage ran in
    `_adopt_and_identify_hard`, driven by its folder's classified `role`. Marks IDENTIFY
    FRESH and resyncs. A leaf whose hard stage failed carries no evidence and never reaches
    here (see the caller's `evidence is not None` guard)."""
    try:
        identify_weak(unit, evidence, role=role)
        # Author is resolved by node_classify before this deferred weak pass, so resolve the title by
        # ballot now (final identity step, persists): drop the author/series tokens and penalize any
        # candidate equal to the author, recovering a title that smuggled the author in.
        from colophon.core.title_evidence import resolve_title
        resolve_title(unit)
        # Known-series cross-reference: a still-series-less book whose tokens name a series ALREADY
        # known to the library graph adopts it. Runs AFTER resolve_title so the resolved title/author
        # are excluded from series contention (a token playing another role is never the series).
        # Skipped for a book whose committed title is itself junk ('G', '='): its identity is
        # unreliable, so a stem/album token would attach a spurious series to a broken record.
        from colophon.core.metadata_quality import is_junk_title
        if known_series and not unit.series and not (unit.title and is_junk_title(unit.title)):
            from colophon.core.known_entity import match_known_series
            from colophon.core.models import SeriesRef
            cands = ([unit.source_folder.name]
                     + [sf.path.stem for sf in unit.source_files[:3]]
                     + [sf.tags.album for sf in unit.source_files[:3] if sf.tags and sf.tags.album])
            name = match_known_series(cands, known_series, exclude=[unit.title or "", *unit.authors])
            if name:
                unit.series = [SeriesRef(name=name)]
                unit.provenance["series"] = Provenance.GRAPHING.value
        mark(unit, Phase.IDENTIFY, PhaseState.FRESH)
    except Exception as e:  # a leaf must persist even if IDENTIFY fails (minimal identity)
        logger.warning(f"leaf IDENTIFY(weak) failed for {unit.source_folder} [{unit.title!r}]: {e}")
        mark(unit, Phase.IDENTIFY, PhaseState.FAILED, detail=str(e))
    resync_state(unit)
    unit.touch()


def plan_scan_graph(
    repo: BookUnitRepo, root: Path, *, template: str, directory_scheme: str = "",
    options: ScanOptions | None = None, inference_root: Path | None = None,
    progress: Callable[[int, int, str], None] | None = None,
    node_overrides: dict[str, NodeOverride] | None = None,
    known_franchises: dict[str, str] | None = None,
    single_book_folders: frozenset[str] = frozenset(),
    partitioned_folders: dict[str, list[list[str]]] | None = None,
    known_series: dict[str, str] | None = None,
) -> ScanPlan:
    """Graph-routed planner: persist `project(build_graph(...))` — single containers and
    multi-book leaves — with per-leaf IDENTIFY and state preservation. `reconciled_folders`
    are the folders it fully recomputed, so commit can prune what their unit set replaced.
    `single_book_folders` forces those folders to one book (a user's Combine).
    `partitioned_folders` applies a stored manual split to those folders during classify."""
    # Lazy import: graph_build imports plan_scan from this module, so a module-scope
    # import of build_graph would create an import cycle.
    from collections import defaultdict

    from colophon.core.graph_classify import classify_graph
    from colophon.core.graph_records import fill_book_franchise
    from colophon.core.graph_resolve import propagate_overrides
    from colophon.core.node_classify import classify_nodes
    from colophon.services.graph_build import build_graph, project

    pattern = compile_template(template)
    scheme = parse_scheme(directory_scheme)
    inf_root = inference_root or root

    _t0 = time.perf_counter()

    def _phase(name: str) -> None:
        nonlocal _t0
        now = time.perf_counter()
        logger.debug(f"plan_scan_graph[{root.name}]: {name} took {now - _t0:.2f}s")
        _t0 = now

    graph = build_graph(
        repo, root, template=template, directory_scheme=directory_scheme,
        options=options, inference_root=inference_root, progress=progress,
        single_book_folders=single_book_folders,
        partitioned_folders=partitioned_folders,
    )
    _phase("build_graph")

    projected = project(graph)
    by_folder: dict[Path, list[BookUnit]] = defaultdict(list)
    for unit in projected:
        by_folder[unit.source_folder].append(unit)

    # The folder walk (build_graph) reported its own progress; identify is the long per-book phase,
    # so keep the bar moving through it — otherwise it sits at N/N folders for the whole identify.
    identify_total = len(projected)
    plan = ScanPlan()
    # Per-adopted-unit bookkeeping captured at hard-adopt time so the weak pass (which runs after
    # classification) sees the final field set before fields_filled/files_added are counted.
    evidence_by_id: dict[str, Evidence] = {}
    before_empty_by_id: dict[str, set[str]] = {}
    prior_paths_by_id: dict[str, set[Path]] = {}
    matched_ids: set[str] = set()
    # HARD identity stage (embedded tags + datafile) per projected book, keeping the gathered
    # Evidence so the WEAK stage can run after classification with the folder's classified role.
    for folder, units in by_folder.items():
        # More than one book projected into this folder means it's a split multi-book folder, so a
        # folder-level container datafile is not any single leaf's own identity.
        multi_folder = len(units) > 1
        # `repo.get` reads fresh from the DB (not the cache), so mutating `matched` is safe.
        existing = [b for b in (repo.get(i) for i in repo.ids_in_folder(folder)) if b is not None]
        for unit, matched in reassociate(units, existing):
            before_empty = _empty_fields(matched) if matched is not None else set()
            prior_paths = {sf.path for sf in matched.source_files} if matched is not None else set()
            adopted, evidence = _adopt_and_identify_hard(
                unit, matched, root=inf_root, pattern=pattern, scheme=scheme,
                multi_folder=multi_folder)
            before_empty_by_id[adopted.id] = before_empty
            prior_paths_by_id[adopted.id] = prior_paths
            if evidence is not None:
                evidence_by_id[adopted.id] = evidence
            if matched is not None:
                matched_ids.add(adopted.id)
            plan.units.append(adopted)
            plan.reconciled_folders.add(folder)
            if progress is not None:
                progress(len(plan.units), identify_total,
                         f"Identifying: {adopted.title or adopted.source_folder.name}")
    _phase(f"adopt+identify(hard) ({len(plan.units)} units)")
    classify_graph(graph, root=root)
    _phase("classify_graph")
    classify_nodes(graph, plan.units, root=root, overrides=node_overrides or {},
                   known_franchises=known_franchises or {}, directory_scheme=directory_scheme,
                   filename_template=template)
    _phase("classify_nodes")
    if node_overrides:
        propagate_overrides(graph, plan.units, root=root)
        _phase("propagate_overrides")
    # WEAK identity stage, deferred until AFTER classification so it commits identity's echo tiers
    # (directory decompose, filename) driven by the folder node's classified role. Only leaves that
    # ran the hard stage carry Evidence; a FRESH container was fully identified by build_graph.
    for unit in plan.units:
        evidence = evidence_by_id.get(unit.id)
        if evidence is None:
            continue
        node = graph.directories.get(DirectoryNode.id_for(unit.source_folder))
        role = node.kind if node is not None else None
        _finish_identify_weak(unit, evidence, role=role, known_series=known_series)
    _phase("identify(weak)")
    for _b in plan.units:
        fill_book_franchise(graph, _b, root)
    # classify_nodes stamped each unit's local-identification confidence; the identity finished by
    # the weak stage may have moved fields, so re-derive state now that identity is complete
    # (else a locally-confident book would persist as NEEDS_REVIEW instead of IDENTIFIED).
    for unit in plan.units:
        refresh_identity_doubts(unit)
        resync_state(unit)
        if unit.id in matched_ids:
            plan.existing_books += 1
            plan.fields_filled += len(before_empty_by_id.get(unit.id, set()) - _empty_fields(unit))
        else:
            plan.new_books += 1
        plan.files_added += len(
            {sf.path for sf in unit.source_files} - prior_paths_by_id.get(unit.id, set()))
    plan.graph_nodes, plan.graph_edges = graph_records(graph, plan.units, root=root)
    _phase(f"graph_records ({len(plan.graph_nodes)} nodes, {len(plan.graph_edges)} edges)")
    return plan


def commit_scan(
    repo: BookUnitRepo, plan: ScanPlan, *, graph_store: GraphStore | None = None,
    reconcile: bool = False,
) -> int:
    """Persist a computed plan; returns the number of books written.

    With `reconcile`, for each folder the plan fully recomputed (`reconciled_folders`)
    every persisted book in that folder whose id is not in the plan's new unit set is
    deleted first — pruning a stale container that flipped to leaves, or a leaf the
    re-cluster no longer produces. A pruned id is never one we re-upsert."""
    if reconcile:
        keep_by_folder: dict[Path, set[str]] = {}
        for book in plan.units:
            keep_by_folder.setdefault(book.source_folder, set()).add(book.id)
        # Folders a fold absorbed. A file sitting BELOW its own book's source_folder only happens
        # when `collapse_child_folders` folded that subfolder in — before the fold every file sat
        # directly in its book's folder. Those subfolders produce no unit of their own now, so the
        # normal reconcile never visits them, and a library scanned before the fold keeps one stale
        # book per disc: the right book plus a ghost per disc, every file counted twice, invisible
        # to cleanup because the files exist and are inside a scan path. Derived from the plan, so
        # nothing has to be threaded through the walk.
        absorbed = {
            sf.path.parent
            for book in plan.units
            for sf in book.source_files
            if sf.path.parent != book.source_folder
        }
        for folder in plan.reconciled_folders | absorbed:
            keep = keep_by_folder.get(folder, set())
            for stale_id in repo.ids_in_folder(folder) - keep:
                repo.delete(stale_id)
    for book in plan.units:
        repo.upsert(book)
    if graph_store is not None and plan.graph_nodes:
        roots = {n.root for n in plan.graph_nodes}
        for root in roots:
            nodes = [n for n in plan.graph_nodes if n.root == root]
            edges = [e for e in plan.graph_edges if e.root == root]
            graph_store.replace_subgraph(Path(root), nodes, edges)
    return len(plan.units)


def scan_ingest(repo: BookUnitRepo, root: Path, *, template: str, directory_scheme: str = "") -> list[BookUnit]:
    """Plan and commit a scan of `root` in one call; returns the persisted units.
    Routes through the entity graph: multi-book folders persist as leaves, the stale
    container is pruned, existing leaf state is preserved."""
    plan = plan_scan_graph(repo, root, template=template, directory_scheme=directory_scheme)
    commit_scan(repo, plan, reconcile=True)
    return plan.units


def sweep_missing(repo: BookUnitRepo, roots: list[Path]) -> int:
    """Mark/unmark each persisted book's ``missing`` flag.

    A not-yet-organized book whose source folder has vanished while its scan root is
    still reachable is marked missing. A book whose folder is back (or that is already
    organized, or whose root is not reachable) is cleared. Returns the count of books
    currently flagged missing. Self-heals — a returned folder clears the flag here (or
    on the next scan).
    """
    access: dict[Path, bool] = {}
    marked = 0
    for book in repo.list_all():
        root = next(
            (r for r in roots if r == book.source_folder or r in book.source_folder.parents),
            None,
        )
        if root is None:
            continue  # not under a swept root
        root_ok = access.setdefault(root, root.exists())
        want = is_missing(book, root_accessible=root_ok)
        if book.missing != want:
            book.missing = want
            book.touch()
            repo.upsert(book)
        if want:
            marked += 1
    return marked
