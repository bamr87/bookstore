"""Matching and intake, on the records that broke the 2023 pipeline."""

import pytest

from bookstore import catalog, intake
from bookstore.enrich import find_candidates, score
from bookstore.intake import IntakeError
from bookstore.models import Candidate, Observation


def obs(title=None, author=None, **kw):
    return Observation(source="test", title=title, authors=[author] if author else [], **kw)


def test_scores_reward_agreement_and_punish_noise():
    mansfield = Candidate(provider="t", title="Mansfield Park", authors=["Jane Austen"])
    negro = Candidate(provider="t", title="The Negro American", authors=["Daedalus"])
    assert score(obs("Mansfield Park", "Austen, Jane"), mansfield)[0] > 0.95
    assert score(obs("field Park", "Austen, Jane"), mansfield)[0] < 0.88          # truncated: review, not auto
    assert score(obs("A MARRIAGE OF TRUE MINDS", "Daedalus"), negro)[0] < 0.45     # only the "author" agrees
    title_only = score(obs("Persuasion"), Candidate(provider="t", title="Persuasion", authors=["Jane Austen"]))
    assert title_only[0] <= 0.8 and "no author" in title_only[1]


def test_swapped_record_is_read_the_right_way_round():
    value, reason = score(obs("- Avon", "Watership Down"), Candidate(provider="t", title="Watership Down", authors=["Richard Adams"]))
    assert "swapped" in reason and value > 0.5


def test_a_name_is_not_a_title():
    value, _ = score(obs(None, "Strachey, Lytton"), Candidate(provider="t", title="Lytton Strachey", authors=["Michael Holroyd"]))
    assert value < 0.5


def test_isbn_beats_everything():
    cand = Candidate(provider="t", title="Anything", isbn13="9780141439808")
    assert score(Observation(source="t", isbn="9780141439808"), cand) == (1.0, "isbn")


def test_find_candidates_misread_title_falls_back_to_the_author(library, lookup):
    found = find_candidates(lookup, obs("Fride &prejudice.", "Austen, Jane"))
    assert found[0].title == "Pride and Prejudice" and found[0].score > 0.9
    assert found[0].isbn13 is None                      # a work, never one edition's ISBN


def test_find_candidates_prefers_the_popular_work_on_a_tie(library, lookup):
    found = find_candidates(lookup, obs("- Avon", "Watership Down"))
    assert found[0].authors == ["Richard Adams"]


def test_scanned_isbn_needs_one_request(library, lookup, web):
    found = find_candidates(lookup, Observation(source="t", isbn="9780141439808"))
    assert found[0].isbn13 == "9780141439808" and found[0].score == 1.0
    assert len(web.calls) == 1


def test_responses_are_cached(library, lookup, web):
    find_candidates(lookup, Observation(source="t", isbn="9780141439808"))
    find_candidates(lookup, Observation(source="t", isbn="9780141439808"))
    assert len(web.calls) == 1 and lookup.cache_hits == 1


def test_offline_mode_answers_only_from_cache(library, make_lookup, web):
    offline = make_lookup(offline=True)
    assert offline.by_isbn("9780141439808") == []
    assert web.calls == []


def test_provider_429_is_skipped_for_the_run(library, lookup, web):
    web.fail_with = 429
    assert lookup.by_isbn("9780141439808") == []
    assert lookup.search("Emma", None) == []
    assert len(web.calls) == 1 and "openlibrary" in lookup.disabled and "HTTP 429" in lookup.errors[0]


# -- intake --------------------------------------------------------------------------------------
def test_record_is_idempotent_per_source_ref(conn):
    first = intake.record(conn, obs("Emma", "Jane Austen", source_ref="card-1"))
    again = intake.record(conn, obs("Emma", "Jane Austen", source_ref="card-1"))
    assert first == (first[0], True) and again == (first[0], False)
    with pytest.raises(IntakeError):
        intake.record(conn, Observation(source="test"))


def test_scanned_isbn_is_accepted_and_received(conn, settings, library, lookup):
    scan = intake.ingest(conn, settings, lookup, Observation(source="wedge", isbn="9780141439808", receive=2, price_cents=450, location="Fiction/British"))
    assert scan["status"] == "accepted" and scan["resolution"] == "auto"
    book = catalog.get_book(conn, scan["book_id"])
    assert book["title"] == "Mansfield Park" and book["isbn13"] == "9780141439808" and book["verified"]
    assert book["stock"]["in_stock"] == 2
    # Scanning the same ISBN again links the existing book without asking anyone.
    again = intake.ingest(conn, settings, lookup, Observation(source="wedge", isbn="9780141439808", receive=1))
    assert again["book_id"] == book["id"] and catalog.get_book(conn, book["id"])["stock"]["in_stock"] == 3


def test_uncertain_match_waits_for_review_then_accepts(conn, settings, library, lookup):
    scan = intake.ingest(conn, settings, lookup, obs("Persuasion.", None, source_ref="pg_2383.json"))
    assert scan["status"] == "review"
    library.work("Persuasion", ["Jane Austen"], "/works/OL4W", editions=900)
    assert intake.process(conn, settings, lookup, intake.requeue(conn, scan["id"])["id"])["candidates"] == []  # cached "nothing"
    retried = intake.retry(conn, settings, lookup, scan["id"])
    assert retried["status"] == "review" and retried["candidates"][0]["title"] == "Persuasion"
    accepted = intake.accept(conn, scan["id"], candidate=0, receive=1)
    book = catalog.get_book(conn, accepted["book_id"])
    assert book["title"] == "Persuasion" and book["stock"]["in_stock"] == 1
    with pytest.raises(IntakeError):
        intake.accept(conn, scan["id"], candidate=0)


def test_accept_as_scanned_and_reject(conn, settings, lookup):
    unknown = intake.ingest(conn, settings, lookup, obs("A Book Nobody Has Heard Of", "Some One"))
    assert unknown["status"] == "review" and unknown["note"] == "no candidates found"
    accepted = intake.accept(conn, unknown["id"], manual={"title": "A Book Nobody Has Heard Of (2nd ed.)"})
    book = catalog.get_book(conn, accepted["book_id"])
    assert book["title"] == "A Book Nobody Has Heard Of (2nd ed.)" and not book["verified"] and book["authors"] == ["Some One"]
    other = intake.ingest(conn, settings, lookup, obs("Smudge", None))
    assert intake.reject(conn, other["id"], "not a book")["status"] == "rejected"
    assert intake.counts(conn) == {"pending": 0, "review": 0, "accepted": 1, "rejected": 1}


def test_failed_lookup_leaves_the_scan_pending(conn, settings, library, lookup):
    library.fail_with = 503
    scan = intake.ingest(conn, settings, lookup, obs("Emma", "Jane Austen"))
    assert scan["status"] == "pending" and "HTTP 503" in scan["note"]


def test_bulk_accept_plans_before_it_applies(conn, settings, library, lookup):
    for title in ("Mansfield Park", "Pride and Prejudice"):
        intake.ingest(conn, settings, lookup, obs(title, None))
    plan = intake.accept_best(conn, min_score=0.75)
    assert len(plan) == 2 and intake.counts(conn)["review"] == 2
    intake.accept_best(conn, min_score=0.75, apply=True)
    assert intake.counts(conn)["accepted"] == 2
