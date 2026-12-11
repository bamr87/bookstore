# Changelog

> What changed in each release of bookstore.

## 0.1.0 — 2026-12-11

The 2023 inventory-card scripts from it-journey, restored with their history and rebuilt as a platform.

### Added

- Intake from barcode scanners, barcode photos, typed ISBNs, CSV spreadsheets and Google Document AI inventory-card scans; every scan recorded once per source reference.
- Matching against Open Library (and Google Books with a key) with calibrated scores, swapped-field and misread-title handling, a cache, rate limiting and an offline mode.
- A review queue: ranked candidates, accept, catalog as scanned, retry with fresh answers, reject, and a previewed bulk accept.
- Catalog, copies with SKUs and an audit trail, locations, tags, collections, shelving suggestions, duplicate merging.
- Full-text and fuzzy search; stock, sales, aging, sell-through and catalog-quality analytics; CSV exports.
- The `bookstore` CLI, a web app and the `/api/v1` JSON API with a committed OpenAPI document.

### Kept

- `legacy/`: the original `json-extractor.py`, `book-data-clean.py`, `book-data-verify.py`, their CSV output and the sample Document AI file, with their 2023 commit.
