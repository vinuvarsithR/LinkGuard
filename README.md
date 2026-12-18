# LinkGuard: broken-link detection and verified repair

## Run it (Windows)
Double-click `start.bat`. The first run creates a virtual environment and installs the libraries.
Your browser opens at http://localhost:8000.

Manual way:
```
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python server.py
```

## Two modes
- **Demo sites** (default): a built-in fake website (port 8765) and fake Wayback Machine. Every problem type
  has one example, so the demo works offline and gives the same result every time.
- **Live web**: type a folder path (e.g. `D:\Link rot\docs`) or drop PDF/DOCX files on the page.
  Uses real sites and the real Wayback Machine (archive.org).

## What each part does
| Part | File | What it does |
|---|---|---|
| 1 Extract | `pipeline/extract.py` | Walks the folder; pulls clickable and plain-text links from PDF (PyMuPDF) and Word (python-docx) |
| 2 Detect | `pipeline/check.py` | Checks each unique URL once and labels it with rules (404, DNS, blocked, parked, homepage redirect, soft-404, off-topic) |
| 3 Find | `pipeline/remedy.py` | Candidates: permanent redirect, small address changes, moved local file, archived copy |
| 4 Verify | `pipeline/remedy.py` | Compares each candidate with the archived original (title + TF-IDF text similarity), scores it, picks AUTO / SUGGEST / MANUAL |
| 5 Review | UI | Reviewer ticks the fixes to apply; nothing is written before this. Full results are in `link_report.xlsx` |
| 6 Write back & log | `pipeline/writeback.py` | Edits link targets in a new copy (`.fixed.docx` / `.fixed.pdf`); originals backed up, never changed; every change goes to `change_log.csv` |

Each run's outputs are in `workspace/runs/<run id>/`.

## Known limits
- Plain-text URLs in PDFs are reported, not rewritten (rewriting printed text breaks the layout).
- Without an archived copy a replacement cannot be proven, so it goes to manual review.
- Thresholds (score 60, similarity cut-offs) are starting values, not yet tuned on a labelled set.
- Web search for candidates is not included yet.
