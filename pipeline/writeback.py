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
    return dt.datetime.now().isoformat(timespec="seconds")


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


# ---------------------------------------------------------------- apply

def apply_changes(run_dir: Path, approved: list[dict]) -> list[dict]:
    """approved: [{doc_path, old_raw, new_url, key, source, score, bucket, evidence, reviewer}]"""
    out_dir = run_dir / "fixed"
    bak_dir = run_dir / "backup"
    out_dir.mkdir(parents=True, exist_ok=True)
    bak_dir.mkdir(parents=True, exist_ok=True)
    by_doc: dict[str, list[dict]] = {}
    for a in approved:
        by_doc.setdefault(a["doc_path"], []).append(a)

    log = []
    for doc_path, items in by_doc.items():
        src = Path(doc_path)
        backup = bak_dir / src.name
        if not backup.exists():
            shutil.copy2(src, backup)
        dst = out_dir / (src.stem + ".fixed" + src.suffix)
        mapping = {}
        for it in items:
            if it.get("clickable"):
                mapping[it["old_raw"]] = it["new_url"]
        before = sha(src)
        counts = {}
        error = ""
        try:
            if mapping:
                counts = (fix_docx if src.suffix.lower() == ".docx" else fix_pdf)(src, dst, mapping)
        except Exception as e:
            error = f"{type(e).__name__}: {e}"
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
                "time": now(), "file": src.name, "location": it.get("location", ""),
                "old_url": it["old_raw"], "new_url": it["new_url"],
                "candidate_source": it.get("source", ""), "score": it.get("score", ""),
                "decision": it.get("bucket", ""), "approved_by": it.get("reviewer", "reviewer"),
                "evidence": it.get("evidence", ""), "hash_before": before[:16],
                "hash_after": after[:16] if status == "applied" else "",
                "backup": str(backup.name), "output": dst.name if status == "applied" else "",
                "status": status,
            })
    write_log(run_dir, log)
    return log


def write_log(run_dir: Path, rows: list[dict]):
    path = run_dir / "change_log.csv"
    new = not path.exists()
    if not rows:
        return
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        if new:
            w.writeheader()
        w.writerows(rows)


# ---------------------------------------------------------------- Excel report

GROUP_FILL = {"ok": "D9F2E3", "broken": "F9D6D5", "wrong": "FCE8C8", "unknown": "E3E6EA"}


def write_report(run_dir: Path, state: dict) -> Path:
    wb = Workbook()
    ws = wb.active
    ws.title = "All links"
    hdr = ["File", "Location", "Link", "Clickable", "Status", "Why", "Final address", "Times used"]
    ws.append(hdr)
    for occ in state["occurrences"]:
        r = state["results"].get(occ["key"], {})
        ws.append([occ["doc_name"], occ["location"], occ["raw_url"], "yes" if occ["clickable"] else "no (text)",
                   r.get("name", ""), r.get("rule", ""), r.get("final_url", ""),
                   state["counts"].get(occ["key"], 1)])
        fill = GROUP_FILL.get(r.get("group", ""), "FFFFFF")
        ws.cell(ws.max_row, 5).fill = PatternFill("solid", fgColor=fill)

    rv = wb.create_sheet("Review")
    rh = ["Key", "Broken link", "Status", "Suggested replacement", "Where it came from", "Score",
          "Title match", "Text match", "Decision", "Approve (Y/N)", "Override URL", "Reviewer"]
    rv.append(rh)
    dv = DataValidation(type="list", formula1='"Y,N"', allow_blank=True)
    rv.add_data_validation(dv)
    for key, rem in state["remedies"].items():
        r = state["results"][key]
        best = rem["candidates"][0] if rem["candidates"] else {}
        rv.append([key, r["url"], r["name"], best.get("url", ""), best.get("source_name", ""),
                   best.get("score", ""), best.get("title_sim", ""), best.get("text_sim", ""),
                   rem["decision"], "Y" if rem["decision"] == "AUTO" else "", "", ""])
        dv.add(f"J{rv.max_row}")

    for sheet in (ws, rv):
        for c in sheet[1]:
            c.font = Font(bold=True, color="FFFFFF")
            c.fill = PatternFill("solid", fgColor="1F2A44")
            c.alignment = Alignment(vertical="center")
        for col in sheet.columns:
            width = min(60, max(10, max(len(str(c.value or "")) for c in col) + 2))
            sheet.column_dimensions[col[0].column_letter].width = width
        sheet.freeze_panes = "A2"
    path = run_dir / "link_report.xlsx"
    wb.save(path)
    return path
