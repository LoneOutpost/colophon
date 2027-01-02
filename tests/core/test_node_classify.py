from pathlib import Path

from colophon.core.graph import DirectoryNode, Graph
from colophon.core.node_classify import Evidence, resolve


def test_hard_evidence_settles_manual_over_matched():
    ev = [
        Evidence("author", 5.0, "matched book author 'Y'", hard=True, value="Y"),
        Evidence("series", 1.0, "one series", hard=False),
        Evidence("author", 9.0, "you classified this", hard=True, value="X"),
    ]
    got = resolve(ev, fallback_value="Folder", manual_kinds={"author"}, matched_kinds={"author"})
    assert got.kind == "author"
    assert got.confidence == 1.0
    assert got.source == "manual"
    assert got.settled is True


def test_soft_argmax_with_margin_confidence():
    ev = [
        Evidence("container", 8.0, "many child folders"),
        Evidence("author", 2.0, "a tag author matches the name"),
    ]
    got = resolve(ev, fallback_value="Folder")
    assert got.kind == "container"
    assert got.source == ""
    assert got.settled is False
    assert 0.7 < got.confidence < 0.85          # 8 / 10
    assert got.value is None                    # container carries no name


def test_soft_author_takes_value_from_evidence_else_folder():
    got = resolve([Evidence("author", 3.0, "artist consensus", value="Isaac Asimov")],
                  fallback_value="Misc SF")
    assert got.kind == "author" and got.value == "Isaac Asimov"
    got2 = resolve([Evidence("author", 3.0, "spans 4 series")], fallback_value="Sarah Graves")
    assert got2.kind == "author" and got2.value == "Sarah Graves"  # no value in evidence -> folder


def test_no_evidence_is_container():
    got = resolve([], fallback_value="X")
    assert got.kind == "container" and got.confidence == 0.0 and got.settled is False


def _dir(graph, path, **kw):
    d = DirectoryNode(path=Path(path), **kw)
    graph.directories[d.id] = d
    return d


def test_container_axioms():
    from colophon.core.node_classify import _Ctx, ax_bucket_word, ax_container_shape

    g = Graph()
    root = Path("/lib")
    bucket = _dir(g, "/lib", child_dirs=["a", "b", "c"])
    ctx = _Ctx(graph=g, root=root, books_by_folder={}, modal_author_depth=None,
               book_like_children={bucket.id: 3})
    kinds = {e.kind for e in ax_container_shape(bucket, ctx)}
    assert kinds == {"container"}

    small = _dir(g, "/lib/x", child_dirs=["a"])
    ctx2 = _Ctx(graph=g, root=root, books_by_folder={}, modal_author_depth=None,
                book_like_children={small.id: 2, bucket.id: 40})
    w_small = sum(e.weight for e in ax_container_shape(small, ctx2))
    w_big = sum(e.weight for e in ax_container_shape(bucket, ctx2))
    assert w_big > w_small

    assert any(e.kind == "container" for e in ax_bucket_word(_dir(g, "/lib/downloads"), ctx))
    assert any(e.kind == "container" for e in ax_bucket_word(_dir(g, "/lib/01"), ctx))
    assert ax_bucket_word(_dir(g, "/lib/Sidney Sheldon"), ctx) == []


def _book(folder, *, authors=(), prov=None, series=None, seq=None, series_prov=None):
    from colophon.core.models import BookUnit, SeriesRef
    b = BookUnit.new(source_folder=Path(folder))
    if authors:
        b.authors = list(authors)
        if prov:
            b.provenance["authors"] = prov
    if series:
        b.series = [SeriesRef(name=series, sequence=seq)]
        if series_prov:
            b.provenance["series"] = series_prov
    return b


def test_author_structural_axioms():
    from colophon.core.node_classify import _Ctx, ax_author_structure

    g = Graph()
    root = Path("/lib")
    node = _dir(g, "/lib/star trek")
    books = [_book("/lib/star trek", series=s) for s in ("TOS", "TNG", "DS9")] + [_book("/lib/star trek")]
    ctx = _Ctx(graph=g, root=root, books_by_folder={}, modal_author_depth=2,
               book_like_children={}, direct_books={node.path: books})
    assert any(e.kind == "author" for e in ax_author_structure(node, ctx))   # spans series -> author
    node2 = _dir(g, "/lib/Sidney Sheldon")
    ctx.direct_books[node2.path] = [_book("/lib/Sidney Sheldon") for _ in range(4)]
    assert any(e.kind == "author" for e in ax_author_structure(node2, ctx))  # loose, no series -> author


def test_author_name_and_consensus_axioms():
    from colophon.core.node_classify import _Ctx, ax_artist_consensus, ax_tag_author_match

    g = Graph()
    root = Path("/lib")
    node = _dir(g, "/lib/Brandon Sanderson")
    books = [_book("/lib/Brandon Sanderson", authors=["Brandon Sanderson"], prov="tag") for _ in range(3)]
    ctx = _Ctx(graph=g, root=root, books_by_folder={node.path: books},
               modal_author_depth=None, book_like_children={})
    assert any(e.kind == "author" for e in ax_tag_author_match(node, ctx))
    misc = _dir(g, "/lib/Misc SF")
    ctx.books_by_folder[misc.path] = [_book("/lib/Misc SF", authors=["Isaac Asimov"], prov="tag") for _ in range(3)]
    cons = ax_artist_consensus(misc, ctx)
    assert cons and cons[0].kind == "author" and cons[0].value == "Isaac Asimov"
    mixed = _dir(g, "/lib/Mixed")
    ctx.books_by_folder[mixed.path] = [_book("/lib/Mixed", authors=["A"], prov="tag"),
                                       _book("/lib/Mixed", authors=["B"], prov="tag")]
    assert ax_artist_consensus(mixed, ctx) == []
    # a lone tagged book still names its author (weakly); disagreeing tags produce no consensus
    lone = _dir(g, "/lib/Lone")
    ctx.books_by_folder[lone.path] = [_book("/lib/Lone", authors=["Solo"], prov="tag")]
    lc = ax_artist_consensus(lone, ctx)
    assert lc and lc[0].value == "Solo"


def test_series_and_hard_axioms():
    from colophon.core.models import NodeOverride
    from colophon.core.node_classify import (
        _Ctx,
        ax_manual_override,
        ax_matched_identity,
        ax_series_ramp,
    )

    g = Graph()
    root = Path("/lib")
    mist = _dir(g, "/lib/Mistborn")
    books = [_book("/lib/Mistborn", series="Mistborn", seq=float(i), series_prov="tag") for i in (1, 2, 3)]
    ctx = _Ctx(graph=g, root=root, books_by_folder={mist.path: books},
               modal_author_depth=None, book_like_children={})
    sev = ax_series_ramp(mist, ctx)
    assert sev and sev[0].kind == "series"

    hb = _dir(g, "/lib/Robert Jordan")
    ctx.books_by_folder[hb.path] = [_book("/lib/Robert Jordan", authors=["Robert Jordan"], prov="audnexus")]
    mev = ax_matched_identity(hb, ctx)
    assert mev and mev[0].hard is True and mev[0].kind == "author" and mev[0].value == "Robert Jordan"

    node = _dir(g, "/lib/Anything")
    ctx_ov = _Ctx(graph=g, root=root, books_by_folder={}, modal_author_depth=None,
                  book_like_children={}, overrides={"/lib/Anything": NodeOverride(kind="series", value="The Expanse")})
    oev = ax_manual_override(node, ctx_ov)
    assert oev and oev[0].hard is True and oev[0].kind == "series" and oev[0].value == "The Expanse"


def test_filename_provenance_series_does_not_vote_series(tmp_path):
    """A folder whose books carry only a FILENAME-provenance series (e.g. a 'Chapter' part-label)
    must not be classified as a series folder — filename series are internal structure, not real
    series, and ax_series_ramp must ignore them."""
    from colophon.core.graph_classify import classify_graph
    from colophon.core.node_classify import classify_nodes

    root = tmp_path
    folder = str(root / "Chapter")
    books = [
        _book(folder, series="Chapter", seq=1.0, series_prov="filename"),
        _book(folder, series="Chapter", seq=2.0, series_prov="filename"),
    ]
    g = _graph_with({folder: books}, root)
    allbooks = [bn.book for bn in g.books.values()]

    classify_graph(g, root=root)
    classify_nodes(g, allbooks, root=root, overrides={})

    node_kind = g.directories[DirectoryNode.id_for(root / "Chapter")].kind
    assert node_kind != "series", (
        f"Expected a FILENAME-provenance 'Chapter' series not to classify the folder as 'series', "
        f"got '{node_kind}'"
    )


def _graph_with(paths_books, root):
    from colophon.core.graph import BookNode
    g = Graph()
    rootnode = DirectoryNode(path=root)
    g.directories[rootnode.id] = rootnode
    for folder, books in paths_books.items():
        d = DirectoryNode(path=Path(folder))
        g.directories[d.id] = d
        rootnode.child_dirs.append(d.id)
        for i, b in enumerate(books):
            bid = f"{d.id}:{i}"
            g.books[bid] = BookNode(id=bid, book=b, owns=[], dir_id=d.id)
            d.books.append(bid)
    return g


def test_classify_nodes_worked_cases(tmp_path):
    from colophon.core.graph_classify import classify_graph
    from colophon.core.node_classify import classify_nodes

    root = tmp_path
    st = [_book(str(root / "star trek"), series=s) for s in ("TOS", "TNG", "DS9", "VOY")]
    mist = [_book(str(root / "Mistborn"), series="Mistborn", seq=float(i), series_prov="tag") for i in (1, 2, 3)]
    ss = [_book(str(root / "Sidney Sheldon")) for _ in range(4)]
    poison = [_book(str(root / "Sylvia Plath"), authors=[root.name], prov="datafile")]
    g = _graph_with({
        str(root / "star trek"): st, str(root / "Mistborn"): mist,
        str(root / "Sidney Sheldon"): ss, str(root / "Sylvia Plath"): poison,
    }, root)
    books = [bn.book for bn in g.books.values()]

    classify_graph(g, root=root)
    classify_nodes(g, books, root=root, overrides={})

    def kind(name):
        return g.directories[DirectoryNode.id_for(root / name)].kind

    assert kind("star trek") == "author"
    assert kind("Mistborn") == "series"
    assert kind("Sidney Sheldon") == "author"
    assert g.directories[DirectoryNode.id_for(root)].kind == "container"   # no cascade
    assert all(b.authors == ["star trek"] for b in st)                     # Down-fill
    # own author kept (not down-filled from the poison); the folder name is canonicalized on the way in.
    from colophon.core.normalize import normalize_author
    assert poison[0].authors == [normalize_author(root.name)]


def test_known_franchise_axiom_and_resolution():
    from colophon.core.node_classify import Evidence, _Ctx, ax_known_franchise, resolve

    g = Graph()
    root = Path("/lib")
    st = _dir(g, "/lib/Star Trek")
    ctx = _Ctx(graph=g, root=root, books_by_folder={}, modal_author_depth=None,
               book_like_children={}, known_franchises={"star trek": "Star Trek"})
    ev = ax_known_franchise(st, ctx)
    assert ev and ev[0].kind == "franchise" and ev[0].value == "Star Trek"

    other = _dir(g, "/lib/Isaac Asimov")
    assert ax_known_franchise(other, ctx) == []

    # franchise (4.0) beats a lone grouping-author vote (2.0)
    got = resolve([Evidence("author", 2.0, "grouping"), *ev], fallback_value="Star Trek")
    assert got.kind == "franchise" and got.value == "Star Trek"


def test_declared_franchise_classifies_folder_franchise(tmp_path):
    from colophon.core.graph import DirectoryNode
    from colophon.core.graph_classify import classify_graph
    from colophon.core.node_classify import classify_nodes

    root = tmp_path
    folder = str(root / "Star Trek")

    def run(declared):
        # fresh graph + books per scenario so the structural-guess run's author fill-down does not
        # leak into the declared-franchise run.
        books = [_book(folder, authors=["Judith Reeves-Stevens"], prov="tag"),
                 _book(folder, authors=["Diane Duane"], prov="tag")]
        g = _graph_with({folder: books}, root)
        classify_graph(g, root=root)
        classify_nodes(g, [bn.book for bn in g.books.values()], root=root, overrides={},
                       known_franchises=declared)
        return g.directories[DirectoryNode.id_for(root / "Star Trek")].kind, books

    assert run({})[0] == "author"                                        # structural author guess
    # A DECLARED franchise is a non-author tier: it classifies franchise (declaration 4.0 > 2.0) and
    # never authors its books — each keeps its own tag author. (An *undeclared* structural author guess
    # standing in as the author is an accepted substitution for vast mixed-media franchises, so that
    # case is not constrained here.)
    kind, books = run({"star trek": "Star Trek"})
    assert kind == "franchise"
    assert books[0].authors == ["Judith Reeves-Stevens"]
    assert books[1].authors == ["Diane Duane"]


def test_author_depth_from_scheme():
    from colophon.core.node_classify import _author_depth
    assert _author_depth("") == 1                       # blank -> Root/Author convention
    assert _author_depth("$Author/$Title") == 1
    assert _author_depth("$Author/$Series/$Title") == 1
    assert _author_depth("$Series/$Author") == 2
    assert _author_depth("$Title") is None              # scheme with no author level


def _titled_book(folder, title):
    b = _book(folder)
    b.title = title
    return b


def test_numbered_siblings_ramp_votes_series():
    from colophon.core.node_classify import _Ctx, ax_numbered_siblings
    g = Graph()
    root = Path("/lib")
    vlad = _dir(g, "/lib/Steven Brust/Vlad Taltos")
    kids = [_titled_book(f"/lib/Steven Brust/Vlad Taltos/{n}", n) for n in
            ("01 - Jereg", "02 - Yendi", "03 - Teckla", "05 - Phoenix")]
    ctx = _Ctx(graph=g, root=root, books_by_folder={vlad.path: kids}, modal_author_depth=None,
               book_like_children={})
    ev = ax_numbered_siblings(vlad, ctx)
    assert {e.kind for e in ev} == {"series"}
    assert sum(e.weight for e in ev) >= 3.0            # trigger 1 + ramp 2, beats author-grouping 2.0
    assert all(e.value == "Vlad Taltos" for e in ev)


def test_single_numbered_book_is_trigger_only():
    from colophon.core.node_classify import _Ctx, ax_numbered_siblings
    g = Graph()
    root = Path("/lib")
    d = _dir(g, "/lib/Some Author/05 - Phoenix")
    ctx = _Ctx(graph=g, root=root,
               books_by_folder={d.path: [_titled_book("/lib/Some Author/05 - Phoenix", "05 - Phoenix")]},
               modal_author_depth=None, book_like_children={})
    ev = ax_numbered_siblings(d, ctx)
    assert sum(e.weight for e in ev) == 1.0            # trigger only, no ramp -> author 2.0 still wins


def test_same_title_parts_are_not_a_ramp():
    from colophon.core.node_classify import _Ctx, ax_numbered_siblings
    g = Graph()
    root = Path("/lib")
    d = _dir(g, "/lib/A/Tiassa")
    kids = [_titled_book(f"/lib/A/Tiassa/{n} - Tiassa", f"{n} - Tiassa") for n in ("01", "02", "03")]
    ctx = _Ctx(graph=g, root=root, books_by_folder={d.path: kids},
               modal_author_depth=None, book_like_children={})
    ev = ax_numbered_siblings(d, ctx)
    # distinct numbers but SAME cleaned title -> no ramp weight, trigger only
    assert sum(e.weight for e in ev) == 1.0


def test_depth_flexible_author_fallback(tmp_path):
    from colophon.core.graph_classify import classify_graph
    from colophon.core.node_classify import classify_nodes

    root = tmp_path
    # Sean Flynn: one untagged book directly in the author folder (a title leaf, not a franchise)
    sean = _book(str(root / "Sean Flynn"))
    # a declared-franchise folder of untagged books -> must NOT bind the franchise name as author
    trek = [_book(str(root / "Star Trek")) for _ in range(2)]
    # tagged books -> their own author is authoritative, never overwritten (multi-book so the root
    # reads as a container, as a real many-folder library would, not a lone-consensus author)
    tagged = [_book(str(root / "Diane Duane"), authors=["Diane Duane"], prov="tag") for _ in range(2)]
    g = _graph_with({str(root / "Sean Flynn"): [sean],
                     str(root / "Star Trek"): trek,
                     str(root / "Diane Duane"): tagged}, root)
    books = [bn.book for bn in g.books.values()]

    classify_graph(g, root=root)
    classify_nodes(g, books, root=root, overrides={},
                   known_franchises={"star trek": "Star Trek"}, directory_scheme="")

    assert sean.authors == ["Sean Flynn"]                          # bound from the depth-1 folder
    assert sean.provenance["authors"] == "directory"
    assert all(b.authors == [] for b in trek)                      # franchise folder never authors its books
    assert all(b.authors == ["Diane Duane"] for b in tagged)       # tag author untouched
    assert all(b.provenance["authors"] == "tag" for b in tagged)


def test_fill_series_ramp_stamps_sequence_from_folder_name():
    # `_fill_series_ramp` stamps series name + sequence from the child-name affix; it no longer touches
    # the book's title. Title affix-cleaning moved to the role-driven weak stage (identify_weak), which
    # runs after classification and owns the book's title.
    from colophon.core.graph import BookNode
    from colophon.core.models import Provenance
    from colophon.core.node_classify import _fill_series_ramp

    g = Graph()
    root = Path("/lib")
    _dir(g, "/lib")
    _dir(g, "/lib/Steven Brust")
    _dir(g, "/lib/Steven Brust/Vlad Taltos", kind="series", kind_value="Vlad Taltos")
    yendi = _titled_book("/lib/Steven Brust/Vlad Taltos/02 - Yendi", "02 - Yendi")
    jereg = _titled_book("/lib/Steven Brust/Vlad Taltos/01 - Jereg", "Jhereg")  # already clean from file
    for b in (yendi, jereg):
        b.provenance["title"] = Provenance.DIRECTORY.value
    for i, b in enumerate((yendi, jereg)):
        bd = _dir(g, str(b.source_folder))
        bid = f"{bd.id}:{i}"
        g.books[bid] = BookNode(id=bid, book=b, owns=[], dir_id=bd.id)

    _fill_series_ramp(g, [yendi, jereg], root=root)

    assert yendi.series and yendi.series[0].name == "Vlad Taltos" and yendi.series[0].sequence == 2.0
    assert jereg.series and jereg.series[0].sequence == 1.0        # sequence still from folder name
    assert yendi.provenance["series"] == Provenance.GRAPHING.value
    assert jereg.title == "Jhereg"                                 # a good file title is untouched
    assert yendi.provenance["title"] == Provenance.DIRECTORY.value  # title left untouched by the ramp fill


def test_fill_series_ramp_skips_structural_series_node_name():
    # A series node whose name is a structural marker ("Chapter") must never become a book's series.
    from colophon.core.graph import BookNode
    from colophon.core.models import Provenance
    from colophon.core.node_classify import _fill_series_ramp

    g = Graph()
    root = Path("/lib")
    _dir(g, "/lib")
    _dir(g, "/lib/Some Author")
    _dir(g, "/lib/Some Author/Chapter", kind="series", kind_value="Chapter")
    bk = _titled_book("/lib/Some Author/Chapter/02 - Yendi", "02 - Yendi")
    bk.provenance["title"] = Provenance.DIRECTORY.value
    bd = _dir(g, str(bk.source_folder))
    bid = f"{bd.id}:0"
    g.books[bid] = BookNode(id=bid, book=bk, owns=[], dir_id=bd.id)

    _fill_series_ramp(g, [bk], root=root)

    assert bk.series == []          # the structural "Chapter" node name is never stamped as series


def test_fill_series_ramp_leaves_weak_compound_title_when_position_is_weak():
    # a series node whose child position is itself a weak (unspaced) compound — e.g. a manual/match
    # series with no strong ramp — must NOT mangle a weak compound title like "30-Day Heart Tune-Up"
    from colophon.core.graph import BookNode
    from colophon.core.models import Provenance
    from colophon.core.node_classify import _fill_series_ramp

    g = Graph()
    root = Path("/lib")
    _dir(g, "/lib")
    _dir(g, "/lib/Health", kind="series", kind_value="Health")
    b = _titled_book("/lib/Health/30-Day Heart Tune-Up", "30-Day Heart Tune-Up")
    b.provenance["title"] = Provenance.DIRECTORY.value
    bd = _dir(g, str(b.source_folder))
    g.books["x:0"] = BookNode(id="x:0", book=b, owns=[], dir_id=bd.id)

    _fill_series_ramp(g, [b], root=root)

    assert b.title == "30-Day Heart Tune-Up"     # weak title + weak position -> not cleaned

def test_fill_down_proper_cases_shouting_inherited_author():
    # a book inheriting its author from an ALL-CAPS author node gets a proper-cased name (GRAPHING)
    from colophon.core.graph import BookNode
    from colophon.core.node_classify import _fill_down
    g = Graph()
    root = Path("/lib")
    _dir(g, "/lib")
    author_node = _dir(g, "/lib/STEPHEN COONTS", kind="author", author="STEPHEN COONTS")
    b = _book("/lib/STEPHEN COONTS/Flight of the Intruder")
    bd = _dir(g, str(b.source_folder))
    g.books["x:0"] = BookNode(id="x:0", book=b, owns=[], dir_id=bd.id)
    _fill_down(g, [b], {author_node.id: False}, root=root, author_depth=None)
    assert b.authors == ["Stephen Coonts"]



def test_known_franchise_suppresses_structural_author_vote():
    # a declared-franchise folder that spans many series must NOT be read as an author
    from colophon.core.graph_classify import GROUPING
    from colophon.core.node_classify import (
        _Ctx,
        ax_author_from_grouping,
        ax_author_structure,
        ax_known_franchise,
        resolve,
    )
    g = Graph()
    root = Path("/lib")
    sw = _dir(g, "/lib/Star Wars")
    books = [_book("/lib/Star Wars", series=s) for s in ("Thrawn", "Aftermath", "Old Republic")]
    ctx = _Ctx(graph=g, root=root, books_by_folder={}, modal_author_depth=None,
               book_like_children={}, direct_books={sw.path: books},
               known_franchises={"star wars": "Star Wars"})

    assert ax_author_structure(sw, ctx) == []          # the "spans N series" author vote is gated
    sw.kind = GROUPING
    assert ax_author_from_grouping(sw, ctx) == []       # the grouping-author vote is gated too

    # with the structural author votes gone, the franchise match wins
    ev = ax_author_structure(sw, ctx) + ax_author_from_grouping(sw, ctx) + ax_known_franchise(sw, ctx)
    assert resolve(ev, fallback_value="Star Wars").kind == "franchise"


def test_non_franchise_folder_still_votes_author():
    # a real author folder (not a declared franchise) keeps its structural author vote
    from colophon.core.node_classify import _Ctx, ax_author_structure
    g = Graph()
    root = Path("/lib")
    d = _dir(g, "/lib/Stephen King")
    books = [_book("/lib/Stephen King", series=s) for s in ("The Dark Tower", "Bill Hodges")]
    ctx = _Ctx(graph=g, root=root, books_by_folder={}, modal_author_depth=None,
               book_like_children={}, direct_books={d.path: books}, known_franchises={"star wars": "Star Wars"})
    assert any(e.kind == "author" for e in ax_author_structure(d, ctx))


def test_author_structure_vote_is_capped():
    # A loose-books-span-series author vote grows 1.0 + 0.5*n; uncapped, many series would push it
    # past the franchise tier. It must cap at W_AUTHOR_STRUCTURE_MAX and stay below a declared
    # franchise, so a franchise folder is never mistaken for one prolific author.
    from colophon.core.node_classify import (
        W_AUTHOR_STRUCTURE_MAX,
        W_FRANCHISE,
        _Ctx,
        ax_author_structure,
    )

    g = Graph()
    root = Path("/lib")
    node = _dir(g, "/lib/Prolific")
    books = [_book("/lib/Prolific", series=f"Series {i}") for i in range(8)]
    ctx = _Ctx(graph=g, root=root, books_by_folder={}, modal_author_depth=None,
               book_like_children={}, direct_books={node.path: books})
    votes = [e for e in ax_author_structure(node, ctx) if "spans" in e.reason]
    assert votes and votes[0].weight == W_AUTHOR_STRUCTURE_MAX
    assert W_AUTHOR_STRUCTURE_MAX < W_FRANCHISE


def test_resolve_neutral_hard_source_is_blank():
    # A hard vote that is neither a registered manual nor a matched kind settles the node but stamps
    # no forged source — guards the anti-provenance-laundering branch in resolve().
    got = resolve([Evidence("author", 10.0, "a future hard axiom", hard=True, value="X")],
                  manual_kinds=set(), matched_kinds=set())
    assert got.settled is True and got.kind == "author" and got.source == ""


def test_tag_author_axioms_stack_but_stay_below_a_title_leaf():
    # ax_artist_consensus and ax_tag_author_match deliberately stack on the same signal; even summed
    # they must not outvote a single-book title-leaf, so a lone book in an author-named folder still
    # resolves to its title rather than flipping the folder to an author.
    from colophon.core.node_classify import W_CONSENSUS_MAX, W_TAG_AUTHOR_MATCH, W_TITLE_LEAF

    stacked = W_CONSENSUS_MAX + W_TAG_AUTHOR_MATCH
    assert stacked < W_TITLE_LEAF
    ev = [Evidence("author", stacked, "consensus + folder-name match"),
          Evidence("title", W_TITLE_LEAF, "single-book leaf")]
    assert resolve(ev, fallback_value="Folder").kind == "title"


def _titled_book_with_prov(folder, title, title_prov="filename"):
    """A book whose title comes from its filename (not a tag/datafile), as happens when internal
    part/section filenames disagree with the enclosing year-stamped folder name."""
    b = _book(folder)
    b.title = title
    b.provenance["title"] = title_prov
    return b


def test_year_prefix_folder_classifies_title(tmp_path):
    """A single-book leaf whose folder is `1979 - The Dead Zone` (year prefix) must classify
    as `title`, not author — even when the filename-derived title (`Stephen King`) does not
    resemble the folder, which would otherwise trigger the lone-book->author fallback in
    ax_leaf_title (author depth 1, no real author tag, file supplies a distinct title)."""
    from colophon.core.graph_classify import classify_graph
    from colophon.core.node_classify import classify_nodes

    root = tmp_path
    folder = str(root / "1979 - The Dead Zone")
    # filename-derived title that disagrees with the folder -> ax_leaf_title's author fallback fires
    # without ax_folder_title_shape to override it
    books = [_titled_book_with_prov(folder, "Stephen King")]
    g = _graph_with({folder: books}, root)
    allbooks = [bn.book for bn in g.books.values()]

    classify_graph(g, root=root)
    classify_nodes(g, allbooks, root=root, overrides={})

    node_kind = g.directories[DirectoryNode.id_for(root / "1979 - The Dead Zone")].kind
    assert node_kind == "title", (
        f"Expected year-prefix folder '1979 - The Dead Zone' to classify as 'title', got '{node_kind}'"
    )


def _book_with_files_and_works(folder, *, n_files, work_label):
    """A book with n_files SourceFile entries and one DetectedWork whose label is work_label.
    No title, author, or series — only the cluster label supplied by the file scanner."""
    from colophon.core.models import DetectedWork, SourceFile
    b = _book(folder)
    b.source_files = [
        SourceFile(path=Path(folder) / f"{i}.mp3", size=1, duration_seconds=60.0, ext=".mp3")
        for i in range(n_files)
    ]
    b.detected_works = [DetectedWork(label=work_label)]
    return b


def test_leaf_title_multifile_part_label_does_not_flip_to_author(tmp_path):
    """A multi-file single book whose files are titled by section/part ("The Wheel of Fortune")
    carries that section name as its cluster label. That label is an INTERNAL PART, not the book's
    real title, so it must not make a genuine title folder ("The Dead Zone") look like an author.
    Without a hard title and without a real-word label that counts as file_title, the folder must
    fall through to the title vote (not the author fallback).
    """
    from colophon.core.graph_classify import classify_graph
    from colophon.core.node_classify import classify_nodes

    root = tmp_path
    folder = str(root / "The Dead Zone")
    # 3-file book: the cluster label is a section name that differs from the folder
    books = [_book_with_files_and_works(folder, n_files=3, work_label="The Wheel of Fortune")]
    g = _graph_with({folder: books}, root)
    allbooks = [bn.book for bn in g.books.values()]

    classify_graph(g, root=root)
    classify_nodes(g, allbooks, root=root, overrides={})

    node = g.directories[DirectoryNode.id_for(root / "The Dead Zone")]
    assert node.kind == "title", (
        f"Expected multi-file book's part-label NOT to flip 'The Dead Zone' to author, got '{node.kind}'"
    )


def test_leaf_title_singlefile_author_folder_preserved(tmp_path):
    """A lone single-file book named by its filename (e.g. Cujo.mp3) in an author-named folder
    at the author depth must still classify the folder as author. This is the guard that must NOT
    regress: on a single-file book the cluster label IS the real title (Author/OneBook.mp3 layout),
    so the author fallback in ax_leaf_title still fires."""
    from colophon.core.graph_classify import classify_graph
    from colophon.core.node_classify import classify_nodes

    # depth-1 below the root so the folder sits at the author depth (scheme "")
    root = tmp_path / "lib"
    root.mkdir()
    folder = str(root / "Stephen King")
    # 1-file book: label is the actual title, distinct from the folder name
    books = [_book_with_files_and_works(folder, n_files=1, work_label="Cujo")]
    g = _graph_with({folder: books}, root)
    allbooks = [bn.book for bn in g.books.values()]

    classify_graph(g, root=root)
    classify_nodes(g, allbooks, root=root, overrides={}, directory_scheme="")

    node = g.directories[DirectoryNode.id_for(root / "Stephen King")]
    assert node.kind == "author", (
        f"Expected single-file book with title label to keep 'Stephen King' as author, got '{node.kind}'"
    )


def _frozen_dir(g, path, *, kind, conf=1.0):
    d = DirectoryNode(path=path, kind=kind, kind_confidence=conf, kind_value=path.name,
                      author=path.name if kind == "author" else None)
    g.directories[d.id] = d
    return d


def test_classify_only_leaves_unlisted_nodes_frozen(tmp_path):
    from colophon.core.node_classify import classify_nodes

    g = Graph()
    keep = _frozen_dir(g, tmp_path / "Frozen", kind="author")     # must NOT be reclassified
    target = _frozen_dir(g, tmp_path / "Reclass", kind="author")  # reclassified: no evidence -> not a conf-1.0 author
    classify_nodes(g, [], root=tmp_path, overrides={}, classify_only={target.id})
    assert g.directories[keep.id].kind == "author"         # frozen: unchanged
    assert not (g.directories[target.id].kind == "author" and g.directories[target.id].kind_confidence == 1.0)


def test_numbered_siblings_reads_series_book_prefix_shelf():
    from colophon.core.node_classify import _Ctx, ax_numbered_siblings
    g = Graph()
    root = Path("/lib")
    carrier = _dir(g, "/lib/Keith Douglass/Carrier")
    kids = [_titled_book(f"/lib/Keith Douglass/Carrier/{sub}", title) for sub, title in [
        ("(Carrier Book #1) Carrier", "Carrier"),
        ("(Carrier Book #2) Viper Strike", "Viper Strike"),
        ("(Carrier Book #3) Armageddon Mode", "Armageddon Mode"),
    ]]
    ctx = _Ctx(graph=g, root=root, books_by_folder={carrier.path: kids},
               modal_author_depth=None, book_like_children={})
    ev = ax_numbered_siblings(carrier, ctx)
    assert {e.kind for e in ev} == {"series"}
    assert sum(e.weight for e in ev) >= 3.0            # base 1 + ramp 2, beats author-grouping 2.5
    assert all(e.value == "Carrier" for e in ev)       # value is the shelf folder name


def test_numbered_siblings_reads_bare_book_number_shelf():
    from colophon.core.node_classify import _Ctx, ax_numbered_siblings
    g = Graph()
    root = Path("/lib")
    shelf = _dir(g, "/lib/David Wong/JDATE")
    kids = [_titled_book(f"/lib/David Wong/JDATE/{sub}", title) for sub, title in [
        ("#1 - John Dies at the End", "John Dies at the End"),
        ("#2 - This Book Is Full of Spiders", "This Book Is Full of Spiders"),
    ]]
    ctx = _Ctx(graph=g, root=root, books_by_folder={shelf.path: kids},
               modal_author_depth=None, book_like_children={})
    ev = ax_numbered_siblings(shelf, ctx)
    assert {e.kind for e in ev} == {"series"}
    assert sum(e.weight for e in ev) >= 3.0


def test_collection_bucket_casts_no_author_vote():
    from colophon.core.graph_classify import GROUPING
    from colophon.core.node_classify import (
        _Ctx,
        ax_author_from_grouping,
        ax_author_structure,
    )
    g = Graph()
    root = Path("/lib")
    bucket = _dir(g, "/lib/Anne McCaffrey/Non-Series", kind=GROUPING)
    books = [_book(f"/lib/Anne McCaffrey/Non-Series/{t}") for t in ("Dragondrums", "Restoree", "Decision")]
    ctx = _Ctx(graph=g, root=root, books_by_folder={bucket.path: books},
               modal_author_depth=None, book_like_children={}, direct_books={bucket.path: books})
    assert ax_author_from_grouping(bucket, ctx) == []
    assert ax_author_structure(bucket, ctx) == []


def test_person_named_grouping_still_votes_author():
    from colophon.core.graph_classify import GROUPING
    from colophon.core.node_classify import _Ctx, ax_author_from_grouping
    g = Graph()
    root = Path("/lib")
    author = _dir(g, "/lib/Anne McCaffrey", kind=GROUPING)
    ctx = _Ctx(graph=g, root=root, books_by_folder={}, modal_author_depth=None,
               book_like_children={})
    assert any(e.kind == "author" for e in ax_author_from_grouping(author, ctx))


def _carrier_book(folder: str, title: str):
    # A (Series Book #N) leaf book with a track-numbered filename, as clustered on disk.
    from colophon.core.models import SourceFile
    b = _titled_book(folder, title)
    b.source_files = [SourceFile(
        path=Path(folder) / f"01-04-Keith Douglass - [Carrier] - {title}.opus",
        size=1, mtime_ns=1, ext="opus", duration_seconds=1.0)]
    return b


def test_fill_series_ramp_takes_sequence_from_series_book_prefix_folder():
    # Each (Carrier Book #N) leaf folder is its own series node; the sequence must come from the
    # folder's book number, not the filename's leading track number (which is 01 for every book).
    from colophon.core.graph import BookNode
    from colophon.core.node_classify import _fill_series_ramp

    g = Graph()
    root = Path("/lib")
    _dir(g, "/lib")
    _dir(g, "/lib/Keith Douglass")
    _dir(g, "/lib/Keith Douglass/Carrier")
    books = []
    for n, title in [(2, "Viper Strike"), (3, "Armageddon Mode")]:
        folder = f"/lib/Keith Douglass/Carrier/(Carrier Book #{n}) {title}"
        _dir(g, folder, kind="series", kind_value="Carrier")
        b = _carrier_book(folder, title)
        g.books[f"{folder}:0"] = BookNode(id=f"{folder}:0", book=b, owns=[], dir_id=folder)
        books.append((n, b))

    _fill_series_ramp(g, [b for _, b in books], root=root)

    seqs = {b.title: b.series[0].sequence for _, b in books}
    assert seqs == {"Viper Strike": 2.0, "Armageddon Mode": 3.0}, seqs


def test_fill_series_ramp_does_not_overwrite_a_hard_series():
    from colophon.core.graph import BookNode
    from colophon.core.models import Provenance, SeriesRef
    from colophon.core.node_classify import _fill_series_ramp

    g = Graph()
    root = Path("/lib")
    folder = "/lib/Keith Douglass/Carrier/(Carrier Book #2) Viper Strike"
    _dir(g, folder, kind="series", kind_value="Carrier")
    b = _carrier_book(folder, "Viper Strike")
    b.series = [SeriesRef(name="Carrier", sequence=9.0)]
    b.provenance["series"] = Provenance.TAG.value          # hard: from the file's own tag
    g.books[f"{folder}:0"] = BookNode(id=f"{folder}:0", book=b, owns=[], dir_id=folder)

    _fill_series_ramp(g, [b], root=root)

    assert b.series[0].sequence == 9.0                     # untouched
    assert b.provenance["series"] == Provenance.TAG.value


def test_folder_title_shape_votes_title_for_series_book_prefix_leaf():
    from colophon.core.node_classify import _Ctx, ax_folder_title_shape
    g = Graph()
    root = Path("/lib")
    node = _dir(g, "/lib/Keith Douglass/Carrier/(Carrier Book #2) Viper Strike", kind="title")
    book = _book(node.path)
    ctx = _Ctx(graph=g, root=root, books_by_folder={}, modal_author_depth=None,
               book_like_children={}, direct_books={node.path: [book]})
    ev = ax_folder_title_shape(node, ctx)
    assert [e.kind for e in ev] == ["title"]


def test_folder_title_shape_votes_title_for_bare_book_number_leaf():
    from colophon.core.node_classify import _Ctx, ax_folder_title_shape
    g = Graph()
    root = Path("/lib")
    node = _dir(g, "/lib/David Wong/JDATE/#1 - John Dies at the End", kind="title")
    book = _book(node.path)
    ctx = _Ctx(graph=g, root=root, books_by_folder={}, modal_author_depth=None,
               book_like_children={}, direct_books={node.path: [book]})
    assert [e.kind for e in ax_folder_title_shape(node, ctx)] == ["title"]


def test_folder_title_shape_ignores_bare_number_and_plain_ramp_leaf():
    from colophon.core.node_classify import _Ctx, ax_folder_title_shape
    g = Graph()
    root = Path("/lib")
    # "#5" with no title remainder -> no vote; "02 - Yendi" (no '#'/parenthetical) -> no vote (unchanged).
    for name in ("/lib/A/S/#5", "/lib/Steven Brust/Vlad Taltos/02 - Yendi"):
        node = _dir(g, name, kind="title")
        ctx = _Ctx(graph=g, root=root, books_by_folder={}, modal_author_depth=None,
                   book_like_children={}, direct_books={node.path: [_book(node.path)]})
        assert ax_folder_title_shape(node, ctx) == [], name


def test_fill_title_corroboration_stamps_and_flags(tmp_path):
    from colophon.core.models import BookUnit, FindingCode, Provenance
    from colophon.core.node_classify import _fill_title_corroboration

    agree = BookUnit.new(source_folder=tmp_path / "At Risk")
    agree.title, agree.authors = "At Risk", ["Stella Rimington"]
    agree.provenance["authors"] = Provenance.TAG.value

    contra = BookUnit.new(source_folder=tmp_path / "At Risk")
    contra.title, contra.authors = "Some Other Book", ["Stella Rimington"]
    contra.provenance["authors"] = Provenance.TAG.value

    _fill_title_corroboration([agree, contra])

    assert agree.title_corroboration == "agree"
    assert not any(f.code == FindingCode.METADATA_CONFLICT for f in agree.findings)
    assert contra.title_corroboration == "contradict"
    assert any(f.code == FindingCode.METADATA_CONFLICT for f in contra.findings)


def test_fill_title_corroboration_retracts_a_finding_the_verdict_no_longer_supports(tmp_path):
    """A METADATA_CONFLICT raised by an earlier pass must go when the verdict stops saying
    contradict. The verdict is recomputed every derive, so a finding that outlives it accuses the
    book of a conflict its own stored verdict denies — which is what a user sees after they fix the
    title the finding complained about."""
    from colophon.core.models import BookUnit, Finding, FindingCode, FindingSeverity, Provenance
    from colophon.core.node_classify import _fill_title_corroboration

    b = BookUnit.new(source_folder=tmp_path / "At Risk")
    b.title, b.authors = "At Risk", ["Stella Rimington"]
    b.provenance["authors"] = Provenance.TAG.value
    # Left behind by a pass taken while the title was still wrong.
    stale = Finding(code=FindingCode.METADATA_CONFLICT, severity=FindingSeverity.WARN,
                    detail='metadata title "Some Other Book" vs folder "At Risk"')
    b.findings = [stale]
    b.acknowledged_findings = [stale.key]

    _fill_title_corroboration([b])

    assert b.title_corroboration == "agree"
    assert not any(f.code == FindingCode.METADATA_CONFLICT for f in b.findings)
    # The dismissal went with it: it settled a conflict that no longer exists, and leaving it would
    # silently pre-answer the NEXT, different contradiction on this book.
    assert stale.key not in b.acknowledged_findings


def test_fill_title_corroboration_keeps_a_legacy_bare_code_dismissal(tmp_path):
    """A bare-code entry predates per-finding keys and still covers the two other checks sharing
    METADATA_CONFLICT, so retracting our finding must not remove it and un-dismiss theirs."""
    from colophon.core.models import BookUnit, Finding, FindingCode, FindingSeverity, Provenance
    from colophon.core.node_classify import _fill_title_corroboration

    b = BookUnit.new(source_folder=tmp_path / "At Risk")
    b.title, b.authors = "At Risk", ["Stella Rimington"]
    b.provenance["authors"] = Provenance.TAG.value
    b.findings = [Finding(code=FindingCode.METADATA_CONFLICT, severity=FindingSeverity.WARN,
                          detail='metadata title "Some Other Book" vs folder "At Risk"')]
    b.acknowledged_findings = ["metadata_conflict"]

    _fill_title_corroboration([b])

    assert not any(f.code == FindingCode.METADATA_CONFLICT for f in b.findings)
    assert b.acknowledged_findings == ["metadata_conflict"]


def test_fill_title_corroboration_retracts_only_its_own_conflict(tmp_path):
    """Three independent checks raise METADATA_CONFLICT — this pass, the album-vs-folder test in
    classify.py, and the author variant. Retracting must not sweep away the other two: they test
    different things and a title that now agrees says nothing about either."""
    from colophon.core.models import BookUnit, Finding, FindingCode, FindingSeverity, Provenance
    from colophon.core.node_classify import _fill_title_corroboration

    b = BookUnit.new(source_folder=tmp_path / "At Risk")
    b.title, b.authors = "At Risk", ["Stella Rimington"]
    b.provenance["authors"] = Provenance.TAG.value
    b.findings = [
        Finding(code=FindingCode.METADATA_CONFLICT, severity=FindingSeverity.WARN,
                detail='metadata title "Some Other Book" vs folder "At Risk"'),   # ours: stale
        Finding(code=FindingCode.METADATA_CONFLICT, severity=FindingSeverity.WARN,
                detail='folder "At Risk" vs tag "Higher Education"'),             # classify.py
        Finding(code=FindingCode.METADATA_CONFLICT, severity=FindingSeverity.WARN,
                detail="author: tag 'X' vs folder 'Y'"),                          # author variant
        Finding(code=FindingCode.EMPTY_AUDIO, severity=FindingSeverity.ERROR, detail="zero length"),
    ]
    b.acknowledged_findings = [FindingCode.METADATA_CONFLICT]

    _fill_title_corroboration([b])

    details = [f.detail for f in b.findings]
    assert 'metadata title "Some Other Book" vs folder "At Risk"' not in details
    assert 'folder "At Risk" vs tag "Higher Education"' in details
    assert "author: tag 'X' vs folder 'Y'" in details
    assert "zero length" in details
    # A conflict of another kind still stands, so the code-keyed acknowledgement must stay.
    assert FindingCode.METADATA_CONFLICT in b.acknowledged_findings


def test_fill_title_corroboration_mutates_no_field(tmp_path):
    from colophon.core.models import BookUnit, Provenance
    from colophon.core.node_classify import _fill_title_corroboration

    b = BookUnit.new(source_folder=tmp_path / "At Risk")
    b.title, b.authors = "Some Other Book", ["Stella Rimington"]
    b.provenance["authors"] = Provenance.TAG.value
    before = (b.title, list(b.authors), b.publish_year, dict(b.provenance))

    _fill_title_corroboration([b])

    assert (b.title, list(b.authors), b.publish_year, dict(b.provenance)) == before


def test_author_resolves_from_folder_when_tag_is_blank(tmp_path):
    # /root/P/Wendy Pini/<book folder>/ElfQuest - Chapter01.opus, artist blank -> no tag author.
    # The author-depth folder "Wendy Pini" must win; not ' ' or 'ElfQuest' or empty.
    root = tmp_path / "unsorted"
    d = root / "P" / "Wendy Pini" / "Wendy Pini.-.ElfQuest Bk01.-.Journey to Sorrows End"
    d.mkdir(parents=True)
    (d / "ElfQuest - Chapter01.opus").write_bytes(b"")
    from colophon.adapters.config import Config
    from colophon.app_context import AppContext
    from colophon.core.graph_classify import classify_graph
    from colophon.core.node_classify import classify_nodes
    from colophon.services.graph_build import build_graph
    ctx = AppContext.create(Config(db_path=tmp_path / "db.sqlite", scan_paths=[root]))
    g = build_graph(ctx.books, root, template="$Author - $Title")
    books = [bn.book for bn in g.books.values()]
    classify_graph(g, root=root)
    classify_nodes(g, books, root=root, overrides={}, filename_template="$Author - $Title")
    assert books[0].authors == ["Wendy Pini"]
    ctx.close()


def test_value_for_rejects_junk_author_fallback():
    # A '.-.'-spanning folder name reaching the author fallback (structural votes carry no value) is
    # not an author name -> rejected, so the junk never fills down (the parent author folder wins).
    from colophon.core.node_classify import Evidence, _value_for
    structural = [Evidence("author", 2.0, "sits at the library's typical author depth")]
    assert _value_for("author", structural, "Kahlil Gibran.-.The Prophet") is None
    assert _value_for("author", structural, "Kahlil Gibran") == "Kahlil Gibran"
    # a clean book-derived author value is kept; a series fallback is untouched by the author gate.
    named = [Evidence("author", 3.0, "tag artist", value="Diana Gabaldon")]
    assert _value_for("author", named, None) == "Diana Gabaldon"
    assert _value_for("series", [Evidence("series", 2.0, "ramp")], "Outlander") == "Outlander"
    # a series-labelled folder name is not an author value either -> rejected to the parent author
    assert _value_for("author", structural, "Acorna (Series) r") is None


def test_author_conflict_is_flagged_as_metadata_conflict(tmp_path):
    from colophon.core.graph_classify import classify_graph
    from colophon.core.models import EmbeddedTags, FindingCode, SourceFile
    from colophon.core.node_classify import classify_nodes

    root = tmp_path
    folder = str(root / "Isaac Asimov")

    def tagged(artist):
        b = _book(folder, authors=[artist], prov="tag")
        b.source_files = [SourceFile(path=Path(folder) / f"{artist}.opus", size=1,
                                     duration_seconds=0.0, ext="opus", tags=EmbeddedTags(artist=artist))]
        return b

    # three books corroborate the folder author; one dissents with a narrator-style tag; one adds a
    # co-author (a superset of the folder author, not a different person -> must NOT flag)
    corroborate = [tagged("Isaac Asimov") for _ in range(3)]
    dissent = tagged("Some Narrator")
    coauthor = tagged("Isaac Asimov & Robert Silverberg")
    g = _graph_with({folder: [*corroborate, dissent, coauthor]}, root)
    classify_graph(g, root=root)
    classify_nodes(g, [bn.book for bn in g.books.values()], root=root, overrides={})

    # the dissenting book: its tag disagrees with the corroborated folder author -> flagged for review
    assert any(f.code == FindingCode.METADATA_CONFLICT and (f.detail or "").startswith("author:")
               for f in dissent.findings), dissent.findings
    # a corroborating book (tag == folder author) is NOT a conflict
    assert not any(f.code == FindingCode.METADATA_CONFLICT for f in corroborate[0].findings)
    # a co-author superset (same primary, extra name) is format/completeness, not a conflict
    assert not any(f.code == FindingCode.METADATA_CONFLICT for f in coauthor.findings)


def test_identity_confidence_no_longer_certifies_a_lone_tag(tmp_path):
    # Regression: a tag-sourced author read a flat 0.9 and a populated series added 0.1, so an
    # uncorroborated tag reached 100.
    from colophon.core.graph import Graph
    from colophon.core.models import BookUnit, EmbeddedTags, SourceFile
    from colophon.core.node_classify import book_identity_confidence

    folder = tmp_path / "Assorted" / "Disc 1"
    folder.mkdir(parents=True)
    book = BookUnit.new(source_folder=folder)
    book.title = "Dune"
    book.authors = ["Frank Herbert"]
    book.provenance = {"authors": "tag", "title": "tag"}
    book.source_files = [SourceFile(path=folder / "track01.mp3", size=1, duration_seconds=1.0,
                                    ext="mp3", tags=EmbeddedTags(artist="Frank Herbert",
                                                                 album="Dune"))]
    score = book_identity_confidence(book, Graph(), tmp_path)
    assert score <= 70, f"local-only evidence must not exceed the ceiling, got {score}"


def _node(g, path, kind, value, source):
    d = DirectoryNode(path=Path(path))
    d.kind, d.kind_value, d.kind_source = kind, value, source
    if kind == "author":
        d.author = value
    g.directories[d.id] = d
    return d


def test_a_confirmed_series_folder_stamps_confirmed_folder():
    from colophon.core.node_classify import _fill_series_ramp
    g = Graph()
    _node(g, "/lib/Vlad Taltos", "series", "Vlad Taltos", "manual")
    b = _book("/lib/Vlad Taltos/02 - Yendi")
    _fill_series_ramp(g, [b], root=Path("/lib"))
    assert b.series[0].name == "Vlad Taltos"
    assert b.provenance["series"] == "confirmed_folder"


def test_an_auto_series_folder_still_stamps_graphing():
    from colophon.core.node_classify import _fill_series_ramp
    g = Graph()
    _node(g, "/lib/Vlad Taltos", "series", "Vlad Taltos", "")
    b = _book("/lib/Vlad Taltos/02 - Yendi")
    _fill_series_ramp(g, [b], root=Path("/lib"))
    assert b.provenance["series"] == "graphing"


def test_a_confirmed_author_folder_stamps_confirmed_folder_not_manual():
    """MANUAL would freeze the author: re-derives skip it and a later reclassify never moves it."""
    from colophon.core.node_classify import _fill_down
    g = Graph()
    _node(g, "/lib/Frank Herbert", "author", "Frank Herbert", "manual")
    b = _book("/lib/Frank Herbert/Dune")
    _fill_down(g, [b], {}, root=Path("/lib"), author_depth=None)
    assert b.authors == ["Frank Herbert"]
    assert b.provenance["authors"] == "confirmed_folder"


def test_a_confirmed_author_folder_settles_a_tag_that_disagrees_with_it():
    """Confirming the folder is the user's answer to 'is the folder or the tag right?': the folder's
    author wins and the author conflict it answered is retracted, dismissal and all."""
    from colophon.core.models import Finding, FindingCode, FindingSeverity
    from colophon.core.node_classify import _fill_down
    g = Graph()
    _node(g, "/lib/Tom Clancy", "author", "Tom Clancy", "manual")
    b = _book("/lib/Tom Clancy/Rainbow Six", authors=["Tom Clancy - Rainbow Six"], prov="tag")
    author_conflict = Finding(code=FindingCode.METADATA_CONFLICT, severity=FindingSeverity.WARN,
                              detail="author: tag 'Tom Clancy - Rainbow Six' vs folder 'Tom Clancy'")
    title_conflict = Finding(code=FindingCode.METADATA_CONFLICT, severity=FindingSeverity.WARN,
                             detail='metadata title "X" vs folder "Rainbow Six"')
    b.findings = [author_conflict, title_conflict]
    b.acknowledged_findings = [author_conflict.key, title_conflict.key]
    _fill_down(g, [b], {}, root=Path("/lib"), author_depth=None)
    assert b.authors == ["Tom Clancy"]
    assert b.provenance["authors"] == "confirmed_folder"
    assert b.findings == [title_conflict]
    assert b.acknowledged_findings == [title_conflict.key]


def test_a_confirmed_author_folder_never_overwrites_a_manual_author():
    from colophon.core.node_classify import _fill_down
    g = Graph()
    _node(g, "/lib/Tom Clancy", "author", "Tom Clancy", "manual")
    b = _book("/lib/Tom Clancy/Red Rabbit", authors=["Grant Blackwood"], prov="manual")
    _fill_down(g, [b], {}, root=Path("/lib"), author_depth=None)
    assert b.authors == ["Grant Blackwood"]
    assert b.provenance["authors"] == "manual"


_FOLDER_NAME_DETAIL = "folder name: folder 'Neal Stephenson' vs tags 'Top 100 Sci-Fi Books'"


def _folder_name_findings(book):
    from colophon.core.models import FindingCode
    return [f for f in book.findings
            if f.code == FindingCode.METADATA_CONFLICT and (f.detail or "").startswith("folder name:")]


def test_an_author_folder_whose_name_disagrees_with_its_elected_value_flags_its_books():
    # A bulk tagger stamped every book's artist, so the tags elected that string as the folder's
    # author and every book agrees with it: only the folder's own name exposes the mistake.
    from colophon.core.node_classify import _fill_folder_name_conflict
    g = Graph()
    _node(g, "/lib/Neal Stephenson", "author", "Top 100 Sci-Fi Books", "")
    b = _book("/lib/Neal Stephenson/Neal Stephenson.-.Cryptonomicon",
              authors=["Top 100 Sci-Fi Books"], prov="tag")
    _fill_folder_name_conflict(g, [b], root=Path("/lib"))
    _fill_folder_name_conflict(g, [b], root=Path("/lib"))   # re-derive must not stack a copy
    assert [f.detail for f in _folder_name_findings(b)] == [_FOLDER_NAME_DETAIL]


def test_a_folder_name_conflict_is_retracted_once_the_folder_agrees_or_is_confirmed():
    from colophon.core.node_classify import _fill_folder_name_conflict
    root = Path("/lib")
    for kind, value, source in (("author", "Neal Stephenson", ""),        # names now agree
                                ("author", "Top 100 Sci-Fi Books", "manual"),  # the user's word
                                ("series", "Top 100 Sci-Fi Books", "")):   # no longer an author
        g = Graph()
        _node(g, "/lib/Neal Stephenson", kind, value, source)
        b = _book("/lib/Neal Stephenson/Cryptonomicon")
        g2 = Graph()
        _node(g2, "/lib/Neal Stephenson", "author", "Top 100 Sci-Fi Books", "")
        _fill_folder_name_conflict(g2, [b], root=root)
        [raised] = _folder_name_findings(b)
        b.acknowledged_findings = [raised.key]
        _fill_folder_name_conflict(g, [b], root=root)
        assert _folder_name_findings(b) == [], (kind, value, source)
        assert b.acknowledged_findings == [], (kind, value, source)


def test_classify_nodes_raises_the_folder_name_conflict_from_tag_consensus(tmp_path):
    # End to end through the classifier: the elected value comes from the books' tag artists.
    from colophon.core.graph_classify import classify_graph
    from colophon.core.models import EmbeddedTags, SourceFile
    from colophon.core.node_classify import classify_nodes

    author = tmp_path / "Neal Stephenson"
    books_by_folder = {}
    for title in ("Cryptonomicon", "Anathem", "Seveneves"):
        folder = author / f"Neal Stephenson.-.{title}"
        b = _book(str(folder), authors=["Top 100 Sci-Fi Books"], prov="tag")
        b.title = title
        b.source_files = [SourceFile(path=folder / "01.mp3", size=1, duration_seconds=0.0,
                                     ext="mp3", tags=EmbeddedTags(artist="Top 100 Sci-Fi Books"))]
        books_by_folder[str(folder)] = [b]
    g = _graph_with(books_by_folder, tmp_path)
    author_node = _dir(g, str(author))
    root_node = g.directories[DirectoryNode.id_for(tmp_path)]
    for folder in books_by_folder:
        fid = DirectoryNode.id_for(Path(folder))
        root_node.child_dirs.remove(fid)
        author_node.child_dirs.append(fid)
    root_node.child_dirs.append(author_node.id)
    classify_graph(g, root=tmp_path)
    books = [bn.book for bn in g.books.values()]
    classify_nodes(g, books, root=tmp_path, overrides={})

    assert author_node.kind == "author" and author_node.kind_value == "Top 100 Sci-Fi Books"
    for b in books:
        assert [f.detail for f in _folder_name_findings(b)] == [_FOLDER_NAME_DETAIL], b.findings


def test_title_conflict_carries_the_field_and_the_folders_title(tmp_path):
    from colophon.core.models import BookUnit, FindingCode, Provenance
    from colophon.core.node_classify import _fill_title_corroboration

    book = BookUnit.new(source_folder=tmp_path / "At Risk")
    book.title, book.authors = "Some Other Book", ["Stella Rimington"]
    book.provenance["authors"] = Provenance.TAG.value
    _fill_title_corroboration([book])

    [f] = [f for f in book.findings if f.code == FindingCode.METADATA_CONFLICT]
    assert f.detail.startswith('metadata title "')
    assert (f.field, f.current, f.suggested, f.source) == (
        "title", "Some Other Book", "At Risk", "title")


def test_title_conflict_upgrades_a_stored_unstructured_finding_and_keeps_its_dismissal(tmp_path):
    """A finding stored before findings carried structure has the same key as the one raised now, so
    it is replaced in place: the fix becomes available and a dismissal of it still holds."""
    from colophon.core.models import BookUnit, Finding, FindingCode, FindingSeverity, Provenance
    from colophon.core.node_classify import _fill_title_corroboration

    book = BookUnit.new(source_folder=tmp_path / "At Risk")
    book.title, book.authors = "Some Other Book", ["Stella Rimington"]
    book.provenance["authors"] = Provenance.TAG.value
    legacy = Finding(code=FindingCode.METADATA_CONFLICT, severity=FindingSeverity.WARN,
                     detail='metadata title "Some Other Book" vs folder "At Risk"')
    book.findings = [legacy]
    book.acknowledged_findings = [legacy.key]
    _fill_title_corroboration([book])

    assert len(book.findings) == 1
    assert book.findings[0].suggested == "At Risk"
    assert book.acknowledged_findings == [legacy.key]


def test_title_conflict_from_filenames_offers_no_value(tmp_path):
    """Only a folder-derived title is offered: the filename residual is lowercased word soup, and
    the user chose "use the folder's value" as the one fix."""
    from colophon.core.models import BookUnit, FindingCode, Provenance, SourceFile
    from colophon.core.node_classify import _fill_title_corroboration

    book = BookUnit.new(source_folder=tmp_path / "Stella Rimington")
    book.title, book.authors = "Some Other Book", ["Stella Rimington"]
    book.provenance["authors"] = Provenance.TAG.value
    book.source_files = [SourceFile(path=tmp_path / "Stella Rimington" / f"At Risk {i:02}.mp3",
                                    size=1, duration_seconds=1.0, ext="mp3") for i in (1, 2)]
    _fill_title_corroboration([book])

    [f] = [f for f in book.findings if f.code == FindingCode.METADATA_CONFLICT]
    assert f.suggested is None and f.field is None


def test_author_conflict_carries_the_field_and_the_folders_author(tmp_path):
    from colophon.core.graph_classify import classify_graph
    from colophon.core.models import EmbeddedTags, FindingCode, SourceFile
    from colophon.core.node_classify import classify_nodes

    root = tmp_path
    folder = str(root / "Isaac Asimov")

    def tagged(artist):
        b = _book(folder, authors=[artist], prov="tag")
        b.source_files = [SourceFile(path=Path(folder) / f"{artist}.opus", size=1,
                                     duration_seconds=0.0, ext="opus", tags=EmbeddedTags(artist=artist))]
        return b

    dissent = tagged("Some Narrator")
    g = _graph_with({folder: [*(tagged("Isaac Asimov") for _ in range(3)), dissent]}, root)
    classify_graph(g, root=root)
    classify_nodes(g, [bn.book for bn in g.books.values()], root=root, overrides={})

    [f] = [f for f in dissent.findings if f.code == FindingCode.METADATA_CONFLICT
           and f.detail.startswith("author:")]
    assert f.detail == "author: tag 'Some Narrator' vs folder 'Isaac Asimov'"
    assert (f.field, f.current, f.suggested, f.source) == (
        "authors", "Some Narrator", "Isaac Asimov", "tag")


def test_author_conflict_upgrades_a_stored_unstructured_finding(tmp_path):
    from colophon.core.graph_classify import classify_graph
    from colophon.core.models import EmbeddedTags, Finding, FindingCode, FindingSeverity, SourceFile
    from colophon.core.node_classify import classify_nodes

    root = tmp_path
    folder = str(root / "Isaac Asimov")

    def tagged(artist):
        b = _book(folder, authors=[artist], prov="tag")
        b.source_files = [SourceFile(path=Path(folder) / f"{artist}.opus", size=1,
                                     duration_seconds=0.0, ext="opus", tags=EmbeddedTags(artist=artist))]
        return b

    dissent = tagged("Some Narrator")
    legacy = Finding(code=FindingCode.METADATA_CONFLICT, severity=FindingSeverity.WARN,
                     detail="author: tag 'Some Narrator' vs folder 'Isaac Asimov'")
    dissent.findings = [legacy]
    dissent.acknowledged_findings = [legacy.key]
    g = _graph_with({folder: [*(tagged("Isaac Asimov") for _ in range(3)), dissent]}, root)
    classify_graph(g, root=root)
    classify_nodes(g, [bn.book for bn in g.books.values()], root=root, overrides={})

    assert [f.suggested for f in dissent.findings] == ["Isaac Asimov"]
    assert dissent.acknowledged_findings == [legacy.key]


def test_fill_title_corroboration_offers_the_folder_title_an_abbreviation_stands_for(tmp_path):
    """A ripper's abbreviation ('Slov Cd') raises the structured title finding whose fix is the
    folder title it abbreviates, so the one-click 'Use' action applies."""
    from colophon.core.models import BookUnit, FindingCode, Provenance
    from colophon.core.node_classify import _fill_title_corroboration

    b = BookUnit.new(source_folder=tmp_path / "EE Smith.-.Skylark Bk3.-.Skylark of Valeron")
    b.title, b.authors = "Slov Cd", ["E. E. Smith"]
    b.provenance["title"] = Provenance.TAG.value

    _fill_title_corroboration([b])

    (f,) = [f for f in b.findings if f.code == FindingCode.METADATA_CONFLICT]
    assert (f.field, f.current, f.suggested) == ("title", "Slov Cd", "Skylark of Valeron")


def test_a_title_conflict_raised_on_the_copy_reaches_the_stored_book():
    # The controller re-derives on copies; without this sync a title that began contradicting its
    # folder lost its score but never gained the finding, so the one-click fix never appeared.
    from colophon.core.models import Finding, FindingCode, FindingSeverity
    from colophon.core.node_classify import sync_derived_conflicts
    stored = _book("/lib/EE Smith/Skylark of Valeron")
    copy = stored.model_copy(deep=True)
    conflict = Finding(code=FindingCode.METADATA_CONFLICT, severity=FindingSeverity.WARN,
                       detail='metadata title "Slov Cd" vs folder "Skylark of Valeron"',
                       field="title", current="Slov Cd", suggested="Skylark of Valeron", source="title")
    copy.findings = [conflict]
    sync_derived_conflicts(stored, copy)
    assert stored.findings == [conflict]
    stored.acknowledged_findings = [conflict.key]
    sync_derived_conflicts(stored, stored.model_copy(update={"findings": []}))
    assert stored.findings == [] and stored.acknowledged_findings == []   # retracted, dismissal too


def test_an_author_conflict_suggests_the_folders_people_separately():
    from colophon.core.models import EmbeddedTags, SourceFile
    from colophon.core.node_classify import _fill_down
    g = Graph()
    _node(g, "/lib/Arthur Clarke & Stephen Baxter", "author", "Arthur Clarke & Stephen Baxter", "")
    b = _book("/lib/Arthur Clarke & Stephen Baxter/Time's Eye", authors=["Zed Quill"], prov="tag")
    b.source_files = [SourceFile(path=b.source_folder / "a.mp3", size=1, duration_seconds=1.0, ext="mp3",
                                 tags=EmbeddedTags(artist="Zed Quill"))]
    _fill_down(g, [b], {}, root=Path("/lib"), author_depth=None)
    [conflict] = [f for f in b.findings if f.field == "authors"]
    assert conflict.suggested == "Arthur Clarke; Stephen Baxter"
    assert conflict.detail == "author: tag 'Zed Quill' vs folder 'Arthur Clarke & Stephen Baxter'"
