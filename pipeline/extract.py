"""Part 1: crawl a folder and extract every link from PDF and DOCX files."""
from __future__ import annotations

import datetime as dt
import hashlib
import re
from dataclasses import dataclass, field, asdict
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import pymupdf  # PyMuPDF
import docx
from docx.opc.exceptions import PackageNotFoundError
import zipfile

SUPPORTED = {".pdf", ".docx"}

# Plain-text URL pattern: http(s)://... or www....
URL_RE = re.compile(r"(?:https?://|www\.)[^\s<>\"'{}|\\^`\[\]]+", re.I)
TRAIL = ".,;:!?'\"*"


@dataclass
class Occurrence:
    doc_path: str
    doc_name: str
    location: str          # "page 3" / "paragraph 12" / "table" ...
    raw_url: str
    url: str               # fetchable form (scheme added)
    key: str               # normalized key used for grouping
    anchor_text: str
    context: str
    source: str            # annotation / hyperlink / field_code / plain_text
    clickable: bool
    link_type: str         # web / local_file / mailto / internal / other

    def to_dict(self):
        return asdict(self)


@dataclass
class Document:
    path: str
    name: str
    doc_type: str
    sha256: str = ""
    title: str = ""
    doc_date: str = ""      # YYYYMMDD
    status: str = "ok"      # ok / corrupt / encrypted / needs_ocr / locked
    pages: int = 0
    links: list = field(default_factory=list)

    def to_dict(self):
        d = asdict(self)
        d["links"] = len(self.links)
        return d


# ---------------------------------------------------------------- helpers

def clean_url(u: str) -> str:
    u = u.strip().replace("­", "").replace("​", "")
    while u and u[-1] in TRAIL:
        u = u[:-1]
    # keep a closing bracket only if balanced
    while u.endswith(")") and u.count("(") < u.count(")"):
        u = u[:-1]
    return u


def link_type(u: str) -> str:
    lu = u.lower()
    if lu.startswith("mailto:"):
        return "mailto"
    if lu.startswith("#"):
        return "internal"
    if lu.startswith(("http://", "https://", "www.")):
        return "web"
    if lu.startswith("file:") or not re.match(r"^[a-z][a-z0-9+.-]*:", lu):
        return "local_file"
    return "other"


def fetchable(u: str) -> str:
    if u.lower().startswith("www."):
        return "http://" + u  # old documents: let the site redirect to https
    return u


def normalize(u: str) -> str:
    """Grouping key: lower-case scheme+host, drop default port and #fragment."""
    u = fetchable(u)
    try:
        p = urlsplit(u)
    except ValueError:
        return u
    if not p.scheme or not p.netloc:
        return u
    host = (p.hostname or "").lower()
    port = p.port
    netloc = host
    if port and not ((p.scheme == "http" and port == 80) or (p.scheme == "https" and port == 443)):
        netloc = f"{host}:{port}"
    path = p.path or "/"
    return urlunsplit((p.scheme.lower(), netloc, path, p.query, ""))


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def squash(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip()


def context_around(text: str, start: int, end: int, width: int = 160) -> str:
    a = max(0, start - width)
    b = min(len(text), end + width)
    return squash(("…" if a else "") + text[a:b] + ("…" if b < len(text) else ""))


def rejoin_broken_urls(text: str) -> str:
    """Join URLs that were split across two lines (ends with - / . _ ? = &)."""
    # only join when the next line starts with a URL-looking piece (has - / . _ = ? & or a digit),
    # so "…/  \n For more…" is not glued together
    pat = re.compile(r"((?:https?://|www\.)\S*[-/._?=&])\n(?=[A-Za-z0-9~%]*[-/._=?&0-9][^\s]*(?:\s|$))")
    prev = None
    while prev != text:
        prev = text
        text = pat.sub(r"\1", text)
    return text


def find_plain_urls(text: str):
    text = rejoin_broken_urls(text)
    for m in URL_RE.finditer(text):
        u = clean_url(m.group(0))
        if len(u) > 8:
            yield u, context_around(text, m.start(), m.end()), m


def make_occ(doc: Document, location, raw, anchor, ctx, source, clickable) -> Occurrence:
    return Occurrence(
        doc_path=doc.path, doc_name=doc.name, location=location, raw_url=raw,
        url=fetchable(raw), key=normalize(raw) if link_type(raw) == "web" else raw,
        anchor_text=squash(anchor), context=squash(ctx), source=source,
        clickable=clickable, link_type=link_type(raw),
    )


# ---------------------------------------------------------------- PDF

def parse_pdf_date(s: str) -> str:
    m = re.search(r"(\d{8})", s or "")
    return m.group(1) if m else ""


def extract_pdf(path: Path, doc: Document):
    try:
        pdf = pymupdf.open(path)
    except Exception:
        doc.status = "corrupt"
        return
    if pdf.needs_pass:
        doc.status = "encrypted"
        return
    meta = pdf.metadata or {}
    doc.title = meta.get("title") or ""
    doc.doc_date = parse_pdf_date(meta.get("creationDate", ""))
    doc.pages = pdf.page_count
    any_text = False
    for pno, page in enumerate(pdf, start=1):
        text = page.get_text("text")
        if text.strip():
            any_text = True
        words = page.get_text("words")
        annotated = set()
        for ln in page.get_links():
            uri = ln.get("uri")
            if not uri:
                continue
            r = ln["from"]
            anchor = " ".join(
                w[4] for w in words
                if r.x0 <= (w[0] + w[2]) / 2 <= r.x1 and r.y0 <= (w[1] + w[3]) / 2 <= r.y1
            )
            ctx = anchor
            if anchor:
                i = text.find(anchor.split(" ")[0])
                if i >= 0:
                    ctx = context_around(text, i, i + len(anchor))
            doc.links.append(make_occ(doc, f"page {pno}", uri, anchor, ctx, "annotation", True))
            annotated.add(normalize(uri))
        for u, ctx, _ in find_plain_urls(text):
            if normalize(u) in annotated:
                continue
            doc.links.append(make_occ(doc, f"page {pno}", u, "", ctx, "plain_text", False))
    if not any_text:
        doc.status = "needs_ocr"
    pdf.close()


# ---------------------------------------------------------------- DOCX

FIELD_RE = re.compile(r'HYPERLINK\s+"([^"]+)"')


def iter_paragraphs(container, label):
    for i, p in enumerate(container.paragraphs, start=1):
        yield f"{label} paragraph {i}", p
    for t in getattr(container, "tables", []):
        for row in t.rows:
            for cell in row.cells:
                yield from iter_paragraphs(cell, "table")


def extract_docx(path: Path, doc: Document):
    try:
        d = docx.Document(str(path))
    except (PackageNotFoundError, zipfile.BadZipFile, KeyError, ValueError):
        doc.status = "corrupt"
        return
    cp = d.core_properties
    doc.title = cp.title or ""
    if cp.created:
        doc.doc_date = cp.created.strftime("%Y%m%d")
    parts = [("body", d)]
    for s in d.sections:
        parts += [("header", s.header), ("footer", s.footer)]
    seen_paras = set()
    for label, part in parts:
        for loc, p in iter_paragraphs(part, label):
            if p._p in seen_paras:   # headers/footers can be shared between sections
                continue
            seen_paras.add(p._p)
            ptext = p.text
            linked = set()
            for h in p.hyperlinks:
                addr = h.address or ""
                if not addr:
                    continue  # internal bookmark
                url = addr + (("#" + h.fragment) if h.fragment else "")
                doc.links.append(make_occ(doc, loc.replace("body ", ""), url, h.text, ptext, "hyperlink", True))
                linked.add(normalize(url))
            for m in FIELD_RE.finditer(p._p.xml):
                u = m.group(1)
                if normalize(u) not in linked:
                    doc.links.append(make_occ(doc, loc.replace("body ", ""), u, "", ptext, "field_code", True))
                    linked.add(normalize(u))
            for u, ctx, _ in find_plain_urls(ptext):
                if normalize(u) in linked:
                    continue
                doc.links.append(make_occ(doc, loc.replace("body ", ""), u, "", ptext, "plain_text", False))


# ---------------------------------------------------------------- crawl

def crawl(root: Path):
    """Yield Document objects (with links) for every supported file under root."""
    root = Path(root)
    files = sorted(
        p for p in root.rglob("*")
        if p.is_file() and p.suffix.lower() in SUPPORTED
        and not p.name.startswith(("~$", ".~lock"))
        and not any(part.startswith(".") for part in p.relative_to(root).parts)
        and ".fixed" not in p.stem and "_backup" not in p.parts
    )
    for path in files:
        doc = Document(path=str(path), name=path.name, doc_type=path.suffix.lower()[1:])
        try:
            doc.sha256 = sha256(path)
            if not doc.doc_date:
                doc.doc_date = dt.datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y%m%d")
            mtime_date = doc.doc_date
            doc.doc_date = ""
            if doc.doc_type == "pdf":
                extract_pdf(path, doc)
            else:
                extract_docx(path, doc)
            doc.doc_date = doc.doc_date or mtime_date
        except PermissionError:
            doc.status = "locked"
        except Exception as e:  # never let one file stop the run
            doc.status = f"corrupt"
        yield doc
