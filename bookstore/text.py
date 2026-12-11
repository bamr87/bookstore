"""Text normalization for titles and author names, and the similarity measures matching uses.

Scanned and hand-typed records are noisy ("Fride &prejudice.", "SELECTED ESSAYS", "Addison,
Joseph &"). These helpers turn them into display forms, sort keys and comparison keys, and say how
alike two strings are. They never invent words.
"""

from __future__ import annotations

import re
import unicodedata

from rapidfuzz import fuzz

_ARTICLES = ("the ", "a ", "an ")
_SMALL_WORDS = {"a", "an", "and", "as", "at", "but", "by", "for", "in", "nor", "of", "on", "or", "the", "to", "up", "vs", "with"}
_PUNCT = re.compile(r"[^\w\s]")
_SPACES = re.compile(r"\s+")
# A final period that belongs to the word: an initial ("J.") or an abbreviation ("Jr.", "Vol.").
_KEEP_DOT = re.compile(r"(?:\b[A-Z]|\b(?:jr|sr|st|vol|ed|eds|inc|co|ltd|mr|mrs|dr|no|pp|ca|rev))\.$", re.IGNORECASE)
# Words that rarely appear in a person's name and often in a title or a publisher's name.
_NOT_NAME_WORDS = {
    "the", "of", "and", "in", "on", "a", "an", "to", "for", "with", "from", "down", "up", "abbey", "park",
    "essays", "selected", "collected", "poems", "stories", "letters", "history", "life", "works", "book",
    "books", "press", "publishing", "publishers", "penguin", "vintage", "classics", "edition", "volume",
    "vol", "complete", "guide", "introduction", "new", "world", "war", "love", "house", "night", "day",
}


def fold(value: str | None) -> str:
    """The comparison key: accents stripped, lower case, ``&`` read as ``and``, punctuation dropped."""
    if not value:
        return ""
    value = unicodedata.normalize("NFKD", value)
    value = "".join(ch for ch in value if not unicodedata.combining(ch))
    value = value.replace("&", " and ").lower()
    value = _PUNCT.sub(" ", value)
    return _SPACES.sub(" ", value).strip()


def squash(value: str | None) -> str:
    """Collapse whitespace and trim stray punctuation at the ends (``"- Avon"`` -> ``"Avon"``)."""
    if not value:
        return ""
    value = _SPACES.sub(" ", str(value)).strip()
    value = re.sub(r"^[\s\-–—:;,./&*]+", "", value)
    value = re.sub(r"[\s\-–—:;,/&*]+$", "", value)
    if not _KEEP_DOT.search(value):
        value = re.sub(r"(?<!\.)\.$", "", value)
    return value.strip()


def smart_title(value: str | None) -> str:
    """Title-case text that arrived in ALL CAPS or all lower case; leave mixed case alone."""
    value = squash(value)
    if not value or not (value.isupper() or value.islower()):
        return value
    words = value.lower().split(" ")
    out = []
    for i, word in enumerate(words):
        if 0 < i < len(words) - 1 and word in _SMALL_WORDS:
            out.append(word)
        else:
            out.append(word[:1].upper() + word[1:])
    return " ".join(out)


def clean_title(value: str | None) -> str:
    return smart_title(value)


def sort_title(value: str | None) -> str:
    """The shelf-order key: folded, with a leading article moved out of the way."""
    key = fold(value)
    for article in _ARTICLES:
        if key.startswith(article) and len(key) > len(article):
            return key[len(article):]
    return key


def person_name(value: str | None) -> str:
    """Display form of a person's name: ``"Austen, Jane"`` -> ``"Jane Austen"``.

    Trailing joiners from split credits (``"Addison, Joseph &"``) are dropped. Anything that does not
    look like ``Last, First`` is returned squashed, case fixed, otherwise as given.
    """
    value = squash(value)
    if not value:
        return ""
    match = re.fullmatch(r"([^,]+),\s*([^,]+?)(?:,\s*(jr|sr|ii|iii|iv)\.?)?", value, flags=re.IGNORECASE)
    if match and len(match.group(1).split()) <= 3:
        last, first, suffix = match.group(1).strip(), match.group(2).strip(), match.group(3)
        value = f"{first} {last}" + (f" {suffix.title()}." if suffix else "")
    return smart_title(value)


def sort_name(name: str | None) -> str:
    """``"Jane Austen"`` -> ``"Austen, Jane"``; a single word stays as it is."""
    name = squash(name)
    parts = name.split()
    if len(parts) < 2 or "," in name:
        return name
    suffix = ""
    if parts[-1].rstrip(".").lower() in {"jr", "sr", "ii", "iii", "iv"} and len(parts) > 2:
        suffix = ", " + parts.pop()
    return f"{parts[-1]}, {' '.join(parts[:-1])}{suffix}"


def name_likeness(value: str | None) -> float:
    """How much ``value`` looks like a person's name, from 0 to 1. A heuristic, used only to spot
    records whose title and author were captured the wrong way round."""
    raw = squash(value)
    if not raw:
        return 0.0
    if re.fullmatch(r"[A-Za-z'\-]+,\s*[A-Za-z.'\- ]+", raw):
        return 0.95
    words = fold(raw).split()
    if not words or any(ch.isdigit() for ch in raw):
        return 0.05
    if any(w in _NOT_NAME_WORDS for w in words):
        return 0.15
    if 2 <= len(words) <= 4 and all(part[:1].isupper() for part in raw.split()):
        return 0.6
    if len(words) == 1:
        return 0.35
    return 0.3


def similarity(a: str | None, b: str | None) -> float:
    """Title similarity from 0 to 1: whole-string agreement, order-insensitive, accents and case ignored.

    Partial matches are deliberately not rewarded on their own: "Park" is not "Mansfield Park".
    """
    fa, fb = fold(a), fold(b)
    if not fa or not fb:
        return 0.0
    return max(fuzz.ratio(fa, fb), fuzz.token_sort_ratio(fa, fb)) / 100.0


def name_similarity(a: str | None, b: str | None) -> float:
    """Author similarity from 0 to 1. A surname on its own matches the full name ("Austen" ~ "Jane Austen")."""
    fa, fb = fold(person_name(a)), fold(person_name(b))
    if not fa or not fb:
        return 0.0
    full = fuzz.token_sort_ratio(fa, fb) / 100.0
    subset = fuzz.token_set_ratio(fa, fb) / 100.0
    # token_set gives 1.0 when one name's tokens are a subset of the other's; trust that only when the
    # shorter side is the surname (the last token of the longer one), not a shared first name.
    short, long_ = sorted((fa.split(), fb.split()), key=len)
    if subset >= 0.99 and short and long_ and short[-1] != long_[-1]:
        subset = 0.7
    return max(full, subset * 0.97)
