"""Metadata enrichment: providers (Open Library, Google Books) and the matcher that scores them."""

from .matcher import find_candidates, score
from .providers import Lookup

__all__ = ["Lookup", "find_candidates", "score"]
