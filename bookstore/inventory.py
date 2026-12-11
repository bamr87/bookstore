"""Stock: physical copies of catalogued books, where they are, what they cost and sell for, and
every movement in the audit trail.

A copy has a SKU (``<book id>-<n>``, printable on a shelf label), a condition, a status
(in_stock -> reserved -> sold, or withdrawn) and a location.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from .db import log_event, now, row_dict, transaction
from .models import CONDITIONS
from .organize import ensure_location, location_path

STATUSES = ("in_stock", "reserved", "sold", "withdrawn")


class InventoryError(ValueError):
    """A stock rule was broken (selling a sold copy, an unknown SKU, a negative price)."""


def _check_condition(condition: str) -> str:
    condition = condition.strip().lower().replace(" ", "_").replace("-", "_")
    if condition not in CONDITIONS:
        raise InventoryError(f"condition must be one of: {', '.join(CONDITIONS)}")
    return condition


def _check_amount(cents: int | None, what: str) -> int | None:
    if cents is not None and cents < 0:
        raise InventoryError(f"{what} cannot be negative")
    return cents


def next_sku(conn: sqlite3.Connection, book_id: int) -> str:
    count = conn.execute("SELECT COUNT(*) FROM copies WHERE book_id = ?", (book_id,)).fetchone()[0]
    n = count + 1
    while True:
        sku = f"{book_id:06d}-{n:02d}"
        if not conn.execute("SELECT 1 FROM copies WHERE sku = ?", (sku,)).fetchone():
            return sku
        n += 1


def receive(
    conn: sqlite3.Connection,
    book_id: int,
    *,
    quantity: int = 1,
    condition: str = "good",
    price_cents: int | None = None,
    cost_cents: int | None = None,
    location: str | None = None,
    notes: str | None = None,
    acquired_at: str | None = None,
    source: str | None = None,
) -> list[dict[str, Any]]:
    """Put ``quantity`` copies of a book into stock. Returns the new copies."""
    if not conn.execute("SELECT 1 FROM books WHERE id = ?", (book_id,)).fetchone():
        raise InventoryError(f"no book {book_id}")
    if not 1 <= quantity <= 500:
        raise InventoryError("quantity must be between 1 and 500")
    condition = _check_condition(condition)
    _check_amount(price_cents, "price")
    _check_amount(cost_cents, "cost")
    copies = []
    with transaction(conn):
        location_id = ensure_location(conn, location) if location else None
        for _ in range(quantity):
            sku = next_sku(conn, book_id)
            cur = conn.execute(
                """INSERT INTO copies (book_id, sku, condition, status, location_id, cost_cents, price_cents, acquired_at, notes)
                   VALUES (?, ?, ?, 'in_stock', ?, ?, ?, ?, ?)""",
                (book_id, sku, condition, location_id, cost_cents, price_cents, acquired_at or now(), notes),
            )
            copy_id = int(cur.lastrowid)
            log_event(conn, "copy.received", book_id=book_id, copy_id=copy_id, sku=sku, condition=condition,
                      price_cents=price_cents, cost_cents=cost_cents, location=location, source=source)
            copies.append(get_copy(conn, copy_id))
    return copies


def get_copy(conn: sqlite3.Connection, ref: int | str) -> dict[str, Any]:
    """A copy by id or SKU."""
    if isinstance(ref, str) and not ref.isdigit():
        row = conn.execute("SELECT * FROM copies WHERE sku = ?", (ref.strip(),)).fetchone()
    else:
        row = conn.execute("SELECT * FROM copies WHERE id = ? OR sku = ?", (int(ref), str(ref))).fetchone()
    copy = row_dict(row)
    if copy is None:
        raise InventoryError(f"no copy {ref}")
    copy["location"] = location_path(conn, copy["location_id"])
    title = conn.execute("SELECT title FROM books WHERE id = ?", (copy["book_id"],)).fetchone()
    copy["title"] = title["title"] if title else None
    return copy


def list_copies(
    conn: sqlite3.Connection,
    *,
    book_id: int | None = None,
    status: str | None = None,
    location: str | None = None,
    after_id: int = 0,
    limit: int = 100,
) -> list[dict[str, Any]]:
    clauses, params = ["c.id > ?"], [after_id]
    if book_id is not None:
        clauses.append("c.book_id = ?")
        params.append(book_id)
    if status:
        if status not in STATUSES:
            raise InventoryError(f"status must be one of: {', '.join(STATUSES)}")
        clauses.append("c.status = ?")
        params.append(status)
    if location:
        clauses.append("(l.path = ? OR l.path LIKE ?)")
        params += [location.strip("/"), location.strip("/") + "/%"]
    rows = conn.execute(
        f"""SELECT c.*, b.title, l.path AS location FROM copies c
            JOIN books b ON b.id = c.book_id LEFT JOIN locations l ON l.id = c.location_id
            WHERE {' AND '.join(clauses)} ORDER BY c.id LIMIT ?""",
        (*params, limit),
    ).fetchall()
    return [dict(r) for r in rows]


def _transition(conn: sqlite3.Connection, ref: int | str, allowed: tuple[str, ...], action: str) -> dict[str, Any]:
    copy = get_copy(conn, ref)
    if copy["status"] not in allowed:
        raise InventoryError(f"copy {copy['sku']} is {copy['status']}; cannot {action}")
    return copy


def move(conn: sqlite3.Connection, ref: int | str, location: str | None) -> dict[str, Any]:
    copy = _transition(conn, ref, ("in_stock", "reserved"), "move it")
    with transaction(conn):
        location_id = ensure_location(conn, location) if location else None
        conn.execute("UPDATE copies SET location_id = ? WHERE id = ?", (location_id, copy["id"]))
        log_event(conn, "copy.moved", book_id=copy["book_id"], copy_id=copy["id"], sku=copy["sku"], frm=copy["location"], to=location)
    return get_copy(conn, copy["id"])


def set_price(conn: sqlite3.Connection, ref: int | str, price_cents: int | None) -> dict[str, Any]:
    copy = _transition(conn, ref, ("in_stock", "reserved"), "reprice it")
    _check_amount(price_cents, "price")
    with transaction(conn):
        conn.execute("UPDATE copies SET price_cents = ? WHERE id = ?", (price_cents, copy["id"]))
        log_event(conn, "copy.priced", book_id=copy["book_id"], copy_id=copy["id"], sku=copy["sku"], frm=copy["price_cents"], to=price_cents)
    return get_copy(conn, copy["id"])


def set_condition(conn: sqlite3.Connection, ref: int | str, condition: str) -> dict[str, Any]:
    copy = _transition(conn, ref, ("in_stock", "reserved"), "regrade it")
    condition = _check_condition(condition)
    with transaction(conn):
        conn.execute("UPDATE copies SET condition = ? WHERE id = ?", (condition, copy["id"]))
        log_event(conn, "copy.graded", book_id=copy["book_id"], copy_id=copy["id"], sku=copy["sku"], frm=copy["condition"], to=condition)
    return get_copy(conn, copy["id"])


def reserve(conn: sqlite3.Connection, ref: int | str, note: str | None = None) -> dict[str, Any]:
    copy = _transition(conn, ref, ("in_stock",), "reserve it")
    with transaction(conn):
        conn.execute("UPDATE copies SET status = 'reserved' WHERE id = ?", (copy["id"],))
        log_event(conn, "copy.reserved", book_id=copy["book_id"], copy_id=copy["id"], sku=copy["sku"], note=note)
    return get_copy(conn, copy["id"])


def release(conn: sqlite3.Connection, ref: int | str) -> dict[str, Any]:
    copy = _transition(conn, ref, ("reserved",), "release it")
    with transaction(conn):
        conn.execute("UPDATE copies SET status = 'in_stock' WHERE id = ?", (copy["id"],))
        log_event(conn, "copy.released", book_id=copy["book_id"], copy_id=copy["id"], sku=copy["sku"])
    return get_copy(conn, copy["id"])


def sell(
    conn: sqlite3.Connection,
    ref: int | str,
    *,
    price_cents: int | None = None,
    channel: str = "store",
    sold_at: str | None = None,
) -> dict[str, Any]:
    """Record a sale at ``price_cents`` (default: the copy's ticket price)."""
    copy = _transition(conn, ref, ("in_stock", "reserved"), "sell it")
    price = copy["price_cents"] if price_cents is None else price_cents
    if price is None:
        raise InventoryError(f"copy {copy['sku']} has no price; give one")
    _check_amount(price, "price")
    at = sold_at or now()
    with transaction(conn):
        conn.execute("UPDATE copies SET status = 'sold', sold_at = ? WHERE id = ?", (at, copy["id"]))
        cur = conn.execute(
            "INSERT INTO sales (copy_id, book_id, price_cents, cost_cents, channel, sold_at) VALUES (?, ?, ?, ?, ?, ?)",
            (copy["id"], copy["book_id"], price, copy["cost_cents"], channel, at),
        )
        log_event(conn, "copy.sold", book_id=copy["book_id"], copy_id=copy["id"], sku=copy["sku"], price_cents=price, channel=channel, sale_id=cur.lastrowid)
    return get_copy(conn, copy["id"])


def return_sale(conn: sqlite3.Connection, ref: int | str) -> dict[str, Any]:
    """Undo the copy's last sale: back in stock where it was."""
    copy = _transition(conn, ref, ("sold",), "take it back")
    sale = conn.execute("SELECT id FROM sales WHERE copy_id = ? AND returned_at IS NULL ORDER BY id DESC LIMIT 1", (copy["id"],)).fetchone()
    with transaction(conn):
        if sale:
            conn.execute("UPDATE sales SET returned_at = ? WHERE id = ?", (now(), sale["id"]))
        conn.execute("UPDATE copies SET status = 'in_stock', sold_at = NULL WHERE id = ?", (copy["id"],))
        log_event(conn, "copy.returned", book_id=copy["book_id"], copy_id=copy["id"], sku=copy["sku"], sale_id=sale["id"] if sale else None)
    return get_copy(conn, copy["id"])


def withdraw(conn: sqlite3.Connection, ref: int | str, reason: str) -> dict[str, Any]:
    """Take a copy out of stock for good (damaged, lost, donated, pulped)."""
    copy = _transition(conn, ref, ("in_stock", "reserved"), "withdraw it")
    if not reason.strip():
        raise InventoryError("say why the copy is withdrawn")
    with transaction(conn):
        conn.execute("UPDATE copies SET status = 'withdrawn' WHERE id = ?", (copy["id"],))
        log_event(conn, "copy.withdrawn", book_id=copy["book_id"], copy_id=copy["id"], sku=copy["sku"], reason=reason.strip())
    return get_copy(conn, copy["id"])


def history(conn: sqlite3.Connection, *, book_id: int | None = None, copy: int | str | None = None, limit: int = 100) -> list[dict[str, Any]]:
    from .db import loads

    clauses, params = [], []
    if book_id is not None:
        clauses.append("book_id = ?")
        params.append(book_id)
    if copy is not None:
        clauses.append("copy_id = ?")
        params.append(get_copy(conn, copy)["id"])
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = conn.execute(f"SELECT * FROM events {where} ORDER BY id DESC LIMIT ?", (*params, limit)).fetchall()
    return [{**dict(r), "detail": loads(r["detail"], {})} for r in rows]
