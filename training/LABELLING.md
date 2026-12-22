# How the real-link labels are made

The end-to-end test (`training/evaluate_end_to_end.py`) compares LinkGuard's answers with labels made
independently of LinkGuard. These rules keep the labels honest.

## Rules for the labeller
1. **Never run LinkGuard (or its code in `pipeline/`) on a link before labelling it.** Use a normal browser or a
   plain HTTP client. The labels must not be shaped by the system they test.
2. Label what a careful person would conclude today, from the page itself, not from status codes alone.
3. Write a short reason in `label_notes` for every non-`ok` label, and a `label_confidence` of high / medium / low.
4. Fill `labeller` with who made the label (a person's initials, or `claude` for a Claude-made label).

## `gold` (one of)
| Label | Use when |
|---|---|
| ok | The page opens and is plausibly what the anchor text and sentence promise |
| broken | 404/410, the site or domain is gone, a server error that persists, a "page not found" page served with 200 |
| wrong | The page opens but is not what was linked: sent to a homepage or general section, parked/for-sale domain, unrelated content |
| unknown | Cannot tell: login wall, bot check/CAPTCHA, timeouts that may be temporary |

## `correct_replacement`
Only for `broken` or `wrong`. Find where the same content lives now:
- look at an archived copy (web.archive.org) to see what the original page said;
- search the same site (its own search, its sitemap, or a web search restricted to the site) for that content;
- accept a page only if it clearly carries the same content (same document, same topic and substance), not just
  the same topic. A redirect target counts only if it is the same content.
- If no live page has the same content, leave it empty and say so in `label_notes`.

## Spot check
When labels are Claude-made, two team members should re-label a random 50 of them without looking at Claude's
labels, then compare (agreement and Cohen's kappa). Report that agreement next to the results.
