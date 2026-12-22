# LinkGuard: broken-link detection and verified repair

LinkGuard scans a folder of PDF, Word, PowerPoint, Excel, HTML and Markdown files, finds links that are broken or that open the wrong page,
finds a replacement, checks that the replacement really is the same content as the original, and writes
approved fixes into copies of the files with a full change log.

It is built to run **inside an organisation's own network**: it keeps its own saved copy of every page,
it never sends internal addresses to an outside service, and its three trained models and the small language model that
explains its suggestions run on a normal laptop CPU.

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
**Settings** shows which models are running and, if one is off, why. With no models the app still runs, using its
rules only. The language model that explains suggestions is a separate, optional step: see "Explanations in plain English"
below.

For a whole team, with logins, scans on a schedule, alert emails, SharePoint and Google Drive: see [TEAM.md](TEAM.md).

## Starting a scan
- **A folder**: type its path (e.g. `D:\Link rot\docs`) or press Browse and pick it.
- **Files**: choose them, or drop them on the page (.pdf, .docx, .pptx, .xlsx, .html/.htm, .md).
- **Sample documents**: two made-up documents, a built-in fake website (port 8765) and a fake Wayback Machine. Every
  problem type has one example, including a page that moved with no redirect (found by searching the site's own pages).
  Works offline and gives the same result every time.
- **Keep this scan private** (tick box, or `"private": true` in `settings.json`): nothing is sent to archive.org or any other
  outside service. Internal addresses (intranet, `.local`, `.corp`, private IPs, and any domain listed in
  `settings.json` → `internal_domains`) are never sent outside, even when this is off.

## The screens
A link is an underlined phrase, so LinkGuard draws every link as a line, the same way on every screen: solid blue
works, red with gaps is broken, an amber wave opens the wrong page, grey dots can't be checked, and a blue line with
a sleeve on it was fixed.

![The overview after a scan of a made-up company's documents](docs/screens/home.png)

- **Overview**: all your folders at their latest scan, what broke since the scan before, the documents to look at
  first, and the fixes made so far with who backed each one: the rules, the match model (model 2), the search model
  (model 1), or only the person who approved it.
- **Scans**: every scan so far. Open one for its result, all its links and all its documents.
- **Fixes**: one link at a time, with the sentence it stands in, the original page next to the replacement, and what
  the rules and the models say. Approve it, leave it, or give an address of your own.
- **Corrected files**: the fixed copies, a button that puts them into the originals and one that takes them back out,
  and the places a person has to change by hand.

The interface is plain HTML, CSS and JavaScript in `static/`, with no build step. The fonts and the one library it uses
(Preact with htm) are in that folder, so it works on a network without internet access.

## What each part does
| Part | File | What it does |
|---|---|---|
| 1 Extract | `pipeline/extract.py` | Pulls clickable and plain-text links from PDF (PyMuPDF), Word (python-docx), PowerPoint (slides + notes), Excel (cell links + `HYPERLINK()` formulas), HTML and Markdown, with the sentence around each. Files are read in parallel; unchanged files are not re-read on the next scan |
| Scan memory | `pipeline/linkdb.py` | SQLite: links of each file (by size + modified time), latest check of each URL, repair candidates, and a per-scan history ("broken since", "new since last scan") |
| 2 Detect | `pipeline/check.py` | Checks each unique URL once and labels it with rules (404, DNS, blocked, parked, homepage redirect, soft-404, off-topic); **model 3** gives a second opinion on pages the rules call healthy |
| Saved copies | `pipeline/snapshots.py` | Keeps LinkGuard's own copy of every healthy page (SQLite). Later, a broken link is compared with this copy; archive.org is only a fallback for public links |
| 3 Find | `pipeline/remedy.py`, `pipeline/index.py` | Candidates: permanent redirect, small address changes, moved local file, **search of your own pages (BM25 + model 1, fused with RRF)**, archived copy |
| 4 Verify | `pipeline/remedy.py`, `pipeline/models.py` | **Model 2** gives P(same content as the original); thresholds chosen on validation data. Without it, the original rule score is used |
| 5 Review | `static/` | A reviewer approves or leaves each fix; nothing is written before this |
| Explain | `pipeline/compare.py`, `pipeline/explain.py`, `pipeline/llm.py` | Says in plain English what is wrong with a link and what the suggested page is. Rules state the facts, an optional small language model says what each page is about. It decides nothing |
| 6 Write back & log | `pipeline/writeback.py` | Edits link targets in a new copy (`name.fixed.ext`) for every supported type; originals backed up, never changed; every change goes to `change_log.csv` |
| Dashboard | `pipeline/dashboard.py` | Sums up each scan for the screens: what is left to fix, what broke since the scan before, and who backed each fix |
| Team | `team/` | Logins and roles, scans on a schedule with alert emails, connected SharePoint and Google Drive libraries ([TEAM.md](TEAM.md)) |

Fill the saved-copy store with an organisation's own pages (run inside the network, e.g. weekly):
```
python -m pipeline.seed_snapshots https://intranet.example.com/ --max-pages 2000
```

## Command line (scheduled scans, big repositories)
```
python -m pipeline.cli scan "D:\Shared\Policies" --private            # writes results.json + link_report.xlsx
python -m pipeline.cli apply workspace\runs\<run id>                   # applies rows marked Y in the Review sheet
python -m pipeline.cli apply workspace\runs\<run id> --auto-only       # applies only AUTO decisions
python -m pipeline.cli replace workspace\runs\<run id> --list          # what can go into the real files
python -m pipeline.cli replace workspace\runs\<run id>                 # put the fixes into the originals
python -m pipeline.cli undo workspace\runs\<run id>                    # put the originals back
python -m pipeline.cli explain workspace\runs\<run id>                 # explain every suggestion, in the Review sheet
python -m pipeline.cli stats                                           # what the scan memory holds
```
The reviewer workflow without the browser: `scan` → open `link_report.xlsx`, sheet **Review**, put `Y` in
"Approve (Y/N)" (and an address in "Override URL" to use your own) → `apply`. Each approved link is fixed in
**every** file that uses it. `scan --fail-on broken` exits with code 2 when broken links exist (for CI / Task Scheduler).
Repeat scans reuse link checks younger than `--max-age-hours` (default 24; timeouts and server errors are always re-checked).

Measured on Claude's Linux test machine (4 cores), 2,000 synthetic files (half .docx, half .md), 20,000 links,
300 unique, all on the local demo site (`--private --no-models`): first scan 25.6 s, repeat scan 3.2 s
(62.6 s and 38.5 s before fixing a slow loop in the Excel report, a bug that was also in the original code).

## Explanations in plain English
Every suggestion comes with a short paragraph for the person who has to decide. This one was written for a link into the
Django manual, version 1.11, whose page now redirects to version 4.2:

> This link still works, but the site now sends it to a new address. The site marks this as a permanent move. The original
> page was about Django's formatting system for displaying dates, times, and numbers in templates and forms. The suggested
> page has the same text with some changes: about 86% of the original's wording is still there. The title now says “4.2.11”
> instead of “1.11.11”. One passage that changed: “The formatting system is enabled by default” (it used to say “disabled”).

When LinkGuard finds nothing convincing, the paragraph says so and describes the closest page it looked at.

![A suggestion on the review screen, with the explanation under it. The company is made up.](docs/screens/in-plain-words.png)

You see it in the review screen, in the Excel report (`scan --explain`, or `explain` after a scan) and as a stream at
`/api/explain/<run id>?link=<key>`. Three parts write it, and each may only do its own job:

1. **Rules** state everything that was measured or decided: what is wrong, how the page was found, how much of the
   original's wording is still there, a changed title, one changed passage (always quoted, never retold) and what a
   person still has to look at. Without a language model the rules write the whole paragraph.
2. **A small language model** says in one sentence what each page is about. It runs inside LinkGuard on the CPU, so no
   page text leaves the computer. When the two pages share little wording it may add "The two pages look like they are
   about different subjects." It may raise that doubt, but it is never shown to say that two pages match.
3. **A checker** reads each of its sentences before anyone sees it. A sentence with a number, name, quotation or subject
   that is not on the page, with a web address, or that calls something safe, correct or approved is thrown away, and the
   page's title is given instead.

The paragraph has no say in anything. It is written after the decision, kept in a file of its own
(`explanations.json`), and nothing that decides, applies or replaces ever reads that file. Pages can contain hidden
instructions for language models: their text goes in marked as text, so it cannot pose as a command, and the checker
catches what still gets through. How often it is wrong, and how well tricks work on it, is measured in
[`training/RESULTS.md`](training/RESULTS.md).

To add the language model (once, a 2.6 GB download; it takes about 4 GB of memory while it is working), double-click
`add_explainer.bat`. It does the same as:
```
pip install -r requirements-llm.txt
python -m pipeline.get_explainer
```
The first line installs the library that runs the model (llama-cpp-python, ready-made, no compiler needed). The second
downloads Gemma 4 E2B (Google, Apache 2.0 licence) into `models/explainer/` and only keeps it if its checksum is the one
that was tested. On a computer without internet, copy the file there and run the second line with `--check`. For Docker,
build the image with `--build-arg EXPLAINER=1` and mount a `models` folder with that file in its `explainer` subfolder.

The rules' sentences appear at once, the model's follow within a few seconds (typically 3, at most 5 on Claude's test
machine with 4 cores). The first explanation takes longer, because the model is loaded then; after ten quiet minutes its
memory is given back. It writes one explanation at a time, so on a shared server people may wait for each other. A finished
one is kept with the scan. `"use_explainer": false` in `settings.json` turns the model off. Another `.gguf` chat model in
that folder also works, but the measurements are for this one.

## Fixed copies, and putting fixes into the real files
`apply` never touches your files. It writes fixed copies to `workspace/runs/<run id>/fixed/`, keeping each file's
folder (so `hr/policy.md` and `it/policy.md` stay separate), and an untouched copy of every original to `backup/`.
Approving more fixes later in the same scan adds to the earlier ones; the fixed copy is always rebuilt from the
original with every approval so far.

`replace` (or the button on the **Corrected files** page) then puts the fixed copies into the original files:
- only files that have not changed since the scan (checked by SHA-256); an edited file is skipped, never overwritten;
- in one atomic rename, so a crash leaves the old file or the new one, never half of each;
- every action is logged in `replace_log.csv`, and `undo` puts the original back. Undo refuses if someone edited the
  file after LinkGuard changed it, unless `--force` (their version is then saved to `undo_saved/` first).

## Scanning safely
- **No internet is not a dead link.** Before calling a site dead (no DNS, no connection, timeout) LinkGuard checks
  that its own connection works. If it does not, it waits up to `offline_wait_seconds` (60) for it to come back, then
  marks the link "Not checked: no internet" instead of broken. Such results, and DNS failures, timeouts and
  connection errors, are never reused by the next scan.
- **Linked PDFs and Word files** are downloaded whole (up to 25 MB) and their text is read, so they can be compared
  with the original like any page. Images and archives are only checked for a working status.
- **Pages built with JavaScript** look empty to a plain download. When one is met, LinkGuard opens it in headless
  Chromium and reads what a person would see. This needs `pip install playwright` and a browser
  (`python -m playwright install chromium`, or set `browser_path` to an installed Chrome). Without a browser such
  pages are reported as "can't verify" rather than judged on an empty page. `render_js: false` turns this off.
- **Private addresses on a shared server.** When the server listens on a non-local address, links to loopback,
  private, link-local and cloud-metadata addresses are not fetched (a document link must not make the server open
  `http://10.0.0.5/admin`). The address is checked after DNS and the connection goes to the address that was checked,
  for the page and for every redirect and every request a rendered page makes. List intranet names that should still
  be checked in `allow_private_hosts` (or `internal_domains`) and ranges in `allow_private_cidrs`.
  `block_private_addresses: true` turns it on for a laptop too; the command line has `--block-private`.

## Running it for a team (server / Docker)
[TEAM.md](TEAM.md) has the steps: https, the first admin account, roles, schedules, email, SharePoint, Google Drive, Docker.
In short, `settings.json` (copy `settings.example.json`) sets `host` and `allowed_roots` (the folders a scan may read).
As soon as other computers can reach LinkGuard, everybody has to sign in. On such a server, putting fixes into the
original files must be switched on with `allow_replace_originals: true` and needs `allowed_roots`.
Past scans are kept on disk and are still under **Scans** after a restart.
Security rule: cloud metadata addresses (169.254.169.254 etc.) are never fetched, even after a redirect.

## The three trained models
| # | Model | Starts from | Learns | Replaces |
|---|---|---|---|---|
| 1 | Retriever | E5 (`intfloat/e5-small-v2`) | broken link's text + sentence → the page it pointed to | archive.org as the main source of replacements |
| 2 | Verifier | cross-encoder (`cross-encoder/ms-marco-MiniLM-L-6-v2`) | "is page B the same content as original A?" | the hand-set 40/20/15/15/10 score |
| 3 | Page state | MiniLM (`microsoft/MiniLM-L12-H384-uncased`) | ok / not found / parked / login wall | part of the rule list in `check.py` |

**Measured results of the first training run are in [`training/RESULTS.md`](training/RESULTS.md).** In short: the
fine-tuned retriever is used (test MRR@10 0.925 vs 0.479 for BM25); the verifier is used only when the rules agree
(it did not hold its validation precision on new sites); the page-state model is off by default.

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
| Are the explanations true, and can a page trick them? | `training/make_explain_cases.py`, `training/evaluate_explain.py` | sentences next to their pages, planted mistakes, hidden instructions |

Tests (no internet, no models needed): `pip install -r requirements-dev.txt`, then `python -m pytest -q`

## Known limits
- Plain-text URLs in PDF, Word, PowerPoint and Excel are reported, not rewritten (rewriting printed text breaks the
  layout). In Markdown every URL is rewritten, since the file is plain text.
- Old binary formats (.doc, .ppt, .xls) are not read; convert them first.
- A replacement is only verified when there is a saved copy of the original to compare with; strong leads without
  one are offered as unverified suggestions for a person to check.
- SharePoint, Google Drive, and email through Microsoft 365 or Gmail are tested against stand-ins only, not yet with real
  accounts. Links in Google Sheets and Slides are found, but have to be changed by hand.
- Behind an outbound proxy (HTTPS_PROXY) only the address name is checked against the private-address rule; the
  proxy itself should refuse private addresses.
- The training sites are public stand-ins for a company intranet; results on a real intranet may differ.
- Explanations are in English. For a page in another language the pages are still compared, but the language model's
  sentence cannot be checked against it, so the page's title is shown instead.
- Page-state training labels come from the rules (weak labels), so the model is only judged on human labels.
