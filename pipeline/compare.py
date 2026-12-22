"""What a person would want to know about two pages, measured by plain code (no model).

The rule score and the trained verifier each give one number. A reviewer needs more than a number: what the
original page said, whether that wording is still there, and which sentences changed. compare_pages() works that out
from the same two texts the decision was based on, and the result is stored with the candidate. The explanation
(pipeline/explain.py) is written from it, so it needs no network and can be made any time later.

    kept      share of the original's sentences whose wording is still on the suggested page (None: too short to say)
    changed   sentences that are on both pages with different wording, as [old, new]
    removed   sentences only the original has          added   sentences only the suggested page has
"""
from __future__ import annotations

import re
from difflib import SequenceMatcher

from .textfmt import squash

LEAD_CHARS = 520          # start of the page's real text kept as evidence (about 130 tokens)
MAX_SENTENCES = 220       # per page; page text is capped at 20,000 characters anyway
TEXT_CAP = 20000          # check.py keeps this much of a page: beyond it, "missing" proves nothing

BREAK = re.compile(r"\s*[|»«¶•·›■▪]\s*|\s+[#–—]\s+(?=[A-Z0-9])")
END = re.compile(r"(?<=[.!?])[\"'”’)\]]?\s+(?=[\"'“‘(\[]?[A-Z0-9À-ÖØ-ÞΑ-ΩА-Я])|(?<=[।。！？])\s*")
ABBREV = re.compile(r"\b(?:e\.g|i\.e|etc|vs|cf|Dr|Mr|Mrs|Ms|No|Sec|Fig|Ch|St|approx)\.$")
WORD = re.compile(r"[^\W_]+(?:[._'-][^\W_]+)*")
# "see Section 19.2" becoming "see Section 20.2", or footnote [84] becoming [78], is renumbering, not a change
REFS = re.compile(r"\[\s*\d+\s*\]|\b(?:section|table|chapter|figure|fig\.|appendix|example|part)\s+[A-Z]?\d[\d.]*|"
                  r"^\s*(?:[A-Z]\.)?\d+(?:\.\d+)*\.?\s+(?=[A-Z])", re.I)
APPENDIX = re.compile(r"\b(?:section|appendix|chapter|table|figure)\s+[A-Z]\.\d[\d.]*", re.I)              # "Section A.2.1"
NEXT_NUMBER = re.compile(r"(?:\s+(?:next|previous)\s+(?:topic|page|section|chapter)\s+\d+(?:\.\d+)*|"
                         r"(?<=[.!?)\]])\s+\d{1,2}(?:\.\d+)*|\s+\d+(?:\.\d+){2,})[.\s]*$", re.I)
NOISE = re.compile(r"\b(cookies?|javascript|toggle navigation|skip to (?:main )?content|all rights reserved|"
                   r"available languages|table of contents|last updated|sign in|log ?in|subscribe)\b", re.I)
STOP = set("""a about above after again all also am an and any are as at be because been before being below between both
but by can could did do does doing done down each else few first following for from further get gets had has have having
he her here hers him his how i if in into is it its itself just last let like made make makes many may me more most much
must my new no nor not now of off old on once one only or other our out over own page pages per please read same see she
should since site so some still such than that the their them then there these they this those through to too two under
until up upon us use used uses using very via was way we well were what when where whether which while who whole whom
why will with within without would you your click link links web website http https www com org net html htm example
document documents section chapter described description information available find visit""".split())
FUNCTION = set("a an the is are was were be to of and in for on with that this it as by or from at can you your if not has have "
               "will may must should we our they their when which".split())
# words that can turn the meaning of a sentence around: a passage that gains or loses one is worth showing first
TURNS = set("""not no never none cannot can't don't doesn't isn't won't without must may should required optional mandatory
enabled disabled enable disable on off true false always only allowed forbidden prohibited permitted deprecated removed
unsupported supported obsolete longer before after until minimum maximum least most""".split())
# how a sentence starts after a heading: page text has no line breaks left, so the two are stuck together
OPENING = re.compile(r"(?:The|This|These|Those|If|When|You|There|It) \S|(?:An|All|Some|Most|Many|Each|Every) [a-z]|"
                     r"(?:In|For|By|On|At|With|After|Before|While|Since|As) (?:the|this|these|an?|some|most|many|order|"
                     r"addition|additional|general|case|more|example|each|all|any|of|described|mentioned|shown)\b")
CODE = re.compile(r"^[^\w\s.,;:!?&'\"“”‘’–—/()-]+$|[={}<>\\]|\w\(\)|::|^(?:--|\$)\w")


def words(s: str) -> list[str]:
    return WORD.findall((s or "").lower())


def _without_heading(s: str) -> str:
    """'Obsolete Functions for COPY The COPY command has ...' -> 'The COPY command has ...'"""
    w = s.split()
    for i in range(1, min(10, len(w) - 5)):
        before = w[i - 1]
        if OPENING.match(" ".join(w[i:i + 2])) and before[-1:] not in ",;:" and before.lower() not in STOP and (
                w[i + 1][:1].islower() or all(x[:1].isupper() or x.lower() in STOP for x in w[:i])):
            return " ".join(w[i:])
    return s


def _is_code(w: list[str]) -> bool:
    """A line of program code, not a sentence about it."""
    return sum(bool(CODE.search(x)) for x in w) > max(2, 0.2 * len(w))


def _key(s: str) -> str:
    """A sentence reduced to its words, so punctuation, capitals and renumbered references do not count."""
    return " ".join(words(REFS.sub(" ", s).replace("-", " ")))


def _same(x: str, y: str) -> bool:
    """Two sentence keys that say the same: only small words differ ("a SQL function" / "an SQL function"), or a
    heading got stuck to the front of one of them ("Replication slots In the context of ...")."""
    if x == y:
        return True
    long, short = (x, y) if len(x) >= len(y) else (y, x)
    if long.endswith(" " + short) and len(short.split()) >= 5 and len(long.split()) - len(short.split()) <= 8:
        return True
    small = STOP - TURNS
    return [w for w in x.split() if w not in small] == [w for w in y.split() if w not in small]


def without_next_number(s: str) -> str:
    """'... of uploaded files. [1] 5.1.' -> '... of uploaded files. [1]': page text has no line breaks left, so the number
    of the next heading ends up at the end of the passage before it. Renumbered headings are not a change worth telling."""
    return NEXT_NUMBER.sub("", s)


def turned(old: str, new: str) -> str:
    """Why a reworded sentence matters: "meaning" ("is disabled" / "is enabled", "may" / "must"), "number" (another
    figure, date or version), or "" when only the wording is different."""
    x, y = (_key(APPENDIX.sub(" ", without_next_number(s))) for s in (old, new))
    if set(x.split()) & TURNS != set(y.split()) & TURNS:
        return "meaning"
    return "number" if _numbers(x) != _numbers(y) else ""


def content_words(s: str) -> list[str]:
    return [w for w in words(s) if w not in STOP and (len(w) > 2 or w.isdigit())]


def sentences(text: str, limit: int = MAX_SENTENCES) -> list[str]:
    """Real sentences of a page, in order. Menus, headings and other fragments are left out."""
    out = _sentences(text, limit, _english)
    if len(out) < 3:
        every = words(text)
        if sum(w in FUNCTION for w in every) < 0.1 * len(every):          # perhaps a page in another language
            out = max(out, _sentences(text, limit, _any_language), key=len)
    return out


def _english(s: str, w: list[str]) -> bool:
    return sum(x.strip(".,;:()\"'").lower() in FUNCTION for x in w) >= 2 and sum(x[:1].islower() for x in w) >= 0.4 * len(w)


def _any_language(s: str, w: list[str]) -> bool:
    return sum(x[:1].isupper() for x in w) <= 0.5 * len(w) and not re.search(r"\d\.\d+\.?$", s)


def _sentences(text: str, limit: int, is_prose) -> list[str]:
    out, seen = [], set()
    for block in BREAK.split(squash(text)):
        parts, buf = END.split(block), ""
        for p in parts:
            buf = f"{buf} {p}".strip() if buf else p.strip()
            if ABBREV.search(buf):          # "e.g. The ..." is not the end of a sentence
                continue
            s, buf = _without_heading(buf), ""
            w = s.split()
            if not 5 <= len(w) <= 70 or not s[-1:] in ".!?:\"')”’।。！？" or NOISE.search(s) or _is_code(w) \
                    or not is_prose(s, w):
                continue
            key = _key(s)
            if key in seen:
                continue
            seen.add(key)
            out.append(s)
            if len(out) >= limit:
                return out
    return out


def lead(text: str, title: str = "", max_chars: int = LEAD_CHARS, sents: list[str] | None = None) -> str:
    """The first real sentences of a page: enough to say what it is about."""
    sents = sentences(text) if sents is None else sents
    out = ""
    for s in sents:
        if out and len(out) + len(s) + 1 > max_chars:
            break
        out = f"{out} {s}".strip()
    if len(out) < 80:                       # hardly any full sentences (a list, a table, a very short page)
        t = squash(text)
        if title and t.startswith(squash(title)):
            t = t[len(squash(title)):].lstrip(" -|:")
        out = t
    return clip(out, max_chars)


def clip(s: str, n: int) -> str:
    """At most n characters, cut at a word."""
    s = squash(s)
    if len(s) <= n:
        return s
    return s[:n].rsplit(" ", 1)[0].rstrip(" ,;:-") + " ..."


def _numbers(s: str) -> set[str]:
    return set(re.findall(r"\d+(?:[.,]\d+)*", s or ""))


def page_facts(title: str, text: str) -> dict:
    return {"title": clip(title, 160), "lead": lead(text, title)}


def compare_pages(old_title: str, old_text: str, new_title: str, new_text: str, focus: str = "",
                  max_items: int = 2) -> dict:
    """focus: the link's text and the sentence around it in the document (what the reader needs the page for)."""
    a, b = sentences(old_text), sentences(new_text)
    na, nb = [_key(s) for s in a], [_key(s) for s in b]
    in_b, in_a = set(nb), set(na)
    # A page longer than the cap is cut off, so its tail cannot be called "removed" or "added": only look up to the
    # last sentence the two pages share.
    stop_a, stop_b = len(a), len(b)
    if len(new_text or "") >= TEXT_CAP - 50:
        stop_a = max((i for i, s in enumerate(na) if s in in_b), default=-1) + 1 or len(a)
    if len(old_text or "") >= TEXT_CAP - 50:
        stop_b = max((i for i, s in enumerate(nb) if s in in_a), default=-1) + 1 or len(b)
    only_a = [i for i in range(stop_a) if na[i] not in in_b]
    only_b = [i for i in range(stop_b) if nb[i] not in in_a]

    fw = set(content_words(focus))

    def weight(i: int, sents: list[str]) -> float:
        """Prefer sentences near the top of the page and those about what the document is pointing to."""
        w = set(content_words(sents[i]))
        return 2.0 * len(w & fw) / (len(fw) or 1) + 1.0 / (1 + i / 8)

    # the same sentence with other wording
    wa, wb = {i: na[i].split() for i in only_a}, {j: nb[j].split() for j in only_b}
    pairs = []
    for i in only_a:
        sa = set(wa[i])
        for j in only_b:
            sb = set(wb[j])
            if not sa or not sb or len(sa & sb) / len(sa | sb) < 0.4:
                continue
            r = SequenceMatcher(None, wa[i], wb[j], autojunk=False).ratio()
            if r >= 0.6:
                pairs.append((r, i, j))
    pairs.sort(reverse=True)
    used_a, used_b, changed, equal = set(), set(), [], 0
    for r, i, j in pairs:
        if i in used_a or j in used_b:
            continue
        used_a.add(i)
        used_b.add(j)
        if _same(na[i], nb[j]):
            equal += 1
            continue
        changed.append((weight(i, a) + {"meaning": 1.5, "number": 1.0}.get(turned(a[i], b[j]), 0), a[i], b[j]))
    changed.sort(key=lambda x: -x[0])
    removed = sorted((i for i in only_a if i not in used_a), key=lambda i: -weight(i, a))
    added = sorted((j for j in only_b if j not in used_b), key=lambda j: -weight(j, b))

    kept = None
    if stop_a >= 3:
        same = sum(na[i] in in_b for i in range(stop_a)) + equal
        kept = round((same + 0.5 * len(changed)) / stop_a, 2)
    return {
        "old": {"title": clip(old_title, 160), "lead": lead(old_text, old_title, sents=a)},
        "new": {"title": clip(new_title, 160), "lead": lead(new_text, new_title, sents=b)},
        "kept": kept,
        "counts": [stop_a, stop_b],
        "changed": [[clip(x, 260), clip(y, 260)] for _, x, y in changed[:max_items]],
        "removed": [clip(a[i], 220) for i in removed[:max_items]],
        "added": [clip(b[j], 220) for j in added[:max_items]],
    }
