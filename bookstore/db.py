"""The SQLite store: connection, forward-only migrations, and small helpers.

The schema version is ``PRAGMA user_version``. A migration is appended to ``MIGRATIONS`` and never
edited once released; ``migrate`` applies the ones a database has not seen, each in a transaction.
Search runs on SQLite's FTS5 (``books_fts``), kept in step by ``catalog.reindex``.
"""

from __future__ import annotations

import itertools
import json
import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Iterator

MIGRATIONS: list[str] = [
    # 1 — the catalog, inventory, organization, intake and tracking tables.
    """
    CREATE TABLE books (
        id             INTEGER PRIMARY KEY,
        isbn13         TEXT UNIQUE,
        isbn10         TEXT,
        title          TEXT NOT NULL,
        subtitle       TEXT,
        sort_title     TEXT NOT NULL,
        publisher      TEXT,
        published_year INTEGER,
        pages          INTEGER,
        language       TEXT,
        binding        TEXT,
        description    TEXT,
        cover_url      TEXT,
        work_key       TEXT,
        source         TEXT NOT NULL DEFAULT 'manual',
        confidence     REAL,
        verified       INTEGER NOT NULL DEFAULT 0,
        created_at     TEXT NOT NULL,
        updated_at     TEXT NOT NULL
    );
    CREATE INDEX books_work_key ON books(work_key);
    CREATE INDEX books_sort_title ON books(sort_title);

    CREATE TABLE authors (
        id        INTEGER PRIMARY KEY,
        name      TEXT NOT NULL UNIQUE COLLATE NOCASE,
        sort_name TEXT NOT NULL
    );
    CREATE TABLE book_authors (
        book_id   INTEGER NOT NULL REFERENCES books(id) ON DELETE CASCADE,
        author_id INTEGER NOT NULL REFERENCES authors(id),
        position  INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (book_id, author_id)
    );
    CREATE TABLE subjects (
        id   INTEGER PRIMARY KEY,
        name TEXT NOT NULL UNIQUE COLLATE NOCASE
    );
    CREATE TABLE book_subjects (
        book_id    INTEGER NOT NULL REFERENCES books(id) ON DELETE CASCADE,
        subject_id INTEGER NOT NULL REFERENCES subjects(id),
        PRIMARY KEY (book_id, subject_id)
    );
    CREATE TABLE tags (
        book_id INTEGER NOT NULL REFERENCES books(id) ON DELETE CASCADE,
        tag     TEXT NOT NULL COLLATE NOCASE,
        PRIMARY KEY (book_id, tag)
    );
    CREATE TABLE collections (
        id          INTEGER PRIMARY KEY,
        name        TEXT NOT NULL UNIQUE COLLATE NOCASE,
        description TEXT,
        created_at  TEXT NOT NULL
    );
    CREATE TABLE collection_books (
        collection_id INTEGER NOT NULL REFERENCES collections(id) ON DELETE CASCADE,
        book_id       INTEGER NOT NULL REFERENCES books(id) ON DELETE CASCADE,
        added_at      TEXT NOT NULL,
        PRIMARY KEY (collection_id, book_id)
    );
    CREATE TABLE locations (
        id         INTEGER PRIMARY KEY,
        path       TEXT NOT NULL UNIQUE COLLATE NOCASE,
        name       TEXT NOT NULL,
        parent_id  INTEGER REFERENCES locations(id),
        created_at TEXT NOT NULL
    );

    CREATE TABLE copies (
        id          INTEGER PRIMARY KEY,
        book_id     INTEGER NOT NULL REFERENCES books(id),
        sku         TEXT NOT NULL UNIQUE,
        condition   TEXT NOT NULL DEFAULT 'good'
                    CHECK (condition IN ('new','fine','very_good','good','fair','poor')),
        status      TEXT NOT NULL DEFAULT 'in_stock'
                    CHECK (status IN ('in_stock','reserved','sold','withdrawn')),
        location_id INTEGER REFERENCES locations(id),
        cost_cents  INTEGER,
        price_cents INTEGER,
        acquired_at TEXT NOT NULL,
        sold_at     TEXT,
        notes       TEXT
    );
    CREATE INDEX copies_book ON copies(book_id);
    CREATE INDEX copies_status ON copies(status);
    CREATE INDEX copies_location ON copies(location_id);

    CREATE TABLE sales (
        id          INTEGER PRIMARY KEY,
        copy_id     INTEGER NOT NULL REFERENCES copies(id),
        book_id     INTEGER NOT NULL REFERENCES books(id),
        price_cents INTEGER NOT NULL,
        cost_cents  INTEGER,
        channel     TEXT NOT NULL DEFAULT 'store',
        sold_at     TEXT NOT NULL,
        returned_at TEXT
    );
    CREATE INDEX sales_sold_at ON sales(sold_at);

    CREATE TABLE events (
        id      INTEGER PRIMARY KEY,
        at      TEXT NOT NULL,
        kind    TEXT NOT NULL,
        book_id INTEGER,
        copy_id INTEGER,
        detail  TEXT
    );
    CREATE INDEX events_book ON events(book_id);
    CREATE INDEX events_copy ON events(copy_id);

    CREATE TABLE scans (
        id          INTEGER PRIMARY KEY,
        source      TEXT NOT NULL,
        source_ref  TEXT,
        raw         TEXT,
        parsed      TEXT NOT NULL,
        status      TEXT NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending','review','accepted','rejected')),
        resolution  TEXT,
        candidates  TEXT,
        confidence  REAL,
        note        TEXT,
        book_id     INTEGER REFERENCES books(id) ON DELETE SET NULL,
        created_at  TEXT NOT NULL,
        resolved_at TEXT,
        UNIQUE (source, source_ref)
    );
    CREATE INDEX scans_status ON scans(status);

    CREATE TABLE lookup_cache (
        key        TEXT PRIMARY KEY,
        payload    TEXT NOT NULL,
        fetched_at TEXT NOT NULL
    );

    CREATE VIRTUAL TABLE books_fts USING fts5(
        title, subtitle, authors, publisher, subjects, tags, description, isbn,
        tokenize = 'unicode61 remove_diacritics 2'
    );
    """,
]

SCHEMA_VERSION = len(MIGRATIONS)
_SAVEPOINTS = itertools.count(1)


def now() -> str:
    """The current instant as ISO-8601 UTC with a ``Z``, to the second."""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def connect(path: str | Path, *, migrate_schema: bool = True) -> sqlite3.Connection:
    """Open (and by default migrate) a database. ``":memory:"`` gives a throwaway one."""
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    if str(path) != ":memory:":
        conn.execute("PRAGMA journal_mode = WAL")
    if migrate_schema:
        migrate(conn)
    return conn


def version(conn: sqlite3.Connection) -> int:
    return conn.execute("PRAGMA user_version").fetchone()[0]


def migrate(conn: sqlite3.Connection) -> int:
    """Apply pending migrations; return the resulting schema version."""
    current = version(conn)
    if current > SCHEMA_VERSION:
        raise RuntimeError(f"database schema {current} is newer than this bookstore ({SCHEMA_VERSION}); upgrade bookstore")
    for number in range(current + 1, SCHEMA_VERSION + 1):
        with transaction(conn):
            for statement in _statements(MIGRATIONS[number - 1]):
                conn.execute(statement)
            conn.execute(f"PRAGMA user_version = {number}")
    return version(conn)


def _statements(script: str) -> Iterator[str]:
    buffer = ""
    for line in script.splitlines(keepends=True):
        buffer += line
        if sqlite3.complete_statement(buffer):
            if buffer.strip():
                yield buffer.strip()
            buffer = ""
    if buffer.strip():
        yield buffer.strip()


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """A transaction that nests: an inner block joins the outer one through a savepoint."""
    if conn.in_transaction:
        name = f"sp_{next(_SAVEPOINTS)}"
        conn.execute(f"SAVEPOINT {name}")
        try:
            yield conn
        except BaseException:
            conn.execute(f"ROLLBACK TO {name}")
            conn.execute(f"RELEASE {name}")
            raise
        conn.execute(f"RELEASE {name}")
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


def dumps(value: Any) -> str | None:
    return None if value is None else json.dumps(value, ensure_ascii=False, sort_keys=True)


def loads(value: str | None, default: Any = None) -> Any:
    return default if value in (None, "") else json.loads(value)


def row_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return None if row is None else {key: row[key] for key in row.keys()}


def log_event(conn: sqlite3.Connection, kind: str, *, book_id: int | None = None, copy_id: int | None = None, **detail: Any) -> int:
    """Append to the audit trail. Every change to stock or catalog records one event."""
    cur = conn.execute(
        "INSERT INTO events (at, kind, book_id, copy_id, detail) VALUES (?, ?, ?, ?, ?)",
        (now(), kind, book_id, copy_id, dumps({k: v for k, v in detail.items() if v is not None}) if detail else None),
    )
    return int(cur.lastrowid)
