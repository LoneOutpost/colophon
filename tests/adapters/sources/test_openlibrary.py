import httpx
import pytest

from colophon.adapters.sources.openlibrary import OpenLibrarySource
from colophon.core.sources import SourceQuery, SourceUnavailable

_DOCS = {
    "docs": [
        {
            "title": "Dune",
            "author_name": ["Frank Herbert"],
            "first_publish_year": 1965,
            "cover_i": 12345,
            "key": "/works/OL893415W",
        }
    ]
}


def _source(handler) -> OpenLibrarySource:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="https://openlibrary.org")
    return OpenLibrarySource(client=client)


async def test_search_normalizes_docs():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/search.json"
        assert request.url.params["title"] == "Dune"
        return httpx.Response(200, json=_DOCS)

    src = _source(handler)
    results = await src.search(SourceQuery(title="Dune", author="Frank Herbert"))
    assert src.name == "openlibrary"
    assert len(results) == 1
    r = results[0]
    assert r.provider == "openlibrary"
    assert r.title == "Dune"
    assert r.authors == ["Frank Herbert"]
    assert r.publish_year == 1965
    assert r.cover_url == "https://covers.openlibrary.org/b/id/12345-L.jpg"


async def test_search_by_isbn():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/search.json"
        assert request.url.params["isbn"] == "9780306406157"
        assert "title" not in request.url.params
        return httpx.Response(
            200,
            json={"docs": [{"title": "Dune", "isbn": ["9780306406157", "0306406152"]}]},
        )

    results = await _source(handler).search(SourceQuery(isbn="9780306406157"))
    assert len(results) == 1
    assert results[0].isbn == "9780306406157"


async def test_search_without_title_returns_empty():
    src = _source(lambda req: httpx.Response(200, json={"docs": []}))
    assert await src.search(SourceQuery(asin="B0")) == []


async def test_server_error_reports_the_source_unavailable():
    src = _source(lambda req: httpx.Response(500, text="boom"))
    with pytest.raises(SourceUnavailable):
        await src.search(SourceQuery(title="Dune"))


async def test_retries_on_transport_error_then_gives_up(monkeypatch):
    import tenacity

    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        raise httpx.ConnectError("boom")

    src = _source(handler)
    # neutralize backoff so the test is instant (auto-restored by monkeypatch). The
    # retry now lives on the shared http.get_json_list helper, not a per-source _get.
    from colophon.adapters import http

    monkeypatch.setattr(http._retried_get.retry, "wait", tenacity.wait_none())
    with pytest.raises(SourceUnavailable):
        await src.search(SourceQuery(title="Dune"))
    assert calls["n"] == 3
