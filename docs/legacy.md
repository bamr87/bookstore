# The 2023 pipeline

> Where bookstore came from: the inventory-card scripts in it-journey, how they were restored, and what their output taught the rebuild.

## History

| Date | it-journey commit | What happened |
| --- | --- | --- |
| 2023-11-25 | `ca8f5102` | "Added book inventory scripts and data": `_data/bookstore/` and four CSVs |
| 2023-11-27 | `2213db4f` | "bookstore updates": the CSVs moved into `_data/bookstore/` |
| 2024-03-07 | `7d79c3fd` | "moved bookstore to quests": the folder moved to `pages/_quests/bookstore/` |
| 2024-05-11 | `a52bf064` | "Major cleanup" deleted it |

The restore was done with `git filter-repo` on a clone of it-journey at `7d79c3fd`. It kept only those paths and mapped each of them to `legacy/`. The two later commits only moved files that were otherwise unchanged, so they became empty and dropped out. The first commit survives here with its original author and date. Everything since then is the rebuild.

## What the scripts did

1. `json-extractor.py` walked a folder of Google Document AI results, one JSON file per photographed **inventory card**, and wrote every `book_title` and `book_author` entity to `combined_output.csv`.
2. `book-data-clean.py` folded those into one title and author per card (`cleaned_output.csv`).
3. `book-data-verify.py` searched Open Library with each title and author and took the first hit's first title, first author and first ISBN (`verified_output.csv`: 3,508 cards, 2,204 with an ISBN).

## What the data showed

The one surviving Document AI file (`legacy/test/…/pg_2379.json`) explains the source. Its text reads `3.50 / Austen, Jane / Mansfield Park / paper / Brit / Penguin / Penguin / 41% / 3-84 / 2 / 9.84`: a used-bookstore inventory card with a price, author, title, binding, section, publisher, a markup, a date and a quantity. The rebuild treats these as cards (`scan/card.py`) and keeps every line.

The output has four kinds of error, and each one became a rule in [intake.md](intake.md):

| Seen in the data | Example | Rule in the rebuild |
| --- | --- | --- |
| Cut-off titles | `field Park` where the card says "Mansfield Park" | The card text repairs the title (`repair_title`); a partial title is never a certain match |
| Swapped fields | `- Avon` as the title and `Watership Down` as the author | Every candidate is also scored the other way round |
| Misreadings | `Fride &prejudice.` | Calibrated fuzzy scores, and a pass over the author's other works |
| Guessed ISBNs | the first edition of the first search hit, e.g. `8203086489` for "Fride &prejudice." | Work matches carry no ISBN; a legacy ISBN is only a hint, checked against the title and author |

## Re-running it

`bookstore import legacy` records all 3,508 cards as scans, and `bookstore process` matches them. That takes about an hour at the default one request a second, and it can be run in batches with `--limit`. In a trial on the first 30 cards, the certain matches were accepted automatically. *Pride and Prejudice* was recovered from `Fride &prejudice.`, and *Ending Up* was confirmed by its old ISBN. Everything uncertain went to review with ranked candidates.
