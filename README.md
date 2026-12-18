# LinkGuard: broken-link detection and verified repair

LinkGuard scans a folder of PDF and Word files, finds links that are broken or that open the wrong page,
finds a replacement, checks that the replacement really is the same content as the original, and writes
approved fixes into copies of the files with a full change log.

It is built to run **inside an organisation's own network**: it keeps its own saved copy of every page,
it never sends internal addresses to an outside service, and its three trained models run on a normal laptop CPU.

## Run it (Windows, on your laptop)
Double-click `start.bat`. The first run creates a virtual environment and installs the libraries.
Your browser opens at http://localhost:8000.

Manual way (Command Prompt, in the LinkGuard folder):
```
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python server.py
```
To use the trained models as well (after you have a `models` folder, see "Training" below):
```
pip install torch --index-url https://download.pytorch.org/whl/cpu
pip install -r requirements-ml.txt
```
The badge "Models: 3/3 on" in the top bar shows which models were loaded. With no models the app still
runs, using its rules only.

## Two modes, and private mode
- **Demo sites** (default): a built-in fake website (port 8765) and fake Wayback Machine. Every problem type
  has one example, including a page that moved with no redirect (found by searching the site's own pages).
  Works offline and gives the same result every time.
- **Live web**: type a folder path (e.g. `D:\Link rot\docs`) or drop PDF/DOCX files on the page.
- **Private** (tick box, or `"private": true` in `settings.json`): nothing is sent to archive.org or any other
  outside service. Internal addresses (intranet, `.local`, `.corp`, private IPs, and any domain listed in
  `settings.json` → `internal_domains`) are never sent outside, even when Private is off.

## What each part does
| Part | File | What it does |
|---|---|---|
| 1 Extract | `pipeline/extract.py` | Pulls clickable and plain-text links from PDF (PyMuPDF) and Word (python-docx), with the sentence around each |
| 2 Detect | `pipeline/check.py` | Checks each unique URL once and labels it with rules (404, DNS, blocked, parked, homepage redirect, soft-404, off-topic); **model 3** gives a second opinion on pages the rules call healthy |
| Saved copies | `pipeline/snapshots.py` | Keeps LinkGuard's own copy of every healthy page (SQLite). Later, a broken link is compared with this copy; archive.org is only a fallback for public links |
| 3 Find | `pipeline/remedy.py`, `pipeline/index.py` | Candidates: permanent redirect, small address changes, moved local file, **search of your own pages (BM25 + model 1, fused with RRF)**, archived copy |
| 4 Verify | `pipeline/remedy.py`, `pipeline/models.py` | **Model 2** gives P(same content as the original); thresholds chosen on validation data. Without it, the original rule score is used |
| 5 Review | UI | Reviewer ticks the fixes to apply; nothing is written before this |
| 6 Write back & log | `pipeline/writeback.py` | Edits link targets in a new copy (`.fixed.docx` / `.fixed.pdf`); originals backed up, never changed; every change goes to `change_log.csv` |

Fill the saved-copy store with an organisation's own pages (run inside the network, e.g. weekly):
```
python -m pipeline.seed_snapshots https://intranet.example.com/ --max-pages 2000
```

## The three trained models
| # | Model | Starts from | Learns | Replaces |
|---|---|---|---|---|
| 1 | Retriever | E5 (`intfloat/e5-small-v2`) | broken link's text + sentence → the page it pointed to | archive.org as the main source of replacements |
| 2 | Verifier | cross-encoder (`cross-encoder/ms-marco-MiniLM-L-6-v2`) | "is page B the same content as original A?" | the hand-set 40/20/15/15/10 score |
| 3 | Page state | MiniLM (`microsoft/MiniLM-L12-H384-uncased`) | ok / not found / parked / login wall | part of the rule list in `check.py` |

## Training (where each step runs)
| Step | Where | Command |
|---|---|---|
| 1. List 10–15 public stand-in sites | laptop | edit `training/seeds.txt` |
| 2. Collect pages, links, error pages, old copies | laptop (internet) | `python training/collect.py` |
| 3. Build the three datasets, split **by site** | laptop | `python training/make_datasets.py` |
| 4. Zip `data/datasets` → `datasets.zip`, put it in Google Drive `MyDrive/LinkGuard/` | laptop | |
| 5. Train all three models + test-set results | Google Colab (GPU) | open `training/LinkGuard_train_colab.ipynb` |
| 6. Download `models.zip`, unzip inside the LinkGuard folder | laptop | |

Splitting by site means the test sites are never seen in training (no leakage).

## Evaluation
| Question | Script | Compares |
|---|---|---|
| Does fine-tuning help find the right page? | `training/evaluate_retrieval.py` | BM25 · pretrained E5 · fine-tuned E5 · hybrid (Recall@1/5/10, MRR@10, nDCG@10) |
| Is the trained verifier better than the hand-set score? | `training/evaluate_verifier.py` | rules vs model (precision/recall at the suggest and auto thresholds, ROC-AUC, calibration error) |
| Does the page-state model catch what rules miss? | `training/evaluate_page_state.py` | rules · model · both, on a **human-labelled** test set (`training/label_sheet.py`, with Cohen's kappa) |
| Does the whole system fix real links better? | `training/evaluate_end_to_end.py` | rules only vs with models, on hand-labelled real links |

Tests (no internet, no models needed): `python -m pytest -q`

## Known limits
- Plain-text URLs in PDFs are reported, not rewritten (rewriting printed text breaks the layout).
- A replacement is only offered when there is a saved copy of the original to compare with.
- The training sites are public stand-ins for a company intranet; results on a real intranet may differ.
- Page-state training labels come from the rules (weak labels), so the model is only judged on human labels.
