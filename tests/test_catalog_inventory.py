import pytest

from bookstore import analytics, catalog, inventory, organize, search
from bookstore.catalog import CatalogError
from bookstore.inventory import InventoryError


@pytest.fixture
def shop(conn):
    emma = catalog.add_book(conn, title="Emma", authors=["Austen, Jane"], isbn="0141439580", published_year=1815, subjects=["Fiction", "Love stories"])
    waves = catalog.add_book(conn, title="The Waves", authors=["Virginia Woolf"], published_year=1931, subjects=["Fiction", "Modernism"], publisher="Hogarth Press")
    eliot = catalog.add_book(conn, title="Selected Essays", authors=["T. S. Eliot"], published_year=1932, subjects=["Literature, criticism", "History and criticism"])
    return {"emma": emma, "waves": waves, "eliot": eliot}


def test_add_and_reject_duplicates(conn, shop):
    book = catalog.get_book(conn, shop["emma"])
    assert book["isbn13"] == "9780141439587" and book["isbn10"] == "0141439580" and book["authors"] == ["Jane Austen"]
    with pytest.raises(CatalogError):
        catalog.add_book(conn, title="Emma again", isbn="9780141439587")
    with pytest.raises(CatalogError):
        catalog.add_book(conn, title="Bad", isbn="123")
    with pytest.raises(CatalogError):
        catalog.add_book(conn, title="   ")


def test_update_and_delete(conn, shop):
    book = catalog.update_book(conn, shop["waves"], title="THE WAVES", authors=["Woolf, Virginia"], isbn13="9780156949606")
    assert book["title"] == "The Waves" and book["sort_title"] == "waves" and book["isbn10"] == "0156949601"
    with pytest.raises(CatalogError):
        catalog.update_book(conn, shop["emma"], isbn13="9780156949606")
    with pytest.raises(CatalogError):
        catalog.update_book(conn, shop["emma"], nonsense=1)
    inventory.receive(conn, shop["eliot"])
    with pytest.raises(CatalogError):
        catalog.delete_book(conn, shop["eliot"])
    catalog.delete_book(conn, shop["waves"])
    assert catalog.get_book(conn, shop["waves"]) is None and search.search(conn, "waves")["total"] == 0


def test_copy_lifecycle_and_audit_trail(conn, shop):
    copies = inventory.receive(conn, shop["emma"], quantity=2, price_cents=450, cost_cents=100, condition="Very Good", location="Fiction / British")
    a, b = (c["sku"] for c in copies)
    assert a == f"{shop['emma']:06d}-01" and copies[0]["condition"] == "very_good" and copies[0]["location"] == "Fiction/British"
    inventory.move(conn, a, "Front Table")
    inventory.set_price(conn, a, 500)
    inventory.reserve(conn, a, "for Ms. Bennet")
    with pytest.raises(InventoryError):
        inventory.reserve(conn, a)
    sold = inventory.sell(conn, a)
    assert sold["status"] == "sold" and sold["sold_at"]
    with pytest.raises(InventoryError):
        inventory.sell(conn, a)
    assert inventory.return_sale(conn, a)["status"] == "in_stock"
    inventory.sell(conn, a, price_cents=400, channel="fair")
    inventory.withdraw(conn, b, "water damage")
    with pytest.raises(InventoryError):
        inventory.withdraw(conn, b, "again")
    kinds = [e["kind"] for e in inventory.history(conn, book_id=shop["emma"])]
    assert kinds[:4] == ["copy.withdrawn", "copy.sold", "copy.returned", "copy.sold"]
    assert kinds.count("copy.received") == 2
    with pytest.raises(InventoryError):
        inventory.receive(conn, shop["emma"], condition="mint")
    with pytest.raises(InventoryError):
        inventory.get_copy(conn, "nope-01")


def test_sale_needs_a_price(conn, shop):
    (copy,) = inventory.receive(conn, shop["waves"])
    with pytest.raises(InventoryError):
        inventory.sell(conn, copy["sku"])
    assert inventory.sell(conn, copy["sku"], price_cents=300)["status"] == "sold"


def test_search_prefixes_and_typos(conn, shop):
    inventory.receive(conn, shop["emma"], price_cents=450, location="Fiction/British")
    organize.tag(conn, shop["waves"], "Signed", "first edition")
    assert [i["title"] for i in search.search(conn, "austen")["items"]] == ["Emma"]
    assert search.search(conn, "author:woolf")["items"][0]["title"] == "The Waves"
    assert search.search(conn, "tag:signed")["total"] == 1
    assert search.search(conn, "0141439580")["items"][0]["id"] == shop["emma"]
    assert search.search(conn, "in:Fiction")["items"][0]["locations"] == ["Fiction/British"]
    assert search.search(conn, "year:1930-1935")["total"] == 2
    assert search.search(conn, "status:in_stock")["total"] == 1
    assert search.search(conn, 'subject:"love stories"')["total"] == 1
    fuzzy = search.search(conn, "Virgina Wolf Waves")
    assert fuzzy["fuzzy"] and fuzzy["items"][0]["title"] == "The Waves"
    assert search.search(conn, 'emma"')["total"] == 1                 # FTS syntax in the box is inert…
    assert search.search(conn, 'emma" OR ) NEAR(')["total"] == 0      # …"or" and "near" are just words
    assert search.search(conn, "")["total"] == 3


def test_locations_collections_and_shelving(conn, shop):
    inventory.receive(conn, shop["emma"], location="Fiction/British/A-F")
    inventory.receive(conn, shop["waves"])
    inventory.receive(conn, shop["eliot"])
    tree = {loc["path"]: loc["in_stock"] for loc in organize.locations(conn)}
    assert tree == {"Fiction": 1, "Fiction/British": 1, "Fiction/British/A-F": 1}
    plan = organize.shelving_plan(conn)
    assert {(p["title"], p["to"]) for p in plan} == {("The Waves", "Fiction"), ("Selected Essays", "History")}
    assert organize.apply_plan(conn, plan) == 2 and organize.shelving_plan(conn) == []
    organize.create_collection(conn, "Bloomsbury", "The group and its circle")
    coll = organize.add_to_collection(conn, "Bloomsbury", shop["waves"], shop["eliot"])
    assert [b["title"] for b in coll["books"]] == ["Selected Essays", "The Waves"]
    assert search.search(conn, search.parse("", collection="Bloomsbury"))["total"] == 2
    assert organize.remove_from_collection(conn, "Bloomsbury", shop["eliot"])["books"][0]["title"] == "The Waves"


def test_duplicates_and_merge(conn, shop):
    twin = catalog.add_book(conn, title="Emma", authors=["Jane Austen"], description="The work, from a card")
    inventory.receive(conn, twin, price_cents=300)
    organize.tag(conn, twin, "card")
    groups = catalog.duplicates(conn)
    assert [sorted(b["id"] for b in g) for g in groups] == [sorted([shop["emma"], twin])]
    merged = catalog.merge_books(conn, shop["emma"], twin)
    assert merged["stock"]["in_stock"] == 1 and merged["tags"] == ["card"] and merged["description"] == "The work, from a card"
    assert catalog.get_book(conn, twin) is None and catalog.duplicates(conn) == []


def test_analytics(conn, shop):
    inventory.receive(conn, shop["emma"], quantity=2, price_cents=450, cost_cents=100, acquired_at="2025-01-01T00:00:00Z", location="Fiction")
    inventory.receive(conn, shop["waves"], price_cents=800, cost_cents=200)
    (sku,) = [c["sku"] for c in inventory.list_copies(conn, book_id=shop["waves"])]
    inventory.sell(conn, sku, sold_at="2026-11-02T10:00:00Z")
    s = analytics.summary(conn)
    assert s["books"] == 3 and s["copies"]["in_stock"] == 2 and s["copies"]["sold"] == 1
    assert s["stock_value"] == {"retail_cents": 900, "cost_cents": 200, "unpriced_copies": 0}
    assert s["sales"] == {"units": 1, "revenue_cents": 800, "margin_cents": 600, "units_with_cost": 1}
    assert s["quality"]["no_isbn"] == 2 and s["quality"]["in_stock_unshelved"] == 0
    by_subject = {r["key"]: r for r in analytics.breakdown(conn, "subject")}
    assert by_subject["Fiction"]["titles"] == 2 and by_subject["Fiction"]["in_stock"] == 2 and by_subject["Fiction"]["sold"] == 1
    by_location = {r["key"]: r for r in analytics.breakdown(conn, "location")}
    assert by_location["Fiction"]["in_stock"] == 2 and by_location["(unshelved)"]["sold"] == 1
    assert {r["key"] for r in analytics.breakdown(conn, "decade")} == {"1810s", "1930s"}
    assert analytics.sales_by_period(conn) == [{"period": "2026-11", "units": 1, "revenue_cents": 800, "margin_cents": 600}]
    assert analytics.aging(conn)[-1]["copies"] == 2                 # acquired 2025-01-01: a year+ ago
    assert [r["sku"] for r in analytics.slow_movers(conn, days=300)] == [f"{shop['emma']:06d}-01", f"{shop['emma']:06d}-02"]
    assert analytics.top_sellers(conn)[0]["title"] == "The Waves"
    assert analytics.sell_through(conn)[0] == {"subject": "Fiction", "sold": 1, "in_stock": 2, "rate": 0.333}
    with pytest.raises(ValueError):
        analytics.breakdown(conn, "colour")
