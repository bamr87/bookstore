"""Organization: shelf locations (a path such as ``Fiction/British/A-F``), tags, collections, and
shelving suggestions from a book's subjects.
"""

from __future__ import annotations

import re
import sqlite3
from typing import Any

from .db import log_event, now, transaction

# Section -> words that, found in a book's subjects, place it there. First match wins, so the more
# specific sections come before the general ones. A store replaces this with its own map.
DEFAULT_SECTIONS: list[tuple[str, tuple[str, ...]]] = [
    ("Children", ("juvenile", "children", "picture book", "young adult")),
    ("Mystery & Crime", ("detective", "mystery", "crime", "thriller", "suspense")),
    ("Science Fiction & Fantasy", ("science fiction", "fantasy", "dystopia", "space opera")),
    ("Poetry", ("poetry", "poems", "verse")),
    ("Drama", ("drama", "plays", "theater", "theatre")),
    ("Biography", ("biography", "autobiography", "memoir", "correspondence", "letters")),
    ("History", ("history", "historical", "war", "military")),
    ("Philosophy", ("philosophy", "ethics", "metaphysics")),
    ("Religion", ("religion", "theology", "bible", "spirituality")),
    ("Science", ("science", "mathematics", "physics", "biology", "chemistry", "astronomy", "nature")),
    ("Art", ("art", "painting", "photography", "architecture", "design", "music")),
    ("Travel", ("travel", "description and travel", "guidebooks")),
    ("Cookery", ("cooking", "cookery", "recipes", "food")),
    ("Reference", ("dictionaries", "encyclopedias", "reference", "handbooks")),
    ("Fiction", ("fiction", "novel", "stories", "literature")),
]


class OrganizeError(ValueError):
    pass


def clean_path(path: str) -> str:
    parts = [" ".join(p.split()) for p in re.split(r"[/>]", path or "") if p.strip()]
    if not parts:
        raise OrganizeError("a location needs a name")
    return "/".join(parts)


def ensure_location(conn: sqlite3.Connection, path: str) -> int:
    """The id of a location path, creating it and its parents as needed."""
    path = clean_path(path)
    row = conn.execute("SELECT id FROM locations WHERE path = ?", (path,)).fetchone()
    if row:
        return int(row["id"])
    parent_id = None
    parts = path.split("/")
    with transaction(conn):
        for depth in range(1, len(parts) + 1):
            sub = "/".join(parts[:depth])
            row = conn.execute("SELECT id FROM locations WHERE path = ?", (sub,)).fetchone()
            if row:
                parent_id = int(row["id"])
                continue
            cur = conn.execute(
                "INSERT INTO locations (path, name, parent_id, created_at) VALUES (?, ?, ?, ?)",
                (sub, parts[depth - 1], parent_id, now()),
            )
            parent_id = int(cur.lastrowid)
    assert parent_id is not None
    return parent_id


def location_path(conn: sqlite3.Connection, location_id: int | None) -> str | None:
    if location_id is None:
        return None
    row = conn.execute("SELECT path FROM locations WHERE id = ?", (location_id,)).fetchone()
    return row["path"] if row else None


def locations(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Every location with its own and its subtree's in-stock copy counts, in path order."""
    rows = conn.execute(
        """SELECT l.id, l.path, l.name, l.parent_id,
                  (SELECT COUNT(*) FROM copies c WHERE c.location_id = l.id AND c.status IN ('in_stock','reserved')) AS here
           FROM locations l ORDER BY l.path"""
    ).fetchall()
    out = [dict(r) for r in rows]
    for loc in out:
        prefix = loc["path"].lower() + "/"
        loc["in_stock"] = loc["here"] + sum(o["here"] for o in out if o["path"].lower().startswith(prefix))
        loc["depth"] = loc["path"].count("/")
    return out


def tag(conn: sqlite3.Connection, book_id: int, *tags: str) -> list[str]:
    from .catalog import reindex, tags_of

    with transaction(conn):
        for raw in tags:
            value = " ".join(raw.split()).strip().lower()
            if value:
                conn.execute("INSERT OR IGNORE INTO tags (book_id, tag) VALUES (?, ?)", (book_id, value))
        log_event(conn, "book.tagged", book_id=book_id, tags=list(tags))
        reindex(conn, book_id)
    return tags_of(conn, book_id)


def untag(conn: sqlite3.Connection, book_id: int, *tags: str) -> list[str]:
    from .catalog import reindex, tags_of

    with transaction(conn):
        for raw in tags:
            conn.execute("DELETE FROM tags WHERE book_id = ? AND tag = ?", (book_id, raw.strip().lower()))
        log_event(conn, "book.untagged", book_id=book_id, tags=list(tags))
        reindex(conn, book_id)
    return tags_of(conn, book_id)


def all_tags(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    return [dict(r) for r in conn.execute("SELECT tag, COUNT(*) AS books FROM tags GROUP BY tag ORDER BY books DESC, tag")]


def create_collection(conn: sqlite3.Connection, name: str, description: str | None = None) -> dict[str, Any]:
    name = " ".join(name.split())
    if not name:
        raise OrganizeError("a collection needs a name")
    with transaction(conn):
        conn.execute("INSERT OR IGNORE INTO collections (name, description, created_at) VALUES (?, ?, ?)", (name, description, now()))
        if description:
            conn.execute("UPDATE collections SET description = ? WHERE name = ?", (description, name))
    return collection(conn, name)


def collection(conn: sqlite3.Connection, name: str) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM collections WHERE name = ?", (name.strip(),)).fetchone()
    if row is None:
        raise OrganizeError(f"no collection {name!r}")
    books = conn.execute(
        """SELECT b.id, b.title FROM collection_books cb JOIN books b ON b.id = cb.book_id
           WHERE cb.collection_id = ? ORDER BY b.sort_title""", (row["id"],)).fetchall()
    return {**dict(row), "books": [dict(b) for b in books]}


def collections(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    return [dict(r) for r in conn.execute(
        """SELECT c.id, c.name, c.description, COUNT(cb.book_id) AS books FROM collections c
           LEFT JOIN collection_books cb ON cb.collection_id = c.id GROUP BY c.id ORDER BY c.name""")]


def add_to_collection(conn: sqlite3.Connection, name: str, *book_ids: int) -> dict[str, Any]:
    coll = collection(conn, name)
    with transaction(conn):
        for book_id in book_ids:
            if not conn.execute("SELECT 1 FROM books WHERE id = ?", (book_id,)).fetchone():
                raise OrganizeError(f"no book {book_id}")
            conn.execute("INSERT OR IGNORE INTO collection_books (collection_id, book_id, added_at) VALUES (?, ?, ?)", (coll["id"], book_id, now()))
    return collection(conn, name)


def remove_from_collection(conn: sqlite3.Connection, name: str, *book_ids: int) -> dict[str, Any]:
    coll = collection(conn, name)
    with transaction(conn):
        for book_id in book_ids:
            conn.execute("DELETE FROM collection_books WHERE collection_id = ? AND book_id = ?", (coll["id"], book_id))
    return collection(conn, name)


def suggest_section(subjects: list[str], sections: list[tuple[str, tuple[str, ...]]] | None = None) -> str | None:
    """The section whose keywords appear in the most subjects; on a tie, the earlier (more specific) one.

    Counting rather than taking the first hit keeps one stray subject ("Juvenile fiction" on a
    children's edition of Mansfield Park) from outvoting the other twenty.
    """
    lowered = [s.lower() for s in subjects if s]
    if not lowered:
        return None
    best, best_votes = None, 0
    for section, words in sections or DEFAULT_SECTIONS:
        patterns = [re.compile(rf"\b{re.escape(w)}") for w in words]
        votes = sum(1 for subject in lowered if any(p.search(subject) for p in patterns))
        if votes > best_votes:
            best, best_votes = section, votes
    return best


def shelving_plan(conn: sqlite3.Connection, *, root: str = "", only_unshelved: bool = True) -> list[dict[str, Any]]:
    """Where each in-stock copy would go by subject. Nothing moves until ``apply_plan``."""
    from .catalog import subjects_of

    where = "c.status IN ('in_stock','reserved')" + (" AND c.location_id IS NULL" if only_unshelved else "")
    plan = []
    for row in conn.execute(f"SELECT c.id, c.sku, c.book_id, b.title, c.location_id FROM copies c JOIN books b ON b.id = c.book_id WHERE {where} ORDER BY c.id"):
        section = suggest_section(subjects_of(conn, row["book_id"]))
        if not section:
            continue
        target = clean_path(f"{root}/{section}" if root else section)
        current = location_path(conn, row["location_id"])
        if current != target:
            plan.append({"copy_id": row["id"], "sku": row["sku"], "title": row["title"], "from": current, "to": target})
    return plan


def apply_plan(conn: sqlite3.Connection, plan: list[dict[str, Any]]) -> int:
    from .inventory import move

    with transaction(conn):
        for step in plan:
            move(conn, step["copy_id"], step["to"])
    return len(plan)
