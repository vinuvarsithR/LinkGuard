# Results: first training run (20 December 2026)

All numbers below come from one run: data collected on Vinu's laptop, models trained on a Colab T4 GPU,
evaluated with `training/evaluate_*.py` and `training/analyze_decisions.py`. Nothing here is estimated.

## Data
10 public "stand-in organisation" sites, 3,831 pages, split **by site** so test sites are never seen in training.

| Split | Sites |
|---|---|
| Train | Kubernetes docs, MDN (HTTP), GitLab handbook, Django docs, PostgreSQL docs, Python docs |
| Validation | GOV.UK guidance, NHS conditions |
| Test | GitHub Docs, Basecamp handbook |

Dropped: PostHog handbook (pages built by JavaScript, 1 page crawled) and help.ubuntu.com (503 during the crawl).

| Dataset | Train | Validation | Test |
|---|---|---|---|
| Retrieval queries (link text + sentence → target page) | 4,732 | 1,874 | 2,174 |
| Verifier pairs (same / different) | 1,476 / 2,698 | 527 / 1,099 | 517 / 939 |
| Page state (ok / not found / login / parked) | 900 / 186 / 120 / 0 | 300 / 55 / 6 / 0 | 300 / 43 / 14 / 1 |

GitLab gave 0 retrieval queries and MDN 17 (their links are mostly menu links, which are filtered out),
so retrieval training rests mostly on Django, Python, PostgreSQL and Kubernetes.

## Model 1: retriever (fine-tuned `intfloat/e5-small-v2`, 3 epochs) — USED
Test sites, 2,174 queries, each site searched as its own repository:

| System | Recall@1 | Recall@5 | Recall@10 | MRR@10 | nDCG@10 |
|---|---|---|---|---|---|
| BM25 | 0.263 | 0.752 | 0.884 | 0.479 | 0.577 |
| E5 pretrained | 0.554 | 0.912 | 0.963 | 0.708 | 0.771 |
| **E5 fine-tuned** | **0.885** | **0.975** | **0.984** | **0.925** | **0.940** |
| Hybrid BM25 + E5 fine-tuned (plain RRF) | 0.639 | 0.955 | 0.984 | 0.779 | 0.830 |

BM25 weight in the fusion, chosen on validation (MRR@10): 0 → 0.981, 0.1 → 0.977, 0.25 → 0.962,
0.5 → 0.938, 1.0 → 0.899. Chosen: 0 (BM25 left out when the fine-tuned E5 is loaded). On test at weight 0: MRR@10 0.925.
BM25 is still used when no trained retriever is installed.

## Model 2: verifier (cross-encoder `ms-marco-MiniLM-L-6-v2`, 3 epochs) — USED ONLY TOGETHER WITH THE RULES
Validation: ROC-AUC 0.981, auto threshold 0.950 (98.2% precision), suggest threshold 0.835.
Test sites: ROC-AUC 0.818 (rules 0.978), calibration error 0.244. The validation thresholds did **not** carry over:

| Decision policy (test sites, 1,456 pairs) | AUTO precision | AUTO recall | AUTO+SUGGEST precision | AUTO+SUGGEST recall |
|---|---|---|---|---|
| A. Rules only | 0.978 | 0.689 | 0.466 | 1.000 |
| B. Verifier as first wired (auto if p ≥ 0.95) | 0.615 | 0.959 | 0.612 | 0.961 |
| **C. Rules and verifier must agree** | **0.978** | **0.679** | **0.618** | **0.961** |

Policy C is now the app's rule: the verifier never auto-fixes on its own; it removes look-alike pages from the
suggestions (wrong suggestions 593 → 307) at the cost of 20 of 517 correct pages no longer suggested.
Per kind of pair (accuracy at the suggest level): look-alike "similar page" negatives — rules 0.064, model 0.42;
homepage redirects — rules 0.511, model 0.97.

## Model 3: page state (MiniLM-L12, 4 epochs) — OFF
Validation macro-F1 0.50. Test (judged against **rule** labels, so not a fair test): rules 0.857, model 0.228.
Too few "login" (6 in validation) and no "parked" training examples. Off by default; `"use_page_state": true` in
settings.json turns it on. Needs more data and human labels (`training/label_sheet.py`) before it can be judged.

## Not measured yet
- End-to-end on real broken links (`training/evaluate_end_to_end.py` needs 300–500 hand-labelled links).
- Page state on human labels.
- CPU speed of the models on the laptop.
