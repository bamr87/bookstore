"""The ``bookstore`` command line: every capability of the platform, scriptable."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Annotated, Any, Optional

import typer

from . import __version__, analytics, catalog, intake, inventory, organize, search, transfer
from . import isbn as isbnlib
from .catalog import CatalogError
from .config import Settings, load_settings
from .db import connect
from .enrich import Lookup
from .intake import IntakeError
from .inventory import InventoryError
from .logs import setup as setup_logging
from .models import Observation
from .money import fmt as fmt_money
from .money import parse as parse_money
from .organize import OrganizeError

app = typer.Typer(help="Scan, catalog, track, search, organize and analyze a stock of books.", no_args_is_help=True, add_completion=False,
                  invoke_without_command=True)
import_app = typer.Typer(help="Bring records in: spreadsheets, Document AI card scans, the 2023 legacy data.", no_args_is_help=True)
review_app = typer.Typer(help="The review queue: scans whose match was not certain.", no_args_is_help=True)
collection_app = typer.Typer(help="Hand-picked groups of books (a display table, a catalogue, a want list).", no_args_is_help=True)
report_app = typer.Typer(help="Analysis of the stock, the sales and the catalog.", no_args_is_help=True)
app.add_typer(import_app, name="import")
app.add_typer(review_app, name="review")
app.add_typer(collection_app, name="collection")
app.add_typer(report_app, name="report")

DbOption = Annotated[Optional[Path], typer.Option("--db", help="Database file (default: $BOOKSTORE_DB or ./bookstore.db).", envvar="BOOKSTORE_DB")]
JsonOption = Annotated[bool, typer.Option("--json", help="Print JSON instead of a table.")]


class Ctx:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._conn = None
        self._lookup = None

    @property
    def conn(self):
        if self._conn is None:
            self._conn = connect(self.settings.db_path)
        return self._conn

    @property
    def lookup(self) -> Lookup:
        if self._lookup is None:
            self._lookup = Lookup(self.conn, self.settings)
        return self._lookup


def _ctx(ctx: typer.Context) -> Ctx:
    return ctx.obj


@app.callback()
def main(
    ctx: typer.Context,
    db: DbOption = None,
    offline: Annotated[bool, typer.Option("--offline", help="Use only cached metadata; make no network requests.")] = False,
    version: Annotated[bool, typer.Option("--version", help="Show the version and exit.", is_eager=True)] = False,
):
    if version:
        typer.echo(f"bookstore {__version__}")
        raise typer.Exit()
    try:
        settings = load_settings().with_db(db)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    if offline:
        from dataclasses import replace

        settings = replace(settings, offline=True)
    setup_logging(settings.log_level, settings.log_format)
    ctx.obj = Ctx(settings)
    if ctx.invoked_subcommand is None:
        typer.echo(ctx.get_help())
        raise typer.Exit()


def fail(message: str) -> None:
    typer.secho(f"error: {message}", fg=typer.colors.RED, err=True)
    raise typer.Exit(1)


def emit(data: Any) -> None:
    typer.echo(json.dumps(data, indent=2, ensure_ascii=False, default=str))


def table(rows: list[dict[str, Any]], columns: list[tuple[str, str]], *, empty: str = "(nothing)") -> None:
    if not rows:
        typer.echo(empty)
        return
    cells = [[("" if r.get(k) is None else str(r.get(k))) for k, _ in columns] for r in rows]
    widths = [min(max(len(h), *(len(c[i]) for c in cells)), 60) for i, (_, h) in enumerate(columns)]
    typer.echo("  ".join(h.ljust(w) for (_, h), w in zip(columns, widths, strict=True)))
    typer.echo("  ".join("-" * w for w in widths))
    for row in cells:
        typer.echo("  ".join((c if len(c) <= w else c[: w - 1] + "…").ljust(w) for c, w in zip(row, widths, strict=True)))


def money(value: Optional[str], what: str) -> Optional[int]:
    try:
        return parse_money(value)
    except ValueError as exc:
        fail(f"{what}: {exc}")
        return None


def _errors(func):
    """Turn the platform's own errors into a one-line message and exit code 1."""
    import functools

    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        try:
            return func(*args, **kwargs)
        except (CatalogError, InventoryError, IntakeError, OrganizeError) as exc:
            fail(str(exc))

    return wrapper


def show_scan(scan: dict[str, Any], conn=None) -> None:
    parsed = scan["parsed"]
    what = parsed.get("isbn") or " / ".join(x for x in (parsed.get("title"), ", ".join(parsed.get("authors", []))) if x)
    status = scan["status"]
    colour = {"accepted": typer.colors.GREEN, "review": typer.colors.YELLOW, "rejected": typer.colors.RED}.get(status)
    typer.secho(f"scan {scan['id']} [{status}] {what}", fg=colour)
    if scan.get("book_id"):
        book = catalog.get_book(conn, scan["book_id"]) if conn is not None else None
        typer.echo(f"  -> book {scan['book_id']}" + (f": {book['title']} — {', '.join(book['authors'])} · in stock {book['stock']['in_stock']}" if book else ""))
    if scan.get("note") and status != "accepted":
        typer.echo(f"  {scan['note']}")
    if status == "review":
        for i, cand in enumerate(scan.get("candidates") or []):
            authors = ", ".join(cand.get("authors") or [])
            extra = " · ".join(str(x) for x in (cand.get("year"), cand.get("isbn13") or cand.get("work_key")) if x)
            typer.echo(f"  [{i}] {cand['score']:.2f}  {cand['title']} — {authors}  ({extra})")


# -- setup -----------------------------------------------------------------------------------------
@app.command()
def init(ctx: typer.Context):
    """Create (or upgrade) the database."""
    c = _ctx(ctx)
    from .db import version

    typer.echo(f"{c.settings.db_path}: schema version {version(c.conn)}")


@app.command()
def serve(
    ctx: typer.Context,
    host: Annotated[str, typer.Option(help="Interface to listen on.")] = "127.0.0.1",
    port: Annotated[int, typer.Option(help="Port.", envvar="PORT")] = 8040,
):
    """Run the web app and the API (http://127.0.0.1:8040)."""
    import uvicorn

    from .api import create_app

    typer.echo(f"bookstore {__version__} on http://{host}:{port}  (database: {_ctx(ctx).settings.db_path})")
    uvicorn.run(create_app(_ctx(ctx).settings), host=host, port=port, log_level="warning")


# -- cataloging ------------------------------------------------------------------------------------
@app.command()
@_errors
def add(
    ctx: typer.Context,
    isbn: Annotated[Optional[str], typer.Argument(help="ISBN-10 or ISBN-13. Looked up online unless --offline.")] = None,
    title: Annotated[Optional[str], typer.Option(help="Title, when there is no ISBN (or to override).")] = None,
    author: Annotated[Optional[list[str]], typer.Option("--author", "-a", help="Author; repeat for several.")] = None,
    receive: Annotated[int, typer.Option(help="Copies to put into stock.")] = 0,
    price: Annotated[Optional[str], typer.Option(help="Ticket price, e.g. 3.50.")] = None,
    cost: Annotated[Optional[str], typer.Option(help="What a copy cost the shop.")] = None,
    condition: Annotated[str, typer.Option(help="new, fine, very_good, good, fair or poor.")] = "good",
    location: Annotated[Optional[str], typer.Option(help="Shelf path, e.g. Fiction/British.")] = None,
    as_json: JsonOption = False,
):
    """Catalog one book by ISBN (looked up) or by title and author."""
    c = _ctx(ctx)
    isbn13 = isbnlib.normalize(isbn) if isbn else None
    if isbn and not isbn13:
        fail(f"not a valid ISBN: {isbn}")
    if not (isbn13 or title):
        fail("give an ISBN or --title")
    obs = Observation(source="cli", isbn=isbn13, title=title, authors=author or [], receive=receive,
                      price_cents=money(price, "price"), cost_cents=money(cost, "cost"), condition=condition, location=location)
    scan = intake.ingest(c.conn, c.settings, c.lookup, obs)
    if scan["status"] == "review" and isbn13 and not scan["candidates"] and title:
        scan = intake.accept(c.conn, scan["id"])
    if as_json:
        emit(scan)
    else:
        show_scan(scan, c.conn)
        if scan["status"] == "review":
            typer.echo(f"  choose: bookstore review accept {scan['id']} --candidate N   (or --title/--author to catalog as typed)")


@app.command()
@_errors
def scan(
    ctx: typer.Context,
    images: Annotated[Optional[list[Path]], typer.Argument(help="Photos of barcodes. Without any, read ISBNs typed or sent by a barcode scanner.")] = None,
    receive: Annotated[int, typer.Option(help="Copies to put into stock per scan (0 = catalog only).")] = 0,
    price: Annotated[Optional[str], typer.Option(help="Ticket price for received copies.")] = None,
    condition: Annotated[str, typer.Option(help="Condition of received copies.")] = "good",
    location: Annotated[Optional[str], typer.Option(help="Shelf for received copies.")] = None,
):
    """Scan books: barcode photos, or a USB/Bluetooth scanner (it types the ISBN and Enter)."""
    c = _ctx(ctx)
    price_cents = money(price, "price")

    def handle(code: str, source: str) -> None:
        isbn13 = isbnlib.from_barcode(code)
        if not isbn13:
            typer.secho(f"  {code!r} is not an ISBN (check digit or length is wrong)", fg=typer.colors.RED)
            return
        obs = Observation(source=source, isbn=isbn13, receive=receive, price_cents=price_cents, condition=condition, location=location)
        result = intake.ingest(c.conn, c.settings, c.lookup, obs)
        show_scan(result, c.conn)

    if images:
        from .scan.barcode import ScanDependencyError, read_isbns

        for image in images:
            try:
                found = read_isbns(image)
            except ScanDependencyError as exc:
                fail(str(exc))
            except (OSError, ValueError) as exc:
                typer.secho(f"{image}: {exc}", fg=typer.colors.RED)
                continue
            typer.echo(f"{image}: {len(found)} ISBN barcode(s)")
            for code in found:
                handle(code, "image")
        return
    interactive = sys.stdin.isatty()
    if interactive:
        typer.echo("Scan or type ISBNs; an empty line ends.")
    for line in sys.stdin:
        code = line.strip()
        if not code:
            if interactive:
                break
            continue
        handle(code, "wedge")


@app.command()
@_errors
def show(ctx: typer.Context, book_id: int, as_json: JsonOption = False):
    """Everything about one book: details, copies, history."""
    c = _ctx(ctx)
    book = catalog.get_book(c.conn, book_id)
    if book is None:
        fail(f"no book {book_id}")
    book["copies"] = inventory.list_copies(c.conn, book_id=book_id, limit=500)
    if as_json:
        emit(book)
        return
    typer.secho(book["title"] + (f": {book['subtitle']}" if book["subtitle"] else ""), bold=True)
    for label, value in (
        ("by", ", ".join(book["authors"])), ("isbn", book["isbn13"]), ("published", " ".join(str(x) for x in (book["publisher"], book["published_year"]) if x)),
        ("binding", book["binding"]), ("pages", book["pages"]), ("subjects", "; ".join(book["subjects"][:8])), ("tags", ", ".join(book["tags"])),
        ("collections", ", ".join(book["collections"])), ("source", f"{book['source']}{' (verified)' if book['verified'] else ' (unverified)'}"),
    ):
        if value:
            typer.echo(f"  {label:<12}{value}")
    table([{**cp, "price": fmt_money(cp["price_cents"], c.settings.currency)} for cp in book["copies"]],
          [("sku", "SKU"), ("status", "STATUS"), ("condition", "CONDITION"), ("price", "PRICE"), ("location", "LOCATION")], empty="  no copies")


@app.command()
@_errors
def edit(
    ctx: typer.Context,
    book_id: int,
    title: Annotated[Optional[str], typer.Option()] = None,
    author: Annotated[Optional[list[str]], typer.Option("--author", "-a", help="Replaces the authors; repeat for several.")] = None,
    isbn: Annotated[Optional[str], typer.Option()] = None,
    publisher: Annotated[Optional[str], typer.Option()] = None,
    year: Annotated[Optional[int], typer.Option()] = None,
    binding: Annotated[Optional[str], typer.Option()] = None,
    subject: Annotated[Optional[list[str]], typer.Option("--subject", help="Replaces the subjects; repeat for several.")] = None,
    verified: Annotated[Optional[bool], typer.Option("--verified/--unverified")] = None,
):
    """Correct a catalog entry."""
    fields = {k: v for k, v in {"title": title, "authors": author, "isbn13": isbn, "publisher": publisher, "published_year": year,
                                "binding": binding, "subjects": subject, "verified": verified}.items() if v is not None}
    if not fields:
        fail("nothing to change")
    book = catalog.update_book(_ctx(ctx).conn, book_id, **fields)
    typer.echo(f"book {book_id} updated: {book['title']}")


# -- intake: imports and review --------------------------------------------------------------------
def _record_all(c: Ctx, items, label: str) -> dict[str, int]:
    tally = {"new": 0, "known": 0, "errors": 0}
    for where, obs in items:
        if isinstance(obs, Exception):
            tally["errors"] += 1
            typer.secho(f"  {label} {where}: {obs}", fg=typer.colors.RED, err=True)
            continue
        try:
            _, created = intake.record(c.conn, obs)
        except IntakeError as exc:
            tally["errors"] += 1
            typer.secho(f"  {label} {where}: {exc}", fg=typer.colors.RED, err=True)
            continue
        tally["new" if created else "known"] += 1
    return tally


def _after_import(c: Ctx, tally: dict[str, int], process: bool) -> None:
    typer.echo(f"recorded {tally['new']} new scan(s); {tally['known']} already known; {tally['errors']} error(s)")
    if process and tally["new"]:
        run_matching(c, limit=None)
    elif tally["new"]:
        typer.echo("match them with: bookstore process")


@import_app.command("csv")
@_errors
def import_csv(
    ctx: typer.Context,
    path: Path,
    map_: Annotated[Optional[list[str]], typer.Option("--map", help="COLUMN=field, e.g. 'Book Name=title'. Fields: isbn title authors publisher year binding price cost quantity condition location section notes ref.")] = None,
    receive: Annotated[bool, typer.Option(help="Put each row's quantity (default 1) into stock when its scan is accepted.")] = False,
    process: Annotated[bool, typer.Option(help="Match the new records now.")] = False,
):
    """A spreadsheet of books (ISBN and/or title, author, price, quantity …)."""
    c = _ctx(ctx)
    mapping = dict(m.split("=", 1) for m in map_ or [] if "=" in m)
    rows = transfer.rows_to_observations(transfer.read_csv(path), source="csv", ref_prefix=path.name, mapping=mapping, receive=receive)
    _after_import(c, _record_all(c, rows, "row"), process)


@import_app.command("docai")
@_errors
def import_docai(
    ctx: typer.Context,
    folder: Path,
    receive: Annotated[bool, typer.Option(help="Put each card's quantity into stock (at its price) when accepted.")] = False,
    process: Annotated[bool, typer.Option(help="Match the new records now.")] = False,
):
    """A folder of Google Document AI JSON files (one per scanned inventory card)."""
    from .scan.docai import iter_folder

    c = _ctx(ctx)
    _after_import(c, _record_all(c, ((p.name, o) for p, o in iter_folder(folder, receive=receive)), "file"), process)


@import_app.command("legacy")
@_errors
def import_legacy(
    ctx: typer.Context,
    path: Annotated[Path, typer.Argument(help="The 2023 verified_output.csv.")] = Path("legacy/verified_output.csv"),
    process: Annotated[bool, typer.Option(help="Match the new records now (3,500 rows: about an hour at the polite request rate).")] = False,
):
    """The 2023 pipeline's output: every row re-matched, its old ISBN treated as a hint only."""
    c = _ctx(ctx)
    _after_import(c, _record_all(c, transfer.legacy_observations(path), "row"), process)


def run_matching(c: Ctx, *, limit: Optional[int], include_review: bool = False) -> dict[str, int]:
    def progress(scan: dict[str, Any]) -> None:
        mark = {"accepted": "+", "review": "?", "pending": "…"}.get(scan["status"], " ")
        what = scan["parsed"].get("isbn") or scan["parsed"].get("title") or ", ".join(scan["parsed"].get("authors", []))
        typer.echo(f" {mark} scan {scan['id']}: {what}" + (f"  ({scan['confidence']:.2f})" if scan.get("confidence") is not None else ""))

    tally = intake.process_pending(c.conn, c.settings, c.lookup, limit=limit, include_review=include_review, progress=progress)
    typer.echo(f"processed {tally['processed']}: {tally.get('accepted', 0)} accepted, {tally.get('review', 0)} to review, {tally.get('pending', 0)} still pending"
               + (f" · {c.lookup.requests} request(s), {c.lookup.cache_hits} cached" if tally["processed"] else ""))
    return tally


@app.command()
@_errors
def process(
    ctx: typer.Context,
    limit: Annotated[Optional[int], typer.Option(help="Stop after this many scans.")] = None,
    again: Annotated[bool, typer.Option("--again", help="Also re-match scans already waiting in review.")] = False,
    refresh: Annotated[bool, typer.Option("--refresh", help="Ask the providers again instead of using cached answers.")] = False,
):
    """Match pending scans against Open Library (and Google Books, with a key)."""
    c = _ctx(ctx)
    if refresh:
        with c.lookup.refreshing():
            run_matching(c, limit=limit, include_review=again)
    else:
        run_matching(c, limit=limit, include_review=again)


@review_app.command("list")
@_errors
def review_list(ctx: typer.Context, status: Annotated[str, typer.Option(help="review, pending, accepted or rejected.")] = "review",
                limit: int = 50, as_json: JsonOption = False):
    """Scans waiting for a decision."""
    c = _ctx(ctx)
    scans = intake.list_scans(c.conn, status=status, limit=limit)
    if as_json:
        emit(scans)
        return
    rows = []
    for s in scans:
        best = (s["candidates"] or [{}])[0]
        rows.append({"id": s["id"], "source": s["source"], "seen": s["parsed"].get("isbn") or " / ".join(x for x in (s["parsed"].get("title"), ", ".join(s["parsed"].get("authors", []))) if x),
                     "best": f"{best.get('title', '')} — {', '.join(best.get('authors') or [])}" if best else "", "score": f"{s['confidence']:.2f}" if s["confidence"] is not None else ""})
    table(rows, [("id", "SCAN"), ("source", "SOURCE"), ("seen", "SCANNED"), ("best", "BEST MATCH"), ("score", "SCORE")])
    counts = intake.counts(c.conn)
    typer.echo(f"\n{counts['review']} in review · {counts['pending']} pending · {counts['accepted']} accepted · {counts['rejected']} rejected")


@review_app.command("show")
@_errors
def review_show(ctx: typer.Context, scan_id: int, as_json: JsonOption = False):
    """One scan: what it saw, the raw record, and its ranked candidates."""
    c = _ctx(ctx)
    scan_ = intake.get_scan(c.conn, scan_id)
    if as_json:
        emit(scan_)
        return
    show_scan(scan_, c.conn)
    for key, value in scan_["parsed"].items():
        typer.echo(f"    {key}: {value}")
    if scan_["raw"] and scan_["raw"].get("text"):
        typer.echo("    card text: " + " / ".join(scan_["raw"]["text"].splitlines()))


@review_app.command("accept")
@_errors
def review_accept(
    ctx: typer.Context,
    scan_id: int,
    candidate: Annotated[Optional[int], typer.Option("--candidate", "-c", help="Which candidate (from `review show`).")] = None,
    title: Annotated[Optional[str], typer.Option(help="Catalog as this title instead of a candidate.")] = None,
    author: Annotated[Optional[list[str]], typer.Option("--author", "-a")] = None,
    isbn: Annotated[Optional[str], typer.Option()] = None,
    receive: Annotated[Optional[int], typer.Option(help="Copies to put into stock (default: what the scan asked for).")] = None,
):
    """Accept a scan into the catalog."""
    c = _ctx(ctx)
    manual = {k: v for k, v in {"title": title, "authors": author, "isbn": isbnlib.normalize(isbn) if isbn else None}.items() if v}
    if isbn and not manual.get("isbn"):
        fail(f"not a valid ISBN: {isbn}")
    result = intake.accept(c.conn, scan_id, candidate=candidate, manual=manual or None, receive=receive)
    typer.echo(f"scan {scan_id} accepted -> book {result['book_id']}")


@review_app.command("bulk")
@_errors
def review_bulk(
    ctx: typer.Context,
    min_score: Annotated[float, typer.Option("--min", help="Accept the best candidate of every scan scoring at least this.")] = 0.75,
    limit: Annotated[Optional[int], typer.Option()] = None,
    apply: Annotated[bool, typer.Option("--apply", help="Accept them (default: only show the plan).")] = False,
):
    """Accept the best candidate of every scan above a score — check the plan first."""
    c = _ctx(ctx)
    plan = intake.accept_best(c.conn, min_score=min_score, limit=limit, apply=apply)
    table([{**p, "authors": ", ".join(p["authors"]), "score": f"{p['score']:.2f}"} for p in plan],
          [("scan_id", "SCAN"), ("scanned", "SCANNED"), ("title", "WILL BE"), ("authors", "BY"), ("score", "SCORE")], empty="nothing at that score")
    typer.echo(f"\naccepted {len(plan)} scan(s)" if apply else f"\n{len(plan)} scan(s) would be accepted; run again with --apply")


@review_app.command("reject")
@_errors
def review_reject(ctx: typer.Context, scan_id: int, note: Annotated[Optional[str], typer.Option()] = None):
    """Set a scan aside (a misread, a duplicate card, not a book)."""
    intake.reject(_ctx(ctx).conn, scan_id, note)
    typer.echo(f"scan {scan_id} rejected")


@review_app.command("retry")
@_errors
def review_retry(ctx: typer.Context, scan_id: int):
    """Match a scan again (after correcting a provider setting, or when it failed offline)."""
    c = _ctx(ctx)
    show_scan(intake.retry(c.conn, c.settings, c.lookup, scan_id), c.conn)


# -- search ----------------------------------------------------------------------------------------
@app.command("search")
@_errors
def search_cmd(
    ctx: typer.Context,
    query: Annotated[list[str], typer.Argument(help='Words, or prefixes: author: subject: tag: isbn: in: year:1900-1950 status:in_stock')],
    in_stock: Annotated[bool, typer.Option("--in-stock", help="Only books with a copy in stock.")] = False,
    limit: int = 25,
    as_json: JsonOption = False,
):
    """Find books in the catalog (typos forgiven)."""
    c = _ctx(ctx)
    q = search.parse(" ".join(query), in_stock=in_stock or None)
    q.limit = limit
    result = search.search(c.conn, q)
    if as_json:
        emit(result)
        return
    rows = [{**i, "authors": ", ".join(i["authors"]), "price": fmt_money(i["price_from"], c.settings.currency) if i["price_from"] is not None else "",
             "where": ", ".join(i["locations"])} for i in result["items"]]
    table(rows, [("id", "ID"), ("title", "TITLE"), ("authors", "AUTHORS"), ("published_year", "YEAR"), ("in_stock", "STOCK"), ("price", "FROM"), ("where", "SHELF")],
          empty="no matches")
    typer.echo(f"\n{result['total']} match(es)" + (" (closest spellings — nothing matched exactly)" if result["fuzzy"] else ""))


# -- stock -----------------------------------------------------------------------------------------
@app.command()
@_errors
def receive(
    ctx: typer.Context,
    book_id: int,
    quantity: Annotated[int, typer.Option("--qty", "-n")] = 1,
    price: Annotated[Optional[str], typer.Option()] = None,
    cost: Annotated[Optional[str], typer.Option()] = None,
    condition: Annotated[str, typer.Option()] = "good",
    location: Annotated[Optional[str], typer.Option()] = None,
    notes: Annotated[Optional[str], typer.Option()] = None,
):
    """Put copies of a catalogued book into stock."""
    copies = inventory.receive(_ctx(ctx).conn, book_id, quantity=quantity, condition=condition, price_cents=money(price, "price"),
                               cost_cents=money(cost, "cost"), location=location, notes=notes)
    typer.echo("received " + ", ".join(cp["sku"] for cp in copies))


@app.command()
@_errors
def copies(
    ctx: typer.Context,
    status: Annotated[Optional[str], typer.Option(help="in_stock, reserved, sold or withdrawn.")] = None,
    location: Annotated[Optional[str], typer.Option()] = None,
    book: Annotated[Optional[int], typer.Option()] = None,
    limit: int = 100,
    as_json: JsonOption = False,
):
    """List copies."""
    c = _ctx(ctx)
    items = inventory.list_copies(c.conn, book_id=book, status=status, location=location, limit=limit)
    if as_json:
        emit(items)
        return
    table([{**i, "price": fmt_money(i["price_cents"], c.settings.currency)} for i in items],
          [("sku", "SKU"), ("title", "TITLE"), ("status", "STATUS"), ("condition", "CONDITION"), ("price", "PRICE"), ("location", "LOCATION")])


@app.command()
@_errors
def sell(ctx: typer.Context, sku: str, price: Annotated[Optional[str], typer.Option(help="Sale price (default: the ticket price).")] = None,
         channel: Annotated[str, typer.Option(help="store, online, fair …")] = "store"):
    """Record a sale."""
    c = _ctx(ctx)
    copy = inventory.sell(c.conn, sku, price_cents=money(price, "price"), channel=channel)
    sale = c.conn.execute("SELECT price_cents FROM sales WHERE copy_id = ? ORDER BY id DESC LIMIT 1", (copy["id"],)).fetchone()
    typer.echo(f"sold {copy['sku']} ({copy['title']}) for {fmt_money(sale['price_cents'], c.settings.currency)}")


@app.command("return")
@_errors
def return_cmd(ctx: typer.Context, sku: str):
    """Take a sold copy back into stock."""
    copy = inventory.return_sale(_ctx(ctx).conn, sku)
    typer.echo(f"{copy['sku']} is back in stock")


@app.command()
@_errors
def move(ctx: typer.Context, sku: str, location: str):
    """Shelve a copy somewhere (a path such as Fiction/British/A-F)."""
    copy = inventory.move(_ctx(ctx).conn, sku, location)
    typer.echo(f"{copy['sku']} -> {copy['location']}")


@app.command()
@_errors
def price(ctx: typer.Context, sku: str, amount: str):
    """Reprice a copy."""
    c = _ctx(ctx)
    copy = inventory.set_price(c.conn, sku, money(amount, "price"))
    typer.echo(f"{copy['sku']} now {fmt_money(copy['price_cents'], c.settings.currency)}")


@app.command()
@_errors
def withdraw(ctx: typer.Context, sku: str, reason: Annotated[str, typer.Option(help="damaged, lost, donated …")]):
    """Take a copy out of stock for good."""
    copy = inventory.withdraw(_ctx(ctx).conn, sku, reason)
    typer.echo(f"{copy['sku']} withdrawn: {reason}")


@app.command()
@_errors
def history(ctx: typer.Context, book: Annotated[Optional[int], typer.Option()] = None, sku: Annotated[Optional[str], typer.Option()] = None,
            limit: int = 50, as_json: JsonOption = False):
    """The audit trail: every receipt, move, price change, sale and edit."""
    events = inventory.history(_ctx(ctx).conn, book_id=book, copy=sku, limit=limit)
    if as_json:
        emit(events)
        return
    table([{**e, "detail": ", ".join(f"{k}={v}" for k, v in e["detail"].items())} for e in events],
          [("at", "WHEN"), ("kind", "EVENT"), ("book_id", "BOOK"), ("detail", "DETAIL")])


# -- organization ----------------------------------------------------------------------------------
@app.command()
@_errors
def tag(ctx: typer.Context, book_id: int, tags: list[str], remove: Annotated[bool, typer.Option("--remove", help="Remove these tags instead.")] = False):
    """Tag a book (signed, first-edition, staff-pick …)."""
    c = _ctx(ctx)
    result = organize.untag(c.conn, book_id, *tags) if remove else organize.tag(c.conn, book_id, *tags)
    typer.echo(f"book {book_id}: {', '.join(result) or '(no tags)'}")


@app.command()
@_errors
def locations(ctx: typer.Context, as_json: JsonOption = False):
    """The shelf tree with in-stock counts."""
    items = organize.locations(_ctx(ctx).conn)
    if as_json:
        emit(items)
        return
    for loc in items:
        typer.echo(f"{'  ' * loc['depth']}{loc['name']}  ({loc['in_stock']})")
    if not items:
        typer.echo("(no locations yet: `bookstore move SKU Fiction/British` creates them)")


@app.command()
@_errors
def shelve(ctx: typer.Context, apply: Annotated[bool, typer.Option("--apply", help="Move the copies (default: only show the plan).")] = False,
           root: Annotated[str, typer.Option(help="Put sections under this path, e.g. Main Floor.")] = "",
           all_copies: Annotated[bool, typer.Option("--all", help="Re-shelve shelved copies too.")] = False):
    """Suggest (or apply) a section for each unshelved copy from its subjects."""
    c = _ctx(ctx)
    plan = organize.shelving_plan(c.conn, root=root, only_unshelved=not all_copies)
    table(plan, [("sku", "SKU"), ("title", "TITLE"), ("from", "FROM"), ("to", "TO")], empty="nothing to shelve")
    if apply and plan:
        typer.echo(f"moved {organize.apply_plan(c.conn, plan)} copies")
    elif plan:
        typer.echo("\nrun again with --apply to move them")


@collection_app.command("create")
@_errors
def collection_create(ctx: typer.Context, name: str, description: Annotated[Optional[str], typer.Option()] = None):
    organize.create_collection(_ctx(ctx).conn, name, description)
    typer.echo(f"collection {name!r} ready")


@collection_app.command("add")
@_errors
def collection_add(ctx: typer.Context, name: str, book_ids: list[int]):
    coll = organize.add_to_collection(_ctx(ctx).conn, name, *book_ids)
    typer.echo(f"{name}: {len(coll['books'])} book(s)")


@collection_app.command("remove")
@_errors
def collection_remove(ctx: typer.Context, name: str, book_ids: list[int]):
    coll = organize.remove_from_collection(_ctx(ctx).conn, name, *book_ids)
    typer.echo(f"{name}: {len(coll['books'])} book(s)")


@collection_app.command("show")
@_errors
def collection_show(ctx: typer.Context, name: Annotated[Optional[str], typer.Argument()] = None):
    c = _ctx(ctx)
    if name is None:
        table(organize.collections(c.conn), [("name", "COLLECTION"), ("books", "BOOKS"), ("description", "DESCRIPTION")], empty="no collections")
        return
    coll = organize.collection(c.conn, name)
    typer.secho(coll["name"], bold=True)
    table(coll["books"], [("id", "ID"), ("title", "TITLE")], empty="  (empty)")


@app.command()
@_errors
def dupes(ctx: typer.Context, merge: Annotated[Optional[tuple[int, int]], typer.Option(help="KEEP DROP: fold the second book into the first.")] = None):
    """Find probable duplicate books, and merge them."""
    c = _ctx(ctx)
    if merge:
        book = catalog.merge_books(c.conn, merge[0], merge[1])
        typer.echo(f"merged {merge[1]} into {merge[0]}: {book['title']}")
        return
    groups = catalog.duplicates(c.conn)
    for group in groups:
        typer.echo(" = ".join(f"[{b['id']}] {b['title']} ({', '.join(b['authors'])}; {b['isbn13'] or 'no isbn'}; {b['stock']['in_stock']} in stock)" for b in group))
    typer.echo(f"{len(groups)} group(s)" + (" — merge with: bookstore dupes --merge KEEP DROP" if groups else ""))


# -- reports and exports ---------------------------------------------------------------------------
@report_app.command("summary")
@_errors
def report_summary(ctx: typer.Context, as_json: JsonOption = False):
    """Stock, value, sales, intake and catalog quality at a glance."""
    c = _ctx(ctx)
    s = analytics.summary(c.conn)
    if as_json:
        emit(s)
        return
    m = lambda v: fmt_money(v, c.settings.currency)  # noqa: E731
    cp, sv, sa, sc, q = s["copies"], s["stock_value"], s["sales"], s["scans"], s["quality"]
    typer.echo(f"catalog   {s['books']} books by {s['authors']} authors")
    typer.echo(f"stock     {cp['in_stock']} in stock · {cp['reserved']} reserved · {cp['sold']} sold · {cp['withdrawn']} withdrawn")
    typer.echo(f"value     {m(sv['retail_cents'])} retail · {m(sv['cost_cents'])} cost · {sv['unpriced_copies']} unpriced"
               + (f" · avg {s['average_days_in_stock']} days on the shelf" if s["average_days_in_stock"] is not None else ""))
    typer.echo(f"sales     {sa['units']} units · {m(sa['revenue_cents'])} revenue · {m(sa['margin_cents'])} margin on {sa['units_with_cost']} costed")
    typer.echo(f"intake    {sc['pending']} pending · {sc['review']} in review · {sc['accepted']} accepted · {sc['rejected']} rejected")
    typer.echo("quality   " + " · ".join(f"{v} {k.replace('_', ' ')}" for k, v in q.items()))


@report_app.command("by")
@_errors
def report_by(ctx: typer.Context, dimension: Annotated[str, typer.Argument(help=", ".join(analytics.BREAKDOWNS))], limit: int = 25, as_json: JsonOption = False):
    """Titles, stock, value and sales grouped by subject, author, location …"""
    c = _ctx(ctx)
    try:
        rows = analytics.breakdown(c.conn, dimension, limit=limit)
    except ValueError as exc:
        fail(str(exc))
    if as_json:
        emit(rows)
        return
    table([{**r, "value": fmt_money(r["retail_cents"], c.settings.currency)} for r in rows],
          [("key", dimension.upper()), ("titles", "TITLES"), ("in_stock", "IN STOCK"), ("value", "VALUE"), ("sold", "SOLD")])


@report_app.command("sales")
@_errors
def report_sales(ctx: typer.Context, period: Annotated[str, typer.Option(help="day, week, month or year.")] = "month", as_json: JsonOption = False):
    """Units, revenue and margin per period."""
    c = _ctx(ctx)
    rows = analytics.sales_by_period(c.conn, period=period)
    if as_json:
        emit(rows)
        return
    table([{**r, "revenue": fmt_money(r["revenue_cents"], c.settings.currency), "margin": fmt_money(r["margin_cents"], c.settings.currency)} for r in rows],
          [("period", period.upper()), ("units", "UNITS"), ("revenue", "REVENUE"), ("margin", "MARGIN")], empty="no sales yet")


@report_app.command("aging")
@_errors
def report_aging(ctx: typer.Context, slow: Annotated[Optional[int], typer.Option(help="List copies older than this many days.")] = None, as_json: JsonOption = False):
    """How long stock has been on the shelf (and, with --slow, which copies)."""
    c = _ctx(ctx)
    rows = analytics.slow_movers(c.conn, days=slow) if slow else analytics.aging(c.conn)
    if as_json:
        emit(rows)
        return
    if slow:
        table(rows, [("sku", "SKU"), ("title", "TITLE"), ("days", "DAYS"), ("location", "LOCATION")], empty="nothing that old")
    else:
        table([{**r, "value": fmt_money(r["retail_cents"], c.settings.currency)} for r in rows], [("bucket", "AGE"), ("copies", "COPIES"), ("value", "VALUE")])


@app.command()
@_errors
def export(ctx: typer.Context, kind: Annotated[str, typer.Argument(help="books or copies")],
           out: Annotated[Optional[Path], typer.Option("--out", "-o", help="File to write (default: standard output).")] = None,
           status: Annotated[Optional[str], typer.Option(help="copies only: one status.")] = None):
    """Export the catalog or the copies as CSV."""
    c = _ctx(ctx)
    if kind not in ("books", "copies"):
        fail("export books or copies")
    handle = open(out, "w", newline="", encoding="utf-8") if out else sys.stdout
    try:
        count = transfer.export_books(c.conn, handle) if kind == "books" else transfer.export_copies(c.conn, handle, status=status)
    finally:
        if out:
            handle.close()
    if out:
        typer.echo(f"wrote {count} {kind} to {out}")


@app.command()
@_errors
def reindex(ctx: typer.Context):
    """Rebuild the full-text search index."""
    typer.echo(f"indexed {catalog.reindex_all(_ctx(ctx).conn)} books")


if __name__ == "__main__":  # pragma: no cover
    app()
