"""Part 1: crawl a folder and extract every link from PDF, Word, PowerPoint, Excel, HTML and Markdown files."""
from __future__ import annotations

import datetime as dt
import hashlib
import re
from dataclasses import dataclass, field, asdict
from pathlib import Path, PurePath
from urllib.parse import urlsplit, urlunsplit

import pymupdf  # PyMuPDF
import docx
from docx.opc.exceptions import PackageNotFoundError
import zipfile
import xml.etree.ElementTree  # noqa: F401  (used by the PowerPoint reader)

SUPPORTED = {".pdf", ".docx", ".pptx", ".xlsx", ".html", ".htm", ".md", ".markdown"}

# Plain-text URL pattern: http(s)://... or www....
URL_RE = re.compile(r"(?:https?://|www\.)[^\s<>\"'{}|\\^`\[\]]+", re.I)
TRAIL = ".,;:!?'\"*"
# "//cdn.example.com/a" in a web page or Markdown is a web address without its scheme. In a Word file the same text would
# be a Windows file server, and "//files01/docs" (no dot) is one everywhere.
NO_SCHEME = re.compile(r"//[\w-]+(\.[\w-]+)+(:\d+)?(/|$)")
WEB_TEXT = (".html", ".htm", ".md", ".markdown")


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
        port = p.port
    except ValueError:         # "http://[x" or a port that is not a number
        return u
    if not p.scheme or not p.netloc:
        return u
    host = (p.hostname or "").lower()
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
    u = "https:" + raw if NO_SCHEME.match(raw) and doc.path.lower().endswith(WEB_TEXT) else raw
    kind = link_type(u)
    return Occurrence(
        doc_path=doc.path, doc_name=doc.name, location=location, raw_url=raw,
        url=fetchable(u), key=normalize(u) if kind == "web" else raw,
        anchor_text=squash(anchor), context=squash(ctx), source=source,
        clickable=clickable, link_type=kind,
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


# ---------------------------------------------------------------- PowerPoint

_NS_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
_NS_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_NS_REL = "http://schemas.openxmlformats.org/package/2006/relationships"


def _rels(z: zipfile.ZipFile, part: str) -> dict[str, str]:
    """rId -> external Target for one OOXML part (e.g. ppt/slides/slide1.xml)."""
    import xml.etree.ElementTree as ET
    folder, name = part.rsplit("/", 1)
    rp = f"{folder}/_rels/{name}.rels"
    if rp not in z.namelist():
        return {}
    out = {}
    for r in ET.fromstring(z.read(rp)).iter(f"{{{_NS_REL}}}Relationship"):
        if r.get("TargetMode") == "External" and r.get("Type", "").endswith("/hyperlink"):
            out[r.get("Id")] = r.get("Target", "")
    return out


def extract_pptx(path: Path, doc: Document):
    import xml.etree.ElementTree as ET
    try:
        z = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError):
        doc.status = "corrupt"
        return
    with z:
        try:
            core = ET.fromstring(z.read("docProps/core.xml"))
            t = core.find("{http://purl.org/dc/elements/1.1/}title")
            doc.title = (t.text or "") if t is not None else ""
            c = core.find("{http://purl.org/dc/terms/}created")
            if c is not None and c.text:
                doc.doc_date = re.sub(r"\D", "", c.text)[:8]
        except (KeyError, ET.ParseError):
            pass
        slides = sorted((n for n in z.namelist() if re.match(r"ppt/(slides/slide|notesSlides/notesSlide)\d+\.xml$", n)),
                        key=lambda n: ("notes" in n, int(re.search(r"(\d+)\.xml$", n).group(1))))
        doc.pages = sum(1 for n in slides if "notes" not in n)
        for part in slides:
            rels = _rels(z, part)
            root = ET.fromstring(z.read(part))
            num = re.search(r"(\d+)\.xml$", part).group(1)
            loc = f"slide {num}" + (" notes" if "notes" in part else "")
            for para in root.iter(f"{{{_NS_A}}}p"):
                ptext = "".join(t.text or "" for t in para.iter(f"{{{_NS_A}}}t"))
                linked = set()
                for run in para.iter(f"{{{_NS_A}}}r"):
                    h = run.find(f"{{{_NS_A}}}rPr/{{{_NS_A}}}hlinkClick")
                    url = rels.get(h.get(f"{{{_NS_R}}}id"), "") if h is not None else ""
                    if url:
                        anchor = "".join(t.text or "" for t in run.iter(f"{{{_NS_A}}}t"))
                        doc.links.append(make_occ(doc, loc, url, anchor, ptext, "hyperlink", True))
                        linked.add(normalize(url))
                for u, ctx, _ in find_plain_urls(ptext):
                    if normalize(u) not in linked:
                        doc.links.append(make_occ(doc, loc, u, "", ctx, "plain_text", False))
            # links on a whole shape or picture (no text run) - anchor is the shape's name
            for nv in root.iter():
                if nv.tag.endswith("}cNvPr"):
                    h = nv.find(f"{{{_NS_A}}}hlinkClick")
                    url = rels.get(h.get(f"{{{_NS_R}}}id"), "") if h is not None else ""
                    if url:
                        doc.links.append(make_occ(doc, loc, url, nv.get("descr") or nv.get("name") or "",
                                                  nv.get("descr") or "", "shape_link", True))


# ---------------------------------------------------------------- Excel

HYPERLINK_FORMULA = re.compile(r'^=\s*HYPERLINK\(\s*"([^"]+)"(?:\s*[,;]\s*"([^"]*)")?', re.I)


def extract_xlsx(path: Path, doc: Document):
    import openpyxl
    try:
        wb = openpyxl.load_workbook(path, read_only=False, data_only=False)
    except Exception:
        doc.status = "corrupt"
        return
    doc.title = wb.properties.title or ""
    if wb.properties.created:
        doc.doc_date = wb.properties.created.strftime("%Y%m%d")
    doc.pages = len(wb.worksheets)
    for ws in wb.worksheets:
        for row in ws.iter_rows():
            for cell in row:
                v = cell.value
                loc = f"sheet {ws.title} cell {cell.coordinate}"
                linked = set()
                if cell.hyperlink is not None and cell.hyperlink.target:
                    url = cell.hyperlink.target
                    doc.links.append(make_occ(doc, loc, url, str(v or ""), f"{ws.title}: {v or ''}", "hyperlink", True))
                    linked.add(normalize(url))
                if isinstance(v, str):
                    m = HYPERLINK_FORMULA.match(v)
                    if m and normalize(m.group(1)) not in linked:
                        doc.links.append(make_occ(doc, loc, m.group(1), m.group(2) or "", f"{ws.title}: {m.group(2) or ''}",
                                                  "formula", True))
                        linked.add(normalize(m.group(1)))
                    elif not m:
                        for u, ctx, _ in find_plain_urls(v):
                            if normalize(u) not in linked:
                                doc.links.append(make_occ(doc, loc, u, "", ctx, "plain_text", False))
    wb.close()


# ---------------------------------------------------------------- HTML

def extract_html(path: Path, doc: Document):
    from bs4 import BeautifulSoup
    raw = path.read_text(encoding="utf-8", errors="replace")
    soup = BeautifulSoup(raw, "html.parser")
    doc.title = soup.title.get_text(" ", strip=True) if soup.title else ""
    for n, a in enumerate(soup.find_all("a", href=True), start=1):
        href = a["href"].strip()
        if not href or href.startswith(("#", "javascript:")):
            continue
        block = a.find_parent(["p", "li", "td", "div", "section"]) or a.parent
        ctx = squash(block.get_text(" ")) if block else ""
        doc.links.append(make_occ(doc, f"link {n}", href, a.get_text(" ", strip=True), ctx[:400], "href", True))


# ---------------------------------------------------------------- Markdown / text

MD_LINK = re.compile(r"\[([^\]]*)\]\(\s*<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\s*\)")
MD_REF = re.compile(r"^\s*\[([^\]]+)\]:\s*<?(\S+?)>?(?:\s+.*)?$", re.M)


def extract_text(path: Path, doc: Document):
    """Markdown and plain text are text: every URL in them can be rewritten safely, so all count as clickable."""
    text = path.read_text(encoding="utf-8", errors="replace")
    md = path.suffix.lower() in (".md", ".markdown")
    if md:
        h = re.search(r"^#\s+(.+)$", text, re.M)
        doc.title = h.group(1).strip() if h else ""
    line_starts = [0] + [m.end() for m in re.finditer(r"\n", text)]

    def line_of(pos):
        import bisect
        return bisect.bisect_right(line_starts, pos)

    taken = []
    if md:
        for m in list(MD_LINK.finditer(text)) + list(MD_REF.finditer(text)):
            url = m.group(2)
            if url.startswith("#"):
                continue
            doc.links.append(make_occ(doc, f"line {line_of(m.start())}", url, m.group(1),
                                      context_around(text, m.start(), m.end()), "markdown_link", True))
            taken.append((m.start(), m.end()))
    for m in URL_RE.finditer(text):
        if any(a <= m.start() < b for a, b in taken):
            continue
        u = clean_url(m.group(0))
        if len(u) > 8:
            doc.links.append(make_occ(doc, f"line {line_of(m.start())}", u, "",
                                      context_around(text, m.start(), m.end()), "plain_text", True))


EXTRACTORS = {".pdf": extract_pdf, ".docx": extract_docx, ".pptx": extract_pptx, ".xlsx": extract_xlsx,
              ".html": extract_html, ".htm": extract_html, ".md": extract_text, ".markdown": extract_text,
              ".txt": extract_text}


# ---------------------------------------------------------------- crawl

def wanted(rel: PurePath) -> bool:
    """Is this a document to scan? rel: its path below the scanned folder."""
    return (rel.suffix.lower() in SUPPORTED and not rel.name.startswith(("~$", ".~lock"))
            and not any(part.startswith(".") for part in rel.parts)
            and ".fixed" not in rel.stem and "_backup" not in rel.parts)


def list_files(root: Path) -> list[Path]:
    root = Path(root)
    return sorted(p for p in root.rglob("*") if wanted(p.relative_to(root)) and p.is_file())


def extract_file(path: Path | str) -> Document:
    """Extract one file. Never raises: a bad file comes back with a status instead."""
    path = Path(path)
    doc = Document(path=str(path), name=path.name, doc_type=path.suffix.lower()[1:])
    try:
        doc.sha256 = sha256(path)
        mtime_date = dt.datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y%m%d")
        EXTRACTORS[path.suffix.lower()](path, doc)
        doc.doc_date = doc.doc_date or mtime_date
    except PermissionError:
        doc.status = "locked"
    except Exception:  # never let one file stop the run
        doc.status = "corrupt"
    return doc


def doc_from_dict(d: dict) -> Document:
    links = [Occurrence(**o) for o in d.get("links_full", [])]
    doc = Document(**{k: v for k, v in d.items() if k not in ("links", "links_full")})
    doc.links = links
    return doc


def doc_to_cache(doc: Document) -> dict:
    d = asdict(doc)
    d["links_full"] = d.pop("links")
    return d


def crawl(root: Path, cache=None, workers: int = 1):
    """Yield Document objects (with links) for every supported file under root.

    cache: optional pipeline.linkdb.LinkDB. Files whose size and modified time have not changed since the
    last scan are not opened again (their links come from the cache), which is what makes repeat scans of a
    large repository cheap. workers > 1 extracts files in parallel processes.
    """
    files = list_files(root)
    todo = []
    for path in files:
        if cache is not None:
            try:
                st = path.stat()
            except FileNotFoundError:        # deleted since the folder was listed
                continue
            hit = cache.get_doc(str(path), st.st_size, st.st_mtime_ns)
            if hit is not None:
                yield doc_from_dict(hit)
                continue
        todo.append(path)

    def store(doc):
        if cache is not None and doc.status == "ok" and Path(doc.path).exists():
            st = Path(doc.path).stat()
            cache.put_doc(doc.path, st.st_size, st.st_mtime_ns, doc_to_cache(doc))
        return doc

    if workers > 1 and len(todo) > 4:
        from concurrent.futures import ProcessPoolExecutor
        with ProcessPoolExecutor(workers) as ex:
            for doc in ex.map(extract_file, todo, chunksize=8):
                yield store(doc)
    else:
        for path in todo:
            yield store(extract_file(path))
