"""Parts 5-6: write approved fixes into new copies, keep backups, log every change."""
from __future__ import annotations

import csv
import datetime as dt
import hashlib
import json
import re
import shutil
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

import pymupdf
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment
from openpyxl.worksheet.datavalidation import DataValidation


def sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def now() -> str:
    """The local time with its distance from UTC: the server can be in another time zone than the person who reads it."""
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


# ---------------------------------------------------------------- DOCX

def _xml_variants(u: str) -> list[str]:
    return list(dict.fromkeys([u, escape(u), escape(u, {'"': "&quot;"})]))


def fix_docx(src: Path, dst: Path, mapping: dict[str, str]) -> dict[str, int]:
    """Change hyperlink targets in every *.rels part and HYPERLINK field codes.
    Text and formatting are untouched: only the stored address changes."""
    counts = {old: 0 for old in mapping}
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename.startswith("word/") and (item.filename.endswith(".rels") or item.filename.endswith(".xml")):
                s = data.decode("utf-8")
                for old, new in mapping.items():
                    for o, n in zip(_xml_variants(old), _xml_variants(new)):
                        if item.filename.endswith(".rels"):
                            pat = f'Target="{o}"'
                            c = s.count(pat)
                            if c:
                                s = s.replace(pat, f'Target="{n}"')
                                counts[old] += c
                        else:
                            pat = f'HYPERLINK "{o}"'
                            c = s.count(pat)
                            if c:
                                s = s.replace(pat, f'HYPERLINK "{n}"')
                                counts[old] += c
                data = s.encode("utf-8")
            zout.writestr(item, data)
    # sanity check: the result must still open
    import docx
    docx.Document(str(dst))
    return counts


# ---------------------------------------------------------------- PDF

def fix_pdf(src: Path, dst: Path, mapping: dict[str, str]) -> dict[str, int]:
    """Update clickable link targets. Plain-text URLs are reported, not rewritten."""
    counts = {old: 0 for old in mapping}
    doc = pymupdf.open(src)
    for page in doc:
        for ln in page.get_links():
            uri = ln.get("uri")
            if uri in mapping:
                ln["uri"] = mapping[uri]
                page.update_link(ln)
                counts[uri] += 1
    doc.save(dst, garbage=3, deflate=True)
    doc.close()
    return counts


# ---------------------------------------------------------------- PowerPoint / Excel

def fix_ooxml(src: Path, dst: Path, mapping: dict[str, str], prefix: str) -> dict[str, int]:
    """Change external hyperlink targets in the *.rels parts of a .pptx (prefix 'ppt/') or .xlsx ('xl/'),
    plus HYPERLINK("...") formulas in Excel sheets. Text and formatting are untouched."""
    counts = {old: 0 for old in mapping}
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            name = item.filename
            if name.startswith(prefix) and (name.endswith(".rels") or (prefix == "xl/" and name.endswith(".xml"))):
                s = data.decode("utf-8")
                for old, new in mapping.items():
                    for o, n in zip(_xml_variants(old), _xml_variants(new)):
                        pats = ([(f'Target="{o}"', f'Target="{n}"')] if name.endswith(".rels") else
                                [(f'HYPERLINK("{o}"', f'HYPERLINK("{n}"'),
                                 (f'HYPERLINK(&quot;{o}&quot;', f'HYPERLINK(&quot;{n}&quot;')])
                        for a, b in pats:
                            c = s.count(a)
                            if c:
                                s = s.replace(a, b)
                                counts[old] += c
                data = s.encode("utf-8")
            zout.writestr(item, data)
    # sanity check: the result must still open
    if prefix == "xl/":
        import openpyxl
        openpyxl.load_workbook(dst).close()
    else:
        import xml.etree.ElementTree as ET
        with zipfile.ZipFile(dst) as z:
            for n in z.namelist():
                if n.endswith((".xml", ".rels")):
                    ET.fromstring(z.read(n))
    return counts


# ---------------------------------------------------------------- HTML / Markdown / text

def fix_html(src: Path, dst: Path, mapping: dict[str, str]) -> dict[str, int]:
    """Change href="..." values only; everything else in the file is copied byte for byte."""
    import html as _html
    s = src.read_text(encoding="utf-8", errors="surrogateescape")
    counts = {old: 0 for old in mapping}
    for old, new in mapping.items():
        for o in dict.fromkeys([old, _html.escape(old, quote=True), old.replace("&", "&amp;")]):
            n = _html.escape(new, quote=True)
            for q in ('"', "'"):
                pat = re.compile(r'(href\s*=\s*' + q + r')' + re.escape(o) + q, re.I)
                s, c = pat.subn(lambda m: m.group(1) + n + q, s)
                counts[old] += c
    dst.write_text(s, encoding="utf-8", errors="surrogateescape")
    return counts


_URL_END = r"(?=$|[\s)\]>\"'<]|[.,;:!?]+(?:$|\s))"


def fix_text(src: Path, dst: Path, mapping: dict[str, str]) -> dict[str, int]:
    """Markdown / plain text: replace the exact address wherever it appears as a whole URL
    (so fixing http://x.org/a never touches http://x.org/a/b)."""
    s = src.read_text(encoding="utf-8", errors="surrogateescape")
    counts = {old: 0 for old in mapping}
    for old, new in mapping.items():
        pat = re.compile(r"(?<![\w/.:-])" + re.escape(old) + _URL_END)
        s, c = pat.subn(lambda m: new, s)
        counts[old] += c
    dst.write_text(s, encoding="utf-8", errors="surrogateescape")
    return counts


def fixer_for(suffix: str):
    suffix = suffix.lower()
    return {
        ".docx": fix_docx,
        ".pdf": fix_pdf,
        ".pptx": lambda a, b, m: fix_ooxml(a, b, m, "ppt/"),
        ".xlsx": lambda a, b, m: fix_ooxml(a, b, m, "xl/"),
        ".html": fix_html, ".htm": fix_html,
        ".md": fix_text, ".markdown": fix_text, ".txt": fix_text,
    }.get(suffix)


# ---------------------------------------------------------------- apply

def _rel_name(src: Path, root: Path | None) -> Path:
    """Where a document's fixed copy and backup go inside the run folder.

    Keeps the document's path below the scanned folder, so hr/policy.md and it/policy.md never land on the same
    file. A document outside the folder (should not happen) gets a short hash of its full path as a parent folder."""
    if root is not None:
        try:
            return src.resolve().relative_to(Path(root).resolve())
        except ValueError:
            pass
    return Path("_outside_" + hashlib.sha1(str(src.resolve()).encode()).hexdigest()[:10]) / src.name


def fixed_name(rel: Path) -> Path:
    return rel.with_name(rel.stem + ".fixed" + rel.suffix)


def load_manifest(run_dir: Path) -> dict:
    """applied.json: every approved change per document, across all rounds of approval.
    {doc_path: {"rel": "...", "original_sha": "...", "mapping": {old_raw: new_url}}}"""
    p = Path(run_dir) / "applied.json"
    if p.exists():
        return json.loads(p.read_text(encoding="utf-8"))
    return {}


def save_manifest(run_dir: Path, manifest: dict):
    p = Path(run_dir) / "applied.json"
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    tmp.replace(p)


def fixed_files(run_dir: Path) -> list[str]:
    """Fixed copies of this run, as paths relative to run_dir/fixed (forward slashes)."""
    out = Path(run_dir) / "fixed"
    if not out.exists():
        return []
    return sorted(p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file())


def apply_changes(run_dir: Path, approved: list[dict], root: Path | None = None) -> list[dict]:
    """approved: [{doc_path, old_raw, new_url, key, source, score, bucket, evidence, reviewer}]

    Every round of approval adds to the earlier ones: the fixed copy is always rebuilt from the untouched backup of
    the original with ALL changes approved so far for that document (a later approval of the same old link wins).
    root: the scanned folder; fixed copies and backups keep the document's path below it."""
    run_dir = Path(run_dir)
    out_dir = run_dir / "fixed"
    bak_dir = run_dir / "backup"
    out_dir.mkdir(parents=True, exist_ok=True)
    bak_dir.mkdir(parents=True, exist_ok=True)
    manifest = load_manifest(run_dir)
    by_doc: dict[str, list[dict]] = {}
    for a in approved:
        by_doc.setdefault(a["doc_path"], []).append(a)

    log = []
    for doc_path, items in by_doc.items():
        src = Path(doc_path)
        entry = manifest.get(doc_path)
        rel = Path(entry["rel"]) if entry else _rel_name(src, root)
        backup, dst = bak_dir / rel, out_dir / fixed_name(rel)
        before, counts, error = "", {}, ""
        if not backup.exists() and not (src.is_file() and src.stat().st_size):
            error = "the document was moved or deleted after the scan; scan again"
        else:
            if not backup.exists():
                backup.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, backup)
            dst.parent.mkdir(parents=True, exist_ok=True)
            if entry is None:
                entry = manifest[doc_path] = {"rel": rel.as_posix(), "original_sha": sha(backup), "mapping": {}}
            mapping = dict(entry["mapping"])
            for it in items:
                if it.get("clickable"):
                    mapping[it["old_raw"]] = it["new_url"]
            before = entry["original_sha"]
            try:
                if mapping:
                    fixer = fixer_for(src.suffix)
                    if fixer is None:
                        raise ValueError(f"no writer for {src.suffix} files")
                    tmp = dst.with_name("~part-" + dst.name)
                    counts = fixer(backup, tmp, mapping)
                    tmp.replace(dst)
            except Exception as e:
                error = f"{type(e).__name__}: {e}"
            if not error:
                entry["mapping"] = mapping
        after = sha(dst) if dst.exists() else ""
        for it in items:
            if not it.get("clickable"):
                status = "reported (plain-text URL, not rewritten)"
            elif error:
                status = "failed: " + error
            elif counts.get(it["old_raw"], 0):
                status = "applied"
            else:
                status = "not found in file"
            log.append({
                "time": now(), "file": rel.as_posix(), "location": it.get("location", ""),
                "old_url": it["old_raw"], "new_url": it["new_url"],
                "candidate_source": it.get("source", ""), "score": it.get("score", ""),
                "decision": it.get("bucket", ""), "approved_by": it.get("reviewer", "reviewer"),
                "evidence": it.get("evidence", ""), "hash_before": before[:16],
                "hash_after": after[:16] if status == "applied" else "",
                "backup": rel.as_posix(), "output": fixed_name(rel).as_posix() if status == "applied" else "",
                "status": status,
            })
    save_manifest(run_dir, manifest)
    write_log(run_dir, log)
    return log


def as_text(v):
    """For a CSV cell: Excel runs text that starts like a formula, and this text comes from documents. The apostrophe
    in front is Excel's own sign for "this is only text"."""
    return "'" + v if isinstance(v, str) and v.startswith(("=", "+", "-", "@", "\t", "\r")) else v


def add_row(sheet, n: int, values: list):
    """Row n of an Excel sheet, where openpyxl would turn text such as "=HYPERLINK(...)" into a live formula."""
    sheet.append(values)
    for i, v in enumerate(values, start=1):
        if isinstance(v, str) and v.startswith("="):
            sheet.cell(n, i).data_type = "s"


def write_log(run_dir: Path, rows: list[dict]):
    path = run_dir / "change_log.csv"
    new = not path.exists()
    if not rows:
        return
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        if new:
            w.writeheader()
        w.writerows({k: as_text(v) for k, v in r.items()} for r in rows)


# ---------------------------------------------------------------- Excel report

GROUP_FILL = {"ok": "D9F2E3", "broken": "F9D6D5", "wrong": "FCE8C8", "unknown": "E3E6EA"}


XLSX_MAX_LINK_ROWS = 200_000   # Excel stops at ~1M rows and gets slow long before; the CSV always has every row


def write_report(run_dir: Path, state: dict) -> Path:
    hdr = ["File", "Location", "Link", "Clickable", "Status", "Why", "Final address", "Times used", "Problem since",
           "New since last scan"]

    def row(occ):
        r = state["results"].get(occ["key"], {})
        return r, [occ["doc_name"], occ["location"], occ["raw_url"], "yes" if occ["clickable"] else "no (text)",
                   r.get("name", ""), r.get("rule", ""), r.get("final_url", ""),
                   state["counts"].get(occ["key"], 1), r.get("problem_since", ""),
                   "yes" if r.get("new_problem") else ""]

    # a document of a connected library is known by its address there, not by where our copy of it is
    place = {d["path"]: d["web_url"] for d in state["documents"] if d.get("web_url")}
    with open(run_dir / "all_links.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["Path"] + hdr)
        for occ in state["occurrences"]:
            w.writerow([as_text(v) for v in (place.get(occ["doc_path"], occ["doc_path"]), *row(occ)[1])])

    wb = Workbook()
    ws = wb.active
    ws.title = "All links"
    ws.append(hdr)
    fills = {g: PatternFill("solid", fgColor=c) for g, c in GROUP_FILL.items()}
    occs = state["occurrences"]
    if len(occs) > XLSX_MAX_LINK_ROWS:
        # big repositories: problems first, and say where the rest is
        occs = sorted(occs, key=lambda o: state["results"].get(o["key"], {}).get("group", "") == "ok")
        occs = occs[:XLSX_MAX_LINK_ROWS]
    for n, occ in enumerate(occs, start=2):
        r, values = row(occ)
        add_row(ws, n, values)
        fill = fills.get(r.get("group", ""))
        if fill is not None:
            ws.cell(n, 5).fill = fill     # (ws.max_row re-scans the sheet on every call: quadratic)
    if len(state["occurrences"]) > XLSX_MAX_LINK_ROWS:
        ws.append([f"Only the first {XLSX_MAX_LINK_ROWS:,} rows (problems first) are shown here; "
                   f"all {len(state['occurrences']):,} are in all_links.csv"])

    rv = wb.create_sheet("Review")
    rh = ["Key", "Broken link", "Status", "Places in files", "Suggested replacement", "Where it came from", "Score",
          "Title match", "Text match", "Decision", "Approve (Y/N)", "Override URL", "Reviewer"]
    rv.append(rh)
    dv = DataValidation(type="list", formula1='"Y,N"', allow_blank=True)
    rv.add_data_validation(dv)
    for n, (key, rem) in enumerate(state["remedies"].items(), start=2):
        r = state["results"][key]
        best = rem["candidates"][0] if rem["candidates"] else {}
        add_row(rv, n, [key, r["url"], r["name"], state["counts"].get(key, 1), best.get("url", ""),
                        best.get("source_name", ""), best.get("score", ""), best.get("title_sim", ""),
                        best.get("text_sim", ""), rem["decision"], "Y" if rem["decision"] == "AUTO" else "", "", ""])
        dv.add(f"K{n}")

    for sheet in (ws, rv):
        for c in sheet[1]:
            c.font = Font(bold=True, color="FFFFFF")
            c.fill = PatternFill("solid", fgColor="1F2A44")
            c.alignment = Alignment(vertical="center")
        # column widths from the first rows only (measuring every cell of a big sheet takes minutes)
        for col in sheet.iter_cols(min_row=1, max_row=min(sheet.max_row, 500)):
            width = min(60, max(10, max(len(str(c.value or "")) for c in col) + 2))
            sheet.column_dimensions[col[0].column_letter].width = width
        sheet.freeze_panes = "A2"
    path = run_dir / "link_report.xlsx"
    wb.save(path)
    return path
