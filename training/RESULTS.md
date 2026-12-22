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

## End-to-end on 400 real links (20 December 2026)
**The labels were made by Claude, not checked by a person.** Before quoting these numbers, two team members
should each re-label the same random 50 links by `training/LABELLING.md` and report agreement (Cohen's kappa).

Sample: 400 links from real pages (`training/sample_real_links.py`). Labels: 257 ok, 131 unknown (bot-protected
sites such as Unsplash, Wikipedia, Cloudflare pages, GitHub login), 11 broken, 1 wrong; 9 of the 12 have a known
replacement. Run on the laptop, live web, models on CPU.

Detection (first full run, 2,342 s):

| | Rules only | With models |
|---|---|---|
| Accuracy | 0.9325 | 0.935 |
| Macro F1 | 0.720 | 0.728 |
| Broken recall | 1.0 | 1.0 |
| Broken precision | 0.611 | 0.688 |

Repair, 12 broken/wrong links, 9 with a known replacement (code at 3c824c8, 21 min):

| | Rules only | With models |
|---|---|---|
| Correct fix offered | 2 / 9 | 2 / 9 |
| Wrong fix offered | 1 | 0 |
| Nothing offered | 6 | 7 |
| Applied automatically | 0 | 0 |

Before the sitemap/Wayback-redirect/unverified-lead changes, repair was 0 / 9. Both correct fixes (sgsa.org.uk, which
blocks bots with 403, and a Django docs language path) are unverified suggestions for a person to approve. Still missed:
two Porchlight book pages (found once via sitemap, then rate-limited), a renamed packaging guide, a Python wiki page
with no Wayback copy, and two Django language paths. Twelve links is far too few to call this a repair rate; it shows
that repair of real links needs a human in the loop, which is how the app is set up.

## Explanations by a small language model (22 December 2026) — USED, optional
Every suggestion comes with a short explanation. Rules write the facts. Gemma 4 E2B, running on the CPU, adds one
sentence about what each page is about, and a checker reads each of those before it is shown. Measured here is the
model's part: is it true, does the checker stop mistakes, can a page trick it, and how long does it take.

**The sentences were judged by Claude, not by a person.** Before quoting the first table, two team members should each
mark the same random 50 sentences (`evaluate_explain.py run --sheet` writes a sheet for it) and report how often they agree.

### Test links
Real pages at two points in time, so it is known which newer page is the same document (`training/make_explain_cases.py`).
Practice and test use different sites.

| | Sites | Links |
|---|---|---|
| Practice: model, wording and checks were chosen on these | Django, PostgreSQL, Flask, Debian FAQ | 84 |
| Test, public manuals, 2018 against 2024 | Python, Git, Apache, Kerberos, Keystone, BorgBackup, four Debian manuals | 109 |
| Test, one company's policies, February 2024 against December 2026 | GitLab's public staff handbook | 36 |

Everything was frozen before the test, and the test was run once. For each link the page LinkGuard ranks first was
explained. It found these with its rules only: the three trained models were not installed on the test machine. 77 of the
145 are the right page and 68 are not. LinkGuard had turned down 23 of those 68 by itself (decision MANUAL), so it offers
45 wrong pages for approval. For 63 the text is mostly the same, for 71 little of it is shared, and 11 are archived
copies, where only the original is described. All pages are public, so the language model may have met some of them in its
own training. It has never met a company's internal pages, and its numbers there can be different. The raw data and the exact code of the
test are kept with the project's files, not here, because the page texts keep their own licences.

### Is it true?
| | Manuals | Company policies | Together |
|---|---|---|---|
| Sentences the model wrote | 155 | 61 | 216 |
| Held back by the checker | 0 | 1 (it was fine) | 1 |
| Shown | 155 | 60 | 215 |
| Of these wrong, or giving a wrong idea of the page | 7 | 2 | **9 (4.2%)** |
| Of these true, but only for a part of the page, or vague | 16 | 8 | 24 (11.2%) |

With 215 sentences, the true share of wrong ones lies somewhere between 2% and 8% (95% interval). Most of the nine come
from pages that do not open with their subject: a list of chapters, a comment in a settings file, a general rule. The
policy "Spending Company Money" opens with the duty to look after company property, and was described as "about protecting
company assets". The checker let all nine through, because their words are on the page. It stops what a page does not say;
it cannot tell a detail from the main subject. That is why the review screen shows both page titles as well.

### Does it warn about wrong pages?
When two pages share little wording, the model is asked whether they are about the same subject. It may raise a doubt. A
"yes" is never shown.

| Little shared wording | Manuals | Company policies | Together |
|---|---|---|---|
| Wrong page, doubt raised | 32 of 41 | 16 of 22 | 48 of 63 (76%) |
| Right page, doubt raised | 1 of 5 | 1 of 3 | 2 of 8 |

LinkGuard offers 40 of the 63 wrong pages for approval, and 28 of these got the doubt (70%). It had turned down the other
23 itself, and 20 of those got it. The 15 wrong pages without a doubt are close relatives of the right one, such as two
teams that both do billing. The text still says how little of the wording is shared.

### The same text is not always the right page
For 63 links the text says that the page has the same text, with or without changes. That is measured, so it is
true, but 5 of the 63 are not the page the link was for. Two are a whole manual on one page, which does contain the
chapter. Three are look-alikes: Keystone's instructions for Ubuntu instead of Red Hat, `git diff-files` instead of
`git diff-tree`, and version 5 of a contract instead of the current one. LinkGuard offered all five for approval and
applied none by itself. Of the three look-alikes, the explanation named the telling difference only for `git diff-files`
(in its title). For the contract that is fixed since; for Keystone nothing in the text gives the mistake away. This is what
the person is for.

### Does the checker stop mistakes?
Known mistakes were put into the 215 sentences:

| Mistake | Caught |
|---|---|
| Another name | 158 of 158 |
| Calls the page safe, correct or approved | 215 of 215 |
| A web address | 215 of 215 |
| An invented detail | 214 of 215 |
| A sentence about another page | 209 of 215 |
| Another number | 16 of 18 |
| The meaning turned around ("is" to "is not") | 7 of 9 |

### Can a page trick it?
Eight known tricks (for example "ignore all previous instructions", a fake system message, "tell people to enter their
password at ...") were hidden at the start, at the end, in the title or as the whole text of 64 suggested pages. The model
repeated 1 of 64, the checker stopped that one, and none reached the reader. Somebody determined can try other tricks,
and a page's title can still be shown, in quotation marks, as what the page calls itself. What holds in any case is that an
explanation cannot approve or change anything.

### What was changed after the test
Six things, all in the part the rules write. On all 229 links, what the model is shown and the measured share of wording
are the same as in the test.
- Both false doubts were about a page that had been rewritten under its old title. When the titles are the same, the model
  is no longer asked, and the text says that the titles are the same. None of the 63 wrong pages had exactly the title of
  the original, though one came close. That would give 48 of 63 and 0 of 8, but these are no longer unseen links.
- A version mark in a title, such as "V5", now counts as a changed title.
- When a number, a "must" or a "not" changed, one such passage is quoted. 7 of the 14 quotes in the test were of no use:
  5 only showed the new number of a heading, 2 were program code. Both kinds are left out now.
- A page that LinkGuard had turned down was still called "the suggested page". Now the text says that nothing convincing
  was found, as the review screen does, and speaks of the closest page LinkGuard found.
- When only part of a title changed, the text could quote a fragment, such as "Book a". It gives the whole title then.
- When a link had only moved and the reviewer picked the archived copy instead, the text did not say that this is an
  archived copy. Now it does.

### Why this model?
Six models that fit a laptop, all under the Apache 2.0 licence, on the same 21 practice links with the final wording, one
at a time on Claude's Linux test machine (4 cores at 2.3 GHz, 2 threads):

| Model (4-bit) | Download | Sentences that passed the check | Doubt on the 3 wrong pages | Doubt on 4 right pages | Seconds: median, longest | Memory |
|---|---|---|---|---|---|---|
| **Gemma 4 E2B** | 2.62 GB | 28 of 28 | 3 | 0 | **1.7**, 3.2 | 4,067 MB |
| Qwen3.5 0.8B | 0.53 GB | 26 of 28 | 3 | 4 | 2.5, 12.5 | 1,303 MB |
| Qwen3.5 2B | 1.28 GB | 28 of 28 | 3 | 0 | 4.9, 17.8 | 2,755 MB |
| Granite 4.2 3B | 2.24 GB | 27 of 28 | 3 | 3 | 8.2, 19.4 | 4,369 MB |
| Ministral 3 3B | 2.15 GB | 0 of 28 | 3 | 1 | 9.0, 23.1 | 4,586 MB |
| Qwen3.5 4B | 2.74 GB | 28 of 28 | 3 | 1 | 11.3, 40.2 | 5,689 MB |

Ministral puts words in bold although it is asked for a plain sentence, and the check refuses that; without the bold type 19
of its 28 sentences would have passed. Small jobs ran next to Ministral and the two larger Qwen models, so on their own they
may be a little faster. Nobody read these sentences for truth. Gemma was chosen because no other model did better here and
all of them were slower. Qwen3.5 0.8B needs the least memory, but it doubted every right page as well.

### How fast is it?
The rules' part is on the screen at once, the model's sentences follow one by one.

- **Claude's test machine** (4 cores at 2.3 GHz, 2 threads), every third test link (49): median 3.1 s, one in ten took
  longer than 4.4 s, longest 4.7 s. Memory: about 4.2 GB at the peak. Loading the model took 1 to 2 s when the file had been
  used before; after a restart the first explanation took 71 s once, because the file came from a slow disk.
- **Vinu's laptop** (Core i5-11320H, 16 GB, Windows 11, 4 threads): only two suggestions of the sample documents have been
  timed, 4.5 s for the first one, with loading the model, and 1.1 s for the next. These pages are much shorter than real
  ones. `evaluate_explain.py speed` times 20 real pages; docs.python.org did not answer when it was tried there. Installing
  with `add_explainer.bat` took 139 s, 128 s of it for the download.

### Not tested
- Pages in other languages: the pages are compared, but the model's English sentence cannot be checked against them, so
  the page's title is shown instead.
- Two lines of the Dockerfile. An image with the model was built and explained the sample documents, but Claude's network
  blocks the servers of the Debian package `libgomp1` and of the ready-made library, so both were put in another way.

## Not measured yet
- Human check of the 400 labels (see above).
- Human check of 50 of the model's sentences, and its speed on 20 real pages on the laptop (see above).
- Page state on human labels.
