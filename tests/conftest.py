"""Shared fixtures. No test touches the network: providers answer from ``FakeWeb`` through httpx's
MockTransport, so the real request building and response parsing still run."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable

import httpx
import pytest

from bookstore.config import Settings
from bookstore.db import connect
from bookstore.enrich import Lookup

ROOT = Path(__file__).resolve().parent.parent
LEGACY = ROOT / "legacy"


def ol_doc(title: str, authors: list[str], key: str, *, year: int | None = None, editions: int = 10, subjects: list[str] | None = None) -> dict[str, Any]:
    return {"key": key, "title": title, "author_name": authors, "first_publish_year": year, "edition_count": editions,
            "subject": subjects or [], "publisher": ["Penguin"], "language": ["eng"], "cover_i": 123}


def ol_edition(isbn13: str, title: str, authors: list[str], *, year: str = "2003", subjects: list[str] | None = None) -> dict[str, Any]:
    return {f"ISBN:{isbn13}": {
        "key": f"/books/OL{isbn13[-6:]}M", "title": title, "authors": [{"name": a} for a in authors],
        "publishers": [{"name": "Penguin Books"}], "publish_date": year, "number_of_pages": 480,
        "identifiers": {"isbn_13": [isbn13]}, "subjects": [{"name": s} for s in (subjects or [])],
        "cover": {"medium": "https://covers.openlibrary.org/b/id/1-M.jpg"},
    }}


class FakeWeb:
    """A tiny Open Library: editions by ISBN, works searchable by title / author / free text."""

    def __init__(self) -> None:
        self.editions: dict[str, dict[str, Any]] = {}
        self.works: list[dict[str, Any]] = []
        self.calls: list[str] = []
        self.fail_with: int | None = None

    def edition(self, isbn13: str, title: str, authors: list[str], **kw: Any) -> None:
        self.editions.update(ol_edition(isbn13, title, authors, **kw))

    def work(self, title: str, authors: list[str], key: str, **kw: Any) -> None:
        self.works.append(ol_doc(title, authors, key, **kw))

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(str(request.url))
        if self.fail_with:
            return httpx.Response(self.fail_with, json={"error": "nope"})
        params = dict(request.url.params)
        if request.url.path == "/api/books":
            key = params["bibkeys"]
            return httpx.Response(200, json={key: self.editions[key]} if key in self.editions else {})
        if request.url.path == "/search.json":
            def has(text: str, words: str) -> bool:
                return all(w in text.lower() for w in words.lower().replace(",", " ").split() if len(w) > 2)

            docs = []
            for doc in self.works:
                names = " ".join(doc["author_name"])
                if "q" in params and not (has(doc["title"] + " " + names, params["q"]) or has(params["q"], doc["title"])):
                    continue
                if "title" in params and not has(doc["title"], params["title"]):
                    continue
                if "author" in params and not has(names, params["author"]):
                    continue
                docs.append(doc)
            return httpx.Response(200, json={"numFound": len(docs), "docs": docs[: int(params.get("limit", 5))]})
        return httpx.Response(404, json={})


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(db_path=tmp_path / "test.db", request_interval=0.0, providers=("openlibrary",))


@pytest.fixture
def conn(settings: Settings):
    connection = connect(":memory:")
    yield connection
    connection.close()


@pytest.fixture
def web() -> FakeWeb:
    return FakeWeb()


@pytest.fixture
def make_lookup(conn, settings, web) -> Callable[..., Lookup]:
    def make(**overrides: Any) -> Lookup:
        client = httpx.Client(transport=httpx.MockTransport(web.handler), base_url="https://openlibrary.org")
        return Lookup(conn, replace(settings, **overrides) if overrides else settings, client=client)

    return make


@pytest.fixture
def lookup(make_lookup) -> Lookup:
    return make_lookup()


@pytest.fixture
def library(web: FakeWeb) -> FakeWeb:
    """The handful of books the 2023 cards were about."""
    web.edition("9780141439808", "Mansfield Park", ["Jane Austen"], subjects=["Fiction", "Love stories, English"])
    web.work("Mansfield Park", ["Jane Austen"], "/works/OL66530W", year=1814, editions=1100, subjects=["Fiction", "Love stories, English"])
    web.work("Pride and Prejudice", ["Jane Austen"], "/works/OL66554W", year=1813, editions=3000, subjects=["Fiction", "Courtship"])
    web.work("Watership Down", ["Richard Adams"], "/works/OL262758W", year=1972, editions=200, subjects=["Fantasy fiction", "Rabbits"])
    web.work("Watership Down", ["Martin Rosen"], "/works/OL999W", year=1978, editions=2)
    web.work("Lytton Strachey", ["Michael Holroyd"], "/works/OL1W", year=1967, editions=20, subjects=["Biography"])
    web.work("The Negro American", ["Daedalus"], "/works/OL2W", year=1966, editions=1)
    web.work("Marriage of True Minds", ["George Spater"], "/works/OL3W", year=1977, editions=3)
    return web


def legacy_json(name: str = "pg_2379.json") -> dict[str, Any]:
    return json.loads((LEGACY / "test" / "2adbb1321d218103" / name).read_text(encoding="utf-8"))
