"""The HTTP API (``/api/v1``) and the web app that runs on it.

Conventions (the fleet's UPS-BE rules): JSON bodies with snake_case keys, ids as strings, ISO-8601
UTC timestamps, cursor pagination (``?limit=&cursor=`` -> ``{items, next_cursor}``), one error
envelope for every non-2xx, ``/healthz`` ``/readyz`` ``/version``, and ``X-Request-Id`` /
``X-App-Version`` on every response. Money goes in as ``price``/``cost`` text ("3.50") and comes
out as ``*_cents`` integers.

SQLite has one writer; requests take a lock around their database work, which is plenty for a shop.
"""

from __future__ import annotations

import asyncio
import io
import logging
import os
import sqlite3
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, File, Form, Query, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import __version__, analytics, catalog, intake, inventory, organize, search, transfer
from . import isbn as isbnlib
from .catalog import CatalogError
from .config import Settings, load_settings
from .db import connect, version
from .enrich import Lookup
from .intake import IntakeError
from .inventory import InventoryError
from .models import Observation
from .money import parse as parse_money
from .organize import OrganizeError

log = logging.getLogger("bookstore.api")
STATIC = Path(__file__).parent / "web" / "static"
ID_KEYS = {"id", "book_id", "copy_id", "scan_id", "parent_id", "location_id", "collection_id", "sale_id"}


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, details: list[Any] | None = None):
        super().__init__(message)
        self.status, self.code, self.message, self.details = status, code, message, details or []


def out(value: Any) -> Any:
    """Ids become strings on the way out (UPS-BE-02)."""
    if isinstance(value, dict):
        return {k: (str(v) if k in ID_KEYS and isinstance(v, int) else out(v)) for k, v in value.items()}
    if isinstance(value, list):
        return [out(v) for v in value]
    return value


def page(items: list[dict[str, Any]], limit: int, key: str = "id") -> dict[str, Any]:
    next_cursor = str(items[-1][key]) if len(items) == limit and items else None
    return {"items": out(items), "next_cursor": next_cursor}


def _cursor(cursor: str | None) -> int:
    if not cursor:
        return 0
    if not cursor.isdigit():
        raise ApiError(400, "request.bad_cursor", "cursor is not one this API issued")
    return int(cursor)


def _money(value: str | None, field: str) -> int | None:
    try:
        return parse_money(value)
    except ValueError as exc:
        raise ApiError(422, "request.invalid", str(exc), [{"field": field, "message": str(exc)}]) from exc


# -- request bodies --------------------------------------------------------------------------------
class BookIn(BaseModel):
    title: str = Field(min_length=1, max_length=500)
    authors: list[str] = Field(default_factory=list, max_length=20)
    isbn: str | None = None
    subtitle: str | None = None
    publisher: str | None = None
    published_year: int | None = Field(default=None, ge=1400, le=2100)
    pages: int | None = Field(default=None, ge=1, le=100000)
    language: str | None = None
    binding: str | None = None
    description: str | None = Field(default=None, max_length=20000)
    subjects: list[str] = Field(default_factory=list, max_length=40)


class BookPatch(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=500)
    authors: list[str] | None = Field(default=None, max_length=20)
    isbn: str | None = None
    subtitle: str | None = None
    publisher: str | None = None
    published_year: int | None = Field(default=None, ge=1400, le=2100)
    pages: int | None = Field(default=None, ge=1, le=100000)
    language: str | None = None
    binding: str | None = None
    description: str | None = Field(default=None, max_length=20000)
    subjects: list[str] | None = Field(default=None, max_length=40)
    verified: bool | None = None


class ReceiveIn(BaseModel):
    quantity: int = Field(default=1, ge=1, le=500)
    condition: str = "good"
    price: str | None = None
    cost: str | None = None
    location: str | None = None
    notes: str | None = Field(default=None, max_length=2000)


class ScanIn(BaseModel):
    code: str | None = Field(default=None, description="An ISBN or a barcode payload", max_length=40)
    title: str | None = Field(default=None, max_length=500)
    authors: list[str] = Field(default_factory=list, max_length=20)
    receive: int = Field(default=0, ge=0, le=500)
    price: str | None = None
    cost: str | None = None
    condition: str | None = None
    location: str | None = None


class AcceptIn(BaseModel):
    candidate: int | None = Field(default=None, ge=0)
    receive: int | None = Field(default=None, ge=0, le=500)
    title: str | None = None
    authors: list[str] | None = None
    isbn: str | None = None


class BulkAcceptIn(BaseModel):
    min_score: float = Field(ge=0.5, le=1.0)
    limit: int | None = Field(default=None, ge=1, le=5000)
    apply: bool = False


class NoteIn(BaseModel):
    note: str | None = Field(default=None, max_length=1000)


class CopyPatch(BaseModel):
    price: str | None = None
    condition: str | None = None
    location: str | None = None


class SellIn(BaseModel):
    price: str | None = None
    channel: str = Field(default="store", max_length=40)


class WithdrawIn(BaseModel):
    reason: str = Field(min_length=1, max_length=500)


class TagsIn(BaseModel):
    tags: list[str] = Field(min_length=1, max_length=20)


class CollectionIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)


class CollectionBooksIn(BaseModel):
    book_ids: list[str] = Field(min_length=1, max_length=500)


class MergeIn(BaseModel):
    drop_id: str


# -- the app ---------------------------------------------------------------------------------------
class State:
    def __init__(self, settings: Settings, conn: sqlite3.Connection | None = None):
        self.settings = settings
        self.conn = conn or connect(settings.db_path)
        self.lookup = Lookup(self.conn, settings)
        # An asyncio lock, not a threading one: FastAPI enters and leaves a sync dependency in separate
        # thread-pool calls that can run on different threads, and a request waiting for the database
        # must wait in the event loop, not by holding one of the pool's worker threads.
        self.lock = asyncio.Lock()


def create_app(settings: Settings | None = None, *, conn: sqlite3.Connection | None = None, lookup: Lookup | None = None) -> FastAPI:
    settings = settings or load_settings()
    state = State(settings, conn)
    if lookup is not None:
        state.lookup = lookup

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        yield
        state.lookup.close()

    app = FastAPI(title="bookstore", version=__version__, lifespan=lifespan, docs_url="/api/docs", openapi_url="/api/v1/openapi.json", redoc_url=None)
    app.state.bookstore = state
    if settings.cors_origins:
        app.add_middleware(CORSMiddleware, allow_origins=list(settings.cors_origins), allow_methods=["*"], allow_headers=["*"])

    async def db() -> AsyncIterator[sqlite3.Connection]:
        async with state.lock:
            yield state.conn

    # -- middleware and errors -------------------------------------------------------------------
    @app.middleware("http")
    async def envelope(request: Request, call_next):
        request_id = request.headers.get("x-request-id") or uuid.uuid4().hex
        request.state.request_id = request_id
        started = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:
            log.exception("unhandled error", extra={"request_id": request_id, "path": request.url.path})
            response = _error(500, "internal.error", "something went wrong; the log has the details", request_id=request_id)
        response.headers["X-Request-Id"] = request_id
        response.headers["X-App-Version"] = __version__
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        if response.headers.get("content-type", "").startswith("text/html"):
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; img-src 'self' https://covers.openlibrary.org https://archive.org https://*.archive.org https://books.google.com https://*.googleusercontent.com data:; "
                "style-src 'self'; script-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'"
            )
            response.headers["X-Frame-Options"] = "DENY"
        if request.url.path not in ("/healthz", "/readyz"):
            log.info("%s %s %s", request.method, request.url.path, response.status_code, extra={
                "request_id": request_id, "method": request.method, "path": request.url.path,
                "status": response.status_code, "duration_ms": round((time.perf_counter() - started) * 1000, 1),
            })
        return response

    def _error(status: int, code: str, message: str, details: list[Any] | None = None, request_id: str | None = None) -> JSONResponse:
        return JSONResponse(status_code=status, content={"error": {
            "code": code, "message": message, "status": status, "details": details or [], "request_id": request_id, "retry_after": None,
        }})

    @app.exception_handler(ApiError)
    async def api_error(request: Request, exc: ApiError):
        return _error(exc.status, exc.code, exc.message, exc.details, getattr(request.state, "request_id", None))

    @app.exception_handler(CatalogError)
    @app.exception_handler(InventoryError)
    @app.exception_handler(IntakeError)
    @app.exception_handler(OrganizeError)
    async def domain_error(request: Request, exc: ValueError):
        message = str(exc)
        status, code = (404, "resource.not_found") if message.startswith("no ") else (409, f"{type(exc).__name__.removesuffix('Error').lower()}.conflict")
        return _error(status, code, message, request_id=getattr(request.state, "request_id", None))

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        details = [{"field": ".".join(str(p) for p in e["loc"] if p != "body"), "message": e["msg"]} for e in exc.errors()]
        return _error(422, "request.invalid", "the request is not valid", details, getattr(request.state, "request_id", None))

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException):
        code = {404: "resource.not_found", 405: "request.method_not_allowed"}.get(exc.status_code, "request.error")
        return _error(exc.status_code, code, str(exc.detail), request_id=getattr(request.state, "request_id", None))

    # -- operations ------------------------------------------------------------------------------
    @app.get("/healthz", tags=["ops"])
    def healthz():
        return {"status": "ok"}

    @app.get("/readyz", tags=["ops"])
    def readyz(conn: sqlite3.Connection = Depends(db)):
        try:
            conn.execute("SELECT 1 FROM books LIMIT 1").fetchall()
            return {"status": "ok", "checks": {"db": "ok", "schema": str(version(conn))}}
        except sqlite3.Error:
            return JSONResponse(status_code=503, content={"status": "degraded", "checks": {"db": "error"}})

    @app.get("/version", tags=["ops"])
    def version_info():
        return {"name": "bookstore", "version": __version__, "commit": os.environ.get("GIT_SHA"), "built_at": os.environ.get("BUILT_AT")}

    v1 = "/api/v1"

    # -- books -----------------------------------------------------------------------------------
    @app.get(f"{v1}/books", tags=["books"])
    def list_books(limit: int = Query(50, ge=1, le=200), cursor: str | None = None, conn: sqlite3.Connection = Depends(db)):
        return page(catalog.list_books(conn, after_id=_cursor(cursor), limit=limit), limit)

    @app.post(f"{v1}/books", status_code=201, tags=["books"])
    def create_book(body: BookIn, conn: sqlite3.Connection = Depends(db)):
        book_id = catalog.add_book(conn, **body.model_dump(exclude_none=True))
        return out(catalog.get_book(conn, book_id))

    def _book(conn: sqlite3.Connection, book_id: str) -> dict[str, Any]:
        book = catalog.get_book(conn, int(book_id)) if book_id.isdigit() else None
        if book is None:
            raise ApiError(404, "resource.not_found", f"no book {book_id}")
        return book

    @app.get(f"{v1}/books/{{book_id}}", tags=["books"])
    def get_book(book_id: str, conn: sqlite3.Connection = Depends(db)):
        book = _book(conn, book_id)
        book["copies"] = inventory.list_copies(conn, book_id=book["id"], limit=500)
        return out(book)

    @app.patch(f"{v1}/books/{{book_id}}", tags=["books"])
    def patch_book(book_id: str, body: BookPatch, conn: sqlite3.Connection = Depends(db)):
        book = _book(conn, book_id)
        fields = body.model_dump(exclude_unset=True)
        if "isbn" in fields:
            fields["isbn13"] = fields.pop("isbn")
        return out(catalog.update_book(conn, book["id"], **fields))

    @app.delete(f"{v1}/books/{{book_id}}", status_code=204, tags=["books"])
    def delete_book(book_id: str, conn: sqlite3.Connection = Depends(db)):
        catalog.delete_book(conn, _book(conn, book_id)["id"])
        return Response(status_code=204)

    @app.post(f"{v1}/books/{{book_id}}/copies", status_code=201, tags=["inventory"])
    def receive_copies(book_id: str, body: ReceiveIn, conn: sqlite3.Connection = Depends(db)):
        copies = inventory.receive(
            conn, _book(conn, book_id)["id"], quantity=body.quantity, condition=body.condition,
            price_cents=_money(body.price, "price"), cost_cents=_money(body.cost, "cost"), location=body.location, notes=body.notes,
        )
        return {"items": out(copies)}

    @app.post(f"{v1}/books/{{book_id}}/tags", tags=["organize"])
    def add_tags(book_id: str, body: TagsIn, conn: sqlite3.Connection = Depends(db)):
        return {"tags": organize.tag(conn, _book(conn, book_id)["id"], *body.tags)}

    @app.delete(f"{v1}/books/{{book_id}}/tags/{{tag}}", tags=["organize"])
    def remove_tag(book_id: str, tag: str, conn: sqlite3.Connection = Depends(db)):
        return {"tags": organize.untag(conn, _book(conn, book_id)["id"], tag)}

    @app.get(f"{v1}/books/{{book_id}}/history", tags=["inventory"])
    def book_history(book_id: str, limit: int = Query(100, ge=1, le=500), conn: sqlite3.Connection = Depends(db)):
        return {"items": out(inventory.history(conn, book_id=_book(conn, book_id)["id"], limit=limit))}

    @app.post(f"{v1}/books/{{book_id}}/merge", tags=["books"])
    def merge(book_id: str, body: MergeIn, conn: sqlite3.Connection = Depends(db)):
        keep = _book(conn, book_id)
        drop = _book(conn, body.drop_id)
        return out(catalog.merge_books(conn, keep["id"], drop["id"]))

    @app.get(f"{v1}/duplicates", tags=["books"])
    def duplicates(conn: sqlite3.Connection = Depends(db)):
        return {"items": out(catalog.duplicates(conn))}

    # -- search ----------------------------------------------------------------------------------
    @app.get(f"{v1}/search", tags=["search"])
    def search_books(
        q: str = "", author: str | None = None, subject: str | None = None, tag: str | None = None,
        location: str | None = None, collection: str | None = None, in_stock: bool = False,
        limit: int = Query(25, ge=1, le=100), cursor: str | None = None, conn: sqlite3.Connection = Depends(db),
    ):
        # Results are ranked by relevance, so the cursor is an opaque offset rather than a key.
        offset = _cursor(cursor)
        query = search.parse(q, author=author, subject=subject, tag=tag, location=location, collection=collection, in_stock=in_stock or None)
        query.limit, query.offset = limit, offset
        result = search.search(conn, query)
        more = offset + len(result["items"]) < result["total"] and not result["fuzzy"]
        return {**out(result), "next_cursor": str(offset + limit) if more else None}

    # -- scanning and review ---------------------------------------------------------------------
    def _observation(body: ScanIn, source: str) -> Observation:
        isbn = isbnlib.from_barcode(body.code) if body.code else None
        if body.code and not isbn:
            raise ApiError(422, "scan.not_an_isbn", f"{body.code!r} is not a valid ISBN or book barcode",
                           [{"field": "code", "message": "checksum or length is wrong"}])
        if not (isbn or body.title):
            raise ApiError(422, "request.invalid", "give a code (ISBN) or a title")
        return Observation(
            source=source, isbn=isbn, title=body.title, authors=body.authors, receive=body.receive,
            price_cents=_money(body.price, "price"), cost_cents=_money(body.cost, "cost"),
            condition=body.condition, location=body.location,
        )

    @app.post(f"{v1}/scans", status_code=201, tags=["scans"])
    def scan(body: ScanIn, conn: sqlite3.Connection = Depends(db)):
        return out(intake.ingest(conn, state.settings, state.lookup, _observation(body, "web")))

    @app.post(f"{v1}/scans/image", status_code=201, tags=["scans"])
    async def scan_image(
        image: UploadFile = File(...), receive: int = Form(0), price: str | None = Form(None),
        condition: str | None = Form(None), location: str | None = Form(None),
    ):
        from .scan.barcode import MAX_IMAGE_BYTES, ScanDependencyError, read_isbns

        if image.content_type not in ("image/jpeg", "image/png", "image/webp", "image/heic", "image/gif", "image/bmp", "image/tiff"):
            raise ApiError(415, "scan.unsupported_image", "upload a JPEG, PNG or WebP photo of the barcode")
        data = await image.read(MAX_IMAGE_BYTES + 1)
        if len(data) > MAX_IMAGE_BYTES:
            raise ApiError(413, "scan.image_too_large", "the image is larger than 15 MB")

        def decode() -> list[str]:
            try:
                return read_isbns(data)
            except ScanDependencyError as exc:
                raise ApiError(501, "scan.unavailable", str(exc)) from exc
            except Exception as exc:  # Pillow raises many types for a bad file
                raise ApiError(422, "scan.unreadable_image", f"could not read the image: {type(exc).__name__}") from exc

        def record(isbns: list[str]) -> list[dict[str, Any]]:
            results = []
            for code in isbns:
                body = ScanIn(code=code, receive=receive, price=price, condition=condition, location=location)
                results.append(intake.ingest(state.conn, state.settings, state.lookup, _observation(body, "image")))
            return results

        isbns = await run_in_threadpool(decode)  # decoding needs no database: it runs outside the lock
        async with state.lock:
            results = await run_in_threadpool(record, isbns)
        return {"isbns": isbns, "items": out(results)}

    @app.get(f"{v1}/scans", tags=["scans"])
    def list_scans(status: str | None = None, source: str | None = None, limit: int = Query(50, ge=1, le=200), cursor: str | None = None, conn: sqlite3.Connection = Depends(db)):
        return page(intake.list_scans(conn, status=status, source=source, after_id=_cursor(cursor), limit=limit), limit)

    def _scan_id(scan_id: str) -> int:
        if not scan_id.isdigit():
            raise ApiError(404, "resource.not_found", f"no scan {scan_id}")
        return int(scan_id)

    @app.post(f"{v1}/scans/accept-best", tags=["scans"])
    def accept_best(body: BulkAcceptIn, conn: sqlite3.Connection = Depends(db)):
        plan = intake.accept_best(conn, min_score=body.min_score, limit=body.limit, apply=body.apply)
        return {"applied": body.apply, "items": out(plan)}

    @app.get(f"{v1}/scans/{{scan_id}}", tags=["scans"])
    def get_scan(scan_id: str, conn: sqlite3.Connection = Depends(db)):
        return out(intake.get_scan(conn, _scan_id(scan_id)))

    @app.post(f"{v1}/scans/{{scan_id}}/accept", tags=["scans"])
    def accept_scan(scan_id: str, body: AcceptIn, conn: sqlite3.Connection = Depends(db)):
        manual = {k: v for k, v in {"title": body.title, "authors": body.authors, "isbn": isbnlib.normalize(body.isbn) if body.isbn else None}.items() if v}
        if body.isbn and not manual.get("isbn"):
            raise ApiError(422, "request.invalid", f"not a valid ISBN: {body.isbn}", [{"field": "isbn", "message": "checksum or length is wrong"}])
        return out(intake.accept(conn, _scan_id(scan_id), candidate=body.candidate, manual=manual or None, receive=body.receive))

    @app.post(f"{v1}/scans/{{scan_id}}/reject", tags=["scans"])
    def reject_scan(scan_id: str, body: NoteIn, conn: sqlite3.Connection = Depends(db)):
        return out(intake.reject(conn, _scan_id(scan_id), body.note))

    @app.post(f"{v1}/scans/{{scan_id}}/retry", tags=["scans"])
    def retry_scan(scan_id: str, conn: sqlite3.Connection = Depends(db)):
        return out(intake.retry(conn, state.settings, state.lookup, _scan_id(scan_id)))

    # -- copies ----------------------------------------------------------------------------------
    @app.get(f"{v1}/copies", tags=["inventory"])
    def list_copies(status: str | None = None, location: str | None = None, book_id: str | None = None,
                    limit: int = Query(100, ge=1, le=500), cursor: str | None = None, conn: sqlite3.Connection = Depends(db)):
        items = inventory.list_copies(conn, book_id=int(book_id) if book_id and book_id.isdigit() else None, status=status,
                                      location=location, after_id=_cursor(cursor), limit=limit)
        return page(items, limit)

    @app.get(f"{v1}/copies/{{ref}}", tags=["inventory"])
    def get_copy(ref: str, conn: sqlite3.Connection = Depends(db)):
        return out(inventory.get_copy(conn, ref))

    @app.patch(f"{v1}/copies/{{ref}}", tags=["inventory"])
    def patch_copy(ref: str, body: CopyPatch, conn: sqlite3.Connection = Depends(db)):
        fields = body.model_dump(exclude_unset=True)
        copy = inventory.get_copy(conn, ref)
        if "price" in fields:
            copy = inventory.set_price(conn, copy["id"], _money(fields["price"], "price"))
        if fields.get("condition"):
            copy = inventory.set_condition(conn, copy["id"], fields["condition"])
        if "location" in fields:
            copy = inventory.move(conn, copy["id"], fields["location"] or None)
        return out(copy)

    @app.post(f"{v1}/copies/{{ref}}/sell", tags=["inventory"])
    def sell(ref: str, body: SellIn, conn: sqlite3.Connection = Depends(db)):
        return out(inventory.sell(conn, ref, price_cents=_money(body.price, "price"), channel=body.channel))

    @app.post(f"{v1}/copies/{{ref}}/return", tags=["inventory"])
    def return_copy(ref: str, conn: sqlite3.Connection = Depends(db)):
        return out(inventory.return_sale(conn, ref))

    @app.post(f"{v1}/copies/{{ref}}/reserve", tags=["inventory"])
    def reserve(ref: str, body: NoteIn, conn: sqlite3.Connection = Depends(db)):
        return out(inventory.reserve(conn, ref, body.note))

    @app.post(f"{v1}/copies/{{ref}}/release", tags=["inventory"])
    def release(ref: str, conn: sqlite3.Connection = Depends(db)):
        return out(inventory.release(conn, ref))

    @app.post(f"{v1}/copies/{{ref}}/withdraw", tags=["inventory"])
    def withdraw(ref: str, body: WithdrawIn, conn: sqlite3.Connection = Depends(db)):
        return out(inventory.withdraw(conn, ref, body.reason))

    # -- organization ----------------------------------------------------------------------------
    @app.get(f"{v1}/locations", tags=["organize"])
    def locations(conn: sqlite3.Connection = Depends(db)):
        return {"items": out(organize.locations(conn))}

    @app.get(f"{v1}/tags", tags=["organize"])
    def tags(conn: sqlite3.Connection = Depends(db)):
        return {"items": organize.all_tags(conn)}

    @app.get(f"{v1}/collections", tags=["organize"])
    def collections(conn: sqlite3.Connection = Depends(db)):
        return {"items": out(organize.collections(conn))}

    @app.post(f"{v1}/collections", status_code=201, tags=["organize"])
    def create_collection(body: CollectionIn, conn: sqlite3.Connection = Depends(db)):
        return out(organize.create_collection(conn, body.name, body.description))

    @app.get(f"{v1}/collections/{{name}}", tags=["organize"])
    def get_collection(name: str, conn: sqlite3.Connection = Depends(db)):
        return out(organize.collection(conn, name))

    @app.post(f"{v1}/collections/{{name}}/books", tags=["organize"])
    def add_collection_books(name: str, body: CollectionBooksIn, conn: sqlite3.Connection = Depends(db)):
        ids = [int(_book(conn, b)["id"]) for b in body.book_ids]
        return out(organize.add_to_collection(conn, name, *ids))

    @app.get(f"{v1}/shelving-plan", tags=["organize"])
    def shelving_plan(root: str = "", all_copies: bool = False, conn: sqlite3.Connection = Depends(db)):
        return {"items": out(organize.shelving_plan(conn, root=root, only_unshelved=not all_copies))}

    @app.post(f"{v1}/shelving-plan/apply", tags=["organize"])
    def apply_shelving(root: str = "", all_copies: bool = False, conn: sqlite3.Connection = Depends(db)):
        plan = organize.shelving_plan(conn, root=root, only_unshelved=not all_copies)
        return {"moved": organize.apply_plan(conn, plan)}

    # -- analytics -------------------------------------------------------------------------------
    @app.get(f"{v1}/analytics/summary", tags=["analytics"])
    def a_summary(conn: sqlite3.Connection = Depends(db)):
        return analytics.summary(conn)

    @app.get(f"{v1}/analytics/breakdown", tags=["analytics"])
    def a_breakdown(by: str = "subject", limit: int = Query(25, ge=1, le=200), conn: sqlite3.Connection = Depends(db)):
        try:
            return {"by": by, "items": analytics.breakdown(conn, by, limit=limit)}
        except ValueError as exc:
            raise ApiError(422, "request.invalid", str(exc), [{"field": "by", "message": str(exc)}]) from exc

    @app.get(f"{v1}/analytics/sales", tags=["analytics"])
    def a_sales(period: str = "month", limit: int = Query(24, ge=1, le=366), conn: sqlite3.Connection = Depends(db)):
        try:
            return {"period": period, "items": analytics.sales_by_period(conn, period=period, limit=limit)}
        except ValueError as exc:
            raise ApiError(422, "request.invalid", str(exc), [{"field": "period", "message": str(exc)}]) from exc

    @app.get(f"{v1}/analytics/aging", tags=["analytics"])
    def a_aging(conn: sqlite3.Connection = Depends(db)):
        return {"items": analytics.aging(conn)}

    @app.get(f"{v1}/analytics/slow-movers", tags=["analytics"])
    def a_slow(days: int = Query(180, ge=1), limit: int = Query(25, ge=1, le=200), conn: sqlite3.Connection = Depends(db)):
        return {"items": out(analytics.slow_movers(conn, days=days, limit=limit))}

    @app.get(f"{v1}/analytics/top-sellers", tags=["analytics"])
    def a_top(days: int | None = Query(None, ge=1), limit: int = Query(10, ge=1, le=100), conn: sqlite3.Connection = Depends(db)):
        return {"items": out(analytics.top_sellers(conn, days=days, limit=limit))}

    @app.get(f"{v1}/analytics/sell-through", tags=["analytics"])
    def a_sell_through(limit: int = Query(25, ge=1, le=200), conn: sqlite3.Connection = Depends(db)):
        return {"items": analytics.sell_through(conn, limit=limit)}

    @app.get(f"{v1}/events", tags=["inventory"])
    def events(limit: int = Query(100, ge=1, le=500), conn: sqlite3.Connection = Depends(db)):
        return {"items": out(inventory.history(conn, limit=limit))}

    # -- exports (CSV, the one non-JSON surface: it is a file for a spreadsheet) ----------------
    @app.get(f"{v1}/exports/{{kind}}", tags=["exports"])
    def export(kind: str, conn: sqlite3.Connection = Depends(db)):
        if kind not in ("books.csv", "copies.csv"):
            raise ApiError(404, "resource.not_found", "exports are books.csv and copies.csv")
        buffer = io.StringIO()
        (transfer.export_books if kind == "books.csv" else transfer.export_copies)(conn, buffer)
        return StreamingResponse(iter([buffer.getvalue()]), media_type="text/csv; charset=utf-8",
                                 headers={"Content-Disposition": f'attachment; filename="{kind}"'})

    # -- the web app -----------------------------------------------------------------------------
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.get("/", include_in_schema=False)
    def index():
        return FileResponse(STATIC / "index.html", media_type="text/html; charset=utf-8")

    return app
