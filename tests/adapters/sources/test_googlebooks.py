import httpx
import pytest

from colophon.adapters.sources.googlebooks import GoogleBooksSource
from colophon.core.sources import SourceQuery, SourceUnavailable

_BODY = {
    "items": [
        {
            "volumeInfo": {
                "title": "The Hitchhiker's Guide to the Galaxy",
                "authors": ["Douglas Adams"],
                "publishedDate": "1979-10-12",
                "description": "Don't panic.",
                "imageLinks": {"thumbnail": "http://books/cover.jpg"},
            }
        }
    ]
}


def _source(handler) -> GoogleBooksSource:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="https://www.googleapis.com")
    return GoogleBooksSource(client=client)


async def test_search_builds_q_and_normalizes():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/books/v1/volumes"
        q = request.url.params["q"]
        assert "intitle:The Hitchhiker's Guide to the Galaxy" in q
        assert "inauthor:Douglas Adams" in q
        return httpx.Response(200, json=_BODY)

    src = _source(handler)
    results = await src.search(SourceQuery(title="The Hitchhiker's Guide to the Galaxy", author="Douglas Adams"))
    assert src.name == "googlebooks"
    assert len(results) == 1
    r = results[0]
    assert r.provider == "googlebooks"
    assert r.title == "The Hitchhiker's Guide to the Galaxy"
    assert r.authors == ["Douglas Adams"]
    assert r.publish_year == 1979
    assert r.cover_url == "http://books/cover.jpg"
    assert r.description == "Don't panic."
    assert r.isbn is None  # _BODY has no industryIdentifiers


async def test_search_by_isbn():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["q"] == "isbn:9780306406157"
        return httpx.Response(
            200,
            json={
                "items": [
                    {
                        "volumeInfo": {
                            "title": "Dune",
                            "industryIdentifiers": [
                                {"type": "ISBN_10", "identifier": "0306406152"},
                                {"type": "ISBN_13", "identifier": "9780306406157"},
                            ],
                        }
                    }
                ]
            },
        )

    results = await _source(handler).search(SourceQuery(isbn="9780306406157"))
    assert len(results) == 1
    assert results[0].isbn == "9780306406157"


async def test_search_without_title_returns_empty():
    src = _source(lambda req: httpx.Response(200, json={"items": []}))
    assert await src.search(SourceQuery(asin="B0")) == []


async def test_no_items_returns_empty():
    src = _source(lambda req: httpx.Response(200, json={}))
    assert await src.search(SourceQuery(title="Nothing")) == []


async def test_rate_limit_reports_the_source_unavailable():
    src = _source(lambda req: httpx.Response(429, text="rate limited"))
    with pytest.raises(SourceUnavailable):
        await src.search(SourceQuery(title="Dune"))


async def test_search_includes_series_as_additive_term():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["q"] = request.url.params["q"]
        return httpx.Response(200, json=_BODY)

    await _source(handler).search(
        SourceQuery(title="The Final Empire", author="Brandon Sanderson", series="Mistborn")
    )
    assert "intitle:The Final Empire" in captured["q"]
    assert "inauthor:Brandon Sanderson" in captured["q"]
    assert "Mistborn" in captured["q"]  # series threaded in as a disambiguating term
