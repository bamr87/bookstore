# legacy

> The 2023 inventory-card scripts and their output, restored from it-journey with their original commit; kept as they were, not maintained.

These files are the starting point of bookstore. Their history, what they did and what their output taught the rebuild are in [docs/legacy.md](../docs/legacy.md). The platform reads `verified_output.csv` with `bookstore import legacy` and the Document AI format with `bookstore import docai`. The scripts themselves are not run, and their Windows paths are left as they were.

| File | What it is |
| --- | --- |
| `json-extractor.py` | Document AI JSON → `combined_output.csv` (one row per title/author entity) |
| `book-data-clean.py` | → `cleaned_output.csv` (one row per card) |
| `book-data-verify.py` | Open Library lookups → `verified_output.csv` (adds a "verified" title, author and ISBN) |
| `output.csv` | A two-row trial output |
| `test/2adbb1321d218103/pg_2379.json` | The one surviving Document AI result: a scanned inventory card for *Mansfield Park* |
