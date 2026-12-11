"""Search: full-text over the catalog (SQLite FTS5) with filters, and a fuzzy fallback for typos.

Query text understands a few prefixes, so the box in the web app and the CLI argument are one
language: ``austen persuasion``, ``author:austen``, ``subject:"science fiction"``, ``tag:signed``,
``isbn:0141439807`` (or just the ISBN), ``in:Fiction/British`` (a location), ``year:1950-1970``,
``status:in_stock``.
"""

from __future__ import annotations

import re
import shlex
import sqlite3
from dataclasses import dataclass, field
from typing import Any

from rapidfuzz import fuzz, process

from . import isbn as isbnlib
from .catalog import authors_of
from .text import fold

PREFIXES = ("author", "subject", "tag", "isbn", "in", "year", "status", "collection", "publisher")


@dataclass
class Query:
    text: str = ""
    author: str | None = None
    subject: str | None = None
    tag: str | None = None
    isbn: str | None = None
    location: str | None = None
    collection: str | None = None
    publisher: str | None = None
    year_from: int | None = None
    year_to: int | None = None
    in_stock: bool = False
    limit: int = 25
    offset: int = 0
    terms: list[str] = field(default_factory=list)


def parse(text: str, **filters: Any) -> Query:
    """Split ``text`` into free terms and ``prefix:value`` filters; keyword ``filters`` win."""
    query = Query(**{k: v for k, v in filters.items() if v is not None and k in Query.__dataclass_fields__})
    try:
        tokens = shlex.split(text or "")
    except ValueError:
        tokens = (text or "").split()
    for token in tokens:
        prefix, sep, value = token.partition(":")
        prefix = prefix.lower()
        if sep and prefix in PREFIXES and value:
            if prefix == "year":
                bounds = re.findall(r"\d{4}", value)
                if bounds:
                    query.year_from = query.year_from or int(bounds[0])
                    query.year_to = query.year_to or int(bounds[-1])
            elif prefix == "status":
                query.in_stock = query.in_stock or value.lower() in {"in_stock", "instock", "stock", "available"}
            elif prefix == "in":
                query.location = query.location or value
            else:
                if getattr(query, prefix) is None:
                    setattr(query, prefix, value)
        else:
            query.terms.append(token)
    if not query.isbn and len(query.terms) == 1 and isbnlib.normalize(query.terms[0]):
        query.isbn = query.terms.pop()
    query.text = " ".join(query.terms)
    return query


def _fts(term_text: str) -> str:
    """Free text as an FTS5 expression: every word must appear (as a prefix), quoted so syntax is inert."""
    words = [w for w in re.findall(r"\w+", fold(term_text)) if w]
    return " AND ".join(f'"{w}"*' for w in words)


def _fts_column(column: str, value: str) -> str:
    words = [w for w in re.findall(r"\w+", fold(value)) if w]
    return " AND ".join(f'{column} : "{w}"*' for w in words)


def search(conn: sqlite3.Connection, query: Query | str) -> dict[str, Any]:
    if isinstance(query, str):
        query = parse(query)
    clauses: list[str] = []
    params: list[Any] = []
    match_parts = []
    if query.text:
        match_parts.append(_fts(query.text))
    if query.author:
        match_parts.append(_fts_column("authors", query.author))
    if query.subject:
        match_parts.append(_fts_column("subjects", query.subject))
    if query.publisher:
        match_parts.append(_fts_column("publisher", query.publisher))
    match = " AND ".join(p for p in match_parts if p)
    if match:
        clauses.append("b.id IN (SELECT rowid FROM books_fts WHERE books_fts MATCH ?)")
        params.append(match)
    if query.isbn:
        isbn13 = isbnlib.normalize(query.isbn)
        clauses.append("b.isbn13 = ?")
        params.append(isbn13 or query.isbn)
    if query.tag:
        clauses.append("b.id IN (SELECT book_id FROM tags WHERE tag = ?)")
        params.append(query.tag.lower())
    if query.collection:
        clauses.append("b.id IN (SELECT cb.book_id FROM collection_books cb JOIN collections c ON c.id = cb.collection_id WHERE c.name = ?)")
        params.append(query.collection)
    if query.location:
        path = query.location.strip("/")
        clauses.append("""b.id IN (SELECT c.book_id FROM copies c JOIN locations l ON l.id = c.location_id
                          WHERE c.status IN ('in_stock','reserved') AND (l.path = ? OR l.path LIKE ?))""")
        params += [path, path + "/%"]
    if query.year_from:
        clauses.append("b.published_year >= ?")
        params.append(query.year_from)
    if query.year_to:
        clauses.append("b.published_year <= ?")
        params.append(query.year_to)
    if query.in_stock:
        clauses.append("EXISTS (SELECT 1 FROM copies c WHERE c.book_id = b.id AND c.status = 'in_stock')")
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    order = "ORDER BY b.sort_title"
    if match:
        order = "ORDER BY (SELECT bm25(books_fts, 10.0, 4.0, 6.0, 1.0, 2.0, 2.0, 0.5, 8.0) FROM books_fts WHERE rowid = b.id AND books_fts MATCH ?), b.sort_title"
    try:
        total = conn.execute(f"SELECT COUNT(*) FROM books b {where}", params).fetchone()[0]
        rows = conn.execute(
            f"SELECT b.id FROM books b {where} {order} LIMIT ? OFFSET ?",
            (*params, *( [match] if match else [] ), query.limit, query.offset),
        ).fetchall()
    except sqlite3.OperationalError:
        total, rows = 0, []
    fuzzy = False
    ids = [r["id"] for r in rows]
    if total == 0 and query.text and not (query.isbn or query.tag or query.location or query.collection):
        ids = _fuzzy(conn, query.text, query.limit)
        total, fuzzy = len(ids), bool(ids)
    return {"total": total, "fuzzy": fuzzy, "items": [summary(conn, i) for i in ids], "query": _describe(query)}


def _fuzzy(conn: sqlite3.Connection, text: str, limit: int) -> list[int]:
    """Typos and misreadings ("Fride & prejudice"): the closest titles and authors."""
    choices: dict[int, str] = {}
    for row in conn.execute("SELECT id, title FROM books"):
        choices[row["id"]] = fold(f"{row['title']} {' '.join(authors_of(conn, row['id']))}")
    hits = process.extract(fold(text), choices, scorer=fuzz.token_set_ratio, limit=limit, score_cutoff=72)
    return [key for _, _, key in hits]


def summary(conn: sqlite3.Connection, book_id: int) -> dict[str, Any]:
    row = conn.execute(
        """SELECT b.id, b.title, b.subtitle, b.isbn13, b.published_year, b.publisher, b.cover_url, b.verified,
                  (SELECT COUNT(*) FROM copies c WHERE c.book_id = b.id AND c.status = 'in_stock') AS in_stock,
                  (SELECT MIN(price_cents) FROM copies c WHERE c.book_id = b.id AND c.status = 'in_stock') AS price_from,
                  (SELECT GROUP_CONCAT(DISTINCT l.path) FROM copies c JOIN locations l ON l.id = c.location_id
                     WHERE c.book_id = b.id AND c.status IN ('in_stock','reserved')) AS locations
           FROM books b WHERE b.id = ?""",
        (book_id,),
    ).fetchone()
    item = dict(row)
    item["verified"] = bool(item["verified"])
    item["authors"] = authors_of(conn, book_id)
    item["locations"] = sorted((item["locations"] or "").split(",")) if item["locations"] else []
    return item


def _describe(query: Query) -> dict[str, Any]:
    return {k: v for k, v in query.__dict__.items() if v not in (None, "", [], False, 0) and k not in ("limit", "offset", "terms")}
