# bookstore

> Scan, catalog, track, search, organize and analyze a bookstore's stock: barcode and inventory-card intake, Open Library matching with a review queue, a web app and an API.

[![CI](https://github.com/bamr87/bookstore/actions/workflows/ci.yml/badge.svg)](https://github.com/bamr87/bookstore/actions/workflows/ci.yml) [![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

## Overview

bookstore runs a shop's stock of books from the counter to the report. Every book that comes in gets scanned, whether as a barcode, a photo, a typed ISBN, a spreadsheet row or a scanned inventory card. Each scan is matched against Open Library, and a certain match is catalogued straight away. An uncertain match waits in a review queue with its ranked candidates, and someone picks the right one. Once a book is catalogued, its physical copies are tracked with a SKU, condition, price, cost and shelf, from receipt to sale. Every movement is logged, and the stock can be searched, organized and analyzed.

It began in 2023 as three scripts in [it-journey](https://github.com/bamr87/it-journey) that turned photographed inventory cards (Google Document AI output) into a CSV of titles, authors and ISBNs. Those scripts and their data are kept in [`legacy/`](legacy/) with their original commit. Studying their output showed what a platform has to get right: cut-off titles, swapped title and author fields, and ISBNs guessed from the first search hit. [docs/legacy.md](docs/legacy.md) has the full account.

## Features

- **Scanning:** USB and Bluetooth barcode scanners (they type the ISBN), photos of back covers (EAN-13 via zxing-cpp), typed ISBN-10 and ISBN-13 (checksums verified), CSV spreadsheets with column mapping, and Google Document AI scans of inventory cards (price, quantity, binding and date read from the card).
- **Matching:** Open Library editions by ISBN, and works by title and author. Google Books is used when you supply a key. Every candidate is scored, and the scoring handles truncated titles, swapped fields, misread titles and noise. The matcher searches the author's other works when a title is misread, and it never takes an ISBN from a work-level match. Every provider answer is cached, requests are rate-limited, and there is an offline mode.
- **Review queue:** ranked candidates with the reason for each score. Accept a candidate, catalog the scan as scanned, retry with fresh answers, or reject it. A bulk accept above a score shows its plan before it applies.
- **Catalog:** books with authors, subjects, tags, covers, a verified flag and a source. Duplicate finding and merging.
- **Inventory tracking:** copies with printable SKUs, conditions, prices, costs and shelf locations. Copies can be received, moved, repriced, reserved, sold, returned or withdrawn, and every change is recorded in an audit trail.
- **Search:** full text on SQLite FTS5 with `author:` `subject:` `tag:` `isbn:` `in:` `year:` `status:` filters, and fuzzy matching for typos.
- **Organizing:** a shelf tree (`Fiction/British/A-F`), tags, collections, and shelving suggestions from each book's subjects (plan first, then apply).
- **Analysis:** stock value at retail and cost, sales and margin by period, breakdowns by subject, author, location, condition, decade, binding, publisher or source, shelf age, slow movers, top sellers, sell-through, and catalog-quality gaps.
- **Interfaces:** a CLI for everything, a web app (Search, Scan, Review, Stock, Insights) and a JSON API at `/api/v1` with an [OpenAPI document](docs/reference/openapi-v1.json). Exports to CSV.

## Quick start

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -e '.[scan]'               # drop [scan] if you won't read barcode photos
bookstore add 9780141439808 --receive 2 --price 4.50 --location Fiction/British
bookstore search austen
bookstore serve                        # http://127.0.0.1:8040
```

Bring in the 2023 data and work through it:

```bash
bookstore import legacy                # 3,508 cards recorded as scans
bookstore process --limit 100          # match them (Open Library, about 1 request a second)
bookstore review list                  # what needs a person
bookstore review bulk --min 0.75       # preview accepting every best match at or above 0.75 …
bookstore review bulk --min 0.75 --apply
```

At the counter, `bookstore scan --receive 1 --price 3.50` reads ISBNs from a barcode scanner until an empty line. Use `bookstore scan photo.jpg` to read barcode photos, `bookstore import docai cards/` to read a folder of Document AI JSON, and `bookstore import csv stock.csv --map "Book Name=title"` to import a spreadsheet. The container runs with `docker compose up --build`.

## Documentation

The full index is [docs/README.md](docs/README.md). Start with these:

- [docs/intake.md](docs/intake.md): how scans are matched, scored and reviewed.
- [docs/architecture.md](docs/architecture.md): the modules, the data model and the API conventions.
- [docs/legacy.md](docs/legacy.md): where this came from and what the 2023 data taught.
- [docs/reference/openapi-v1.json](docs/reference/openapi-v1.json): the API contract (also served at `/api/docs`).

There is no local roadmap yet: work is tracked on the [Fleet project](https://github.com/users/bamr87/projects/14) and in this repo's issues. Security reports go through [SECURITY.md](SECURITY.md).

## Project structure

| Path | What lives there |
| --- | --- |
| `bookstore/` | The package: `isbn`, `text`, `db`, `catalog`, `inventory`, `organize`, `search`, `analytics`, `intake`, `enrich/` (providers and matcher), `scan/` (barcode, cards, Document AI), `transfer` (CSV), `api`, `cli`, `web/static/` |
| `tests/` | pytest suite; providers are faked with httpx's MockTransport, so it runs offline |
| `legacy/` | The 2023 scripts and their output, as restored from it-journey |
| `docs/` | Documentation and `reference/openapi-v1.json` |
| `tools/` | `gen_openapi.py` (regenerates the committed OpenAPI document) |

## Development

```bash
pip install -e '.[dev]'
pytest                                 # the whole suite, offline
ruff check bookstore tests tools
python tools/gen_openapi.py            # after changing the API; a test fails while it is stale
```

[AGENTS.md](AGENTS.md) is the guide for contributors and coding agents.

## Contributing

Issues and pull requests are welcome. This repo has no `CONTRIBUTING.md` of its own, so the hub's [contributing guide](https://github.com/bamr87/bamr87/blob/main/CONTRIBUTING.md) applies. See [AGENTS.md](AGENTS.md) for the conventions.

## Changelog

See [CHANGELOG.md](CHANGELOG.md).

## License

MIT, see [LICENSE](LICENSE).

---

<!-- bamr87-portfolio-footer -->
Part of the [bamr87 portfolio](https://github.com/bamr87) — browse every project on [Amr's GitHub profile](https://github.com/bamr87).
