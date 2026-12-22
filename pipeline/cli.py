"""LinkGuard from the command line: for scheduled scans, CI jobs and repositories too big for a browser tab.

  python -m pipeline.cli scan  FOLDER [--out runs] [--private] [--fail-on broken]
  python -m pipeline.cli apply RUN_DIR [--review RUN_DIR/link_report.xlsx] [--auto-only] [--reviewer NAME]
  python -m pipeline.cli replace RUN_DIR [--list] [--file REL]...
  python -m pipeline.cli undo RUN_DIR [--file REL]... [--force]
  python -m pipeline.cli explain RUN_DIR [--no-model]
  python -m pipeline.cli stats

`scan` writes results.json, link_report.xlsx (with a Review sheet) and prints a summary.
A reviewer fills the Review sheet's "Approve (Y/N)" and "Override URL" columns in Excel, then
`apply` writes fixed copies of every affected file and appends to change_log.csv.
`replace` puts those fixed copies into the original files (only files unchanged since the scan; atomic swap);
`undo` puts the originals back. Both are logged in replace_log.csv.
`explain` writes a short plain-English explanation of every suggestion into the Review sheet (`scan --explain` does it
right after the scan). It never fills in or changes a decision.
Exit code of `scan`: 0 = nothing at the --fail-on level, 2 = problems found, 1 = error.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB = ROOT / "workspace" / "linkguard.db"


def _settings() -> dict:
    f = ROOT / "settings.json"
    s = {"private": False, "internal_domains": [], "use_models": True}
    if f.exists():
        s.update(json.loads(f.read_text(encoding="utf-8")))
    return s


def cmd_scan(a) -> int:
    from .runner import Run
    from .snapshots import SnapshotStore
    from .linkdb import LinkDB

    folder = Path(a.folder).expanduser().resolve()
    if not folder.is_dir():
        print(f"Folder not found: {folder}", file=sys.stderr)
        return 1
    s = _settings()
    models = None
    if s.get("use_models", True) and not a.no_models:
        from .models import Models
        models = Models(Path(a.models), use=Models.DEFAULT_USE + (("page_state",) if s.get("use_page_state") else ()))
    kw = dict(timeout_read=a.timeout, retries=1, snapshots=SnapshotStore(Path(a.db).with_name("snapshots.db")),
              private=a.private or s.get("private", False),
              internal_domains=tuple(s.get("internal_domains", [])) + tuple(a.internal_domain or ()),
              models=models)
    from .netconfig import checker_network_kwargs
    if a.block_private:
        s["block_private_addresses"] = True
    if a.no_render_js:
        s["render_js"] = False
    kw.update(checker_network_kwargs(s, shared=False))
    linkdb = None if a.no_cache else LinkDB(a.db, max_age_hours=a.max_age_hours)
    run_id = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]
    run = Run(run_id, folder, Path(a.out), kw, workers=a.workers, linkdb=linkdb,
              extract_workers=a.extract_workers, verbose_limit=0)
    if not a.quiet:
        def emit(kind, data=None, _orig=run.emit):
            _orig(kind, data)
            if kind == "stage" and data.get("status") in ("running", "done"):
                print(f"  {data['stage']:<9} {data['status']}", file=sys.stderr)
            elif kind == "progress":
                print(f"  {data['stage']:<9} {data['done']}/{data.get('total') or '?'}", file=sys.stderr)
        run.emit = emit
    run._pipeline()
    run.save()
    summ = run.state["summary"]
    if a.json:
        print(json.dumps(summ, indent=1, default=str))
    else:
        g, b = summ.get("groups", {}), summ.get("buckets", {})
        print(f"\nScanned {summ['documents']} files, {summ['links']} links ({summ['unique']} unique) "
              f"in {summ['seconds']} s; {summ.get('reused_checks', 0)} checks reused from earlier scans.")
        print(f"Working {g.get('ok', 0)} · broken {g.get('broken', 0)} · wrong page {g.get('wrong', 0)} · "
              f"can't verify {g.get('unknown', 0)}; new since last scan: {summ.get('newly_broken', 0)}")
        print(f"Fixes: {b.get('AUTO', 0)} auto · {b.get('SUGGEST', 0)} to approve · {b.get('MANUAL', 0)} manual "
              f"({summ.get('occurrences_to_fix', 0)} places in files)")
        print(f"Report: {run.dir / 'link_report.xlsx'}")
    if a.explain:
        explain_run(run, a.models, quiet=a.quiet or a.json)
    levels = {"none": set(), "broken": {"broken"}, "wrong": {"broken", "wrong"}}
    bad = levels[a.fail_on]
    return 2 if any(g in bad for g in summ.get("groups", {}) if summ["groups"][g]) else 0


def read_review(xlsx: Path) -> dict[str, dict]:
    """Review sheet -> {key: {"approve": bool, "override": str, "reviewer": str}}"""
    import openpyxl
    wb = openpyxl.load_workbook(xlsx, read_only=True, data_only=True)
    ws = wb["Review"]
    rows = ws.iter_rows(values_only=True)
    hdr = [str(h or "") for h in next(rows)]
    col = {h: i for i, h in enumerate(hdr)}
    out = {}
    for r in rows:
        key = r[col["Key"]]
        if not key:
            continue
        out[key] = {"approve": str(r[col["Approve (Y/N)"]] or "").strip().upper().startswith("Y"),
                    "override": str(r[col["Override URL"]] or "").strip(),
                    "reviewer": str(r[col["Reviewer"]] or "").strip()}
    wb.close()
    return out


def cmd_apply(a) -> int:
    from .runner import Run
    run = Run.load(Path(a.run_dir))
    approvals = []
    if a.auto_only:
        for key, rem in run.state["remedies"].items():
            if rem["decision"] == "AUTO" and rem["candidates"]:
                approvals.append({"key": key, "url": rem["candidates"][0]["url"]})
        reviewer = a.reviewer or "auto (rule/model certain)"
    else:
        review = read_review(Path(a.review) if a.review else run.dir / "link_report.xlsx")
        reviewer = a.reviewer or ""
        for key, rv in review.items():
            if not rv["approve"]:
                continue
            rem = run.state["remedies"].get(key)
            url = rv["override"] or (rem["candidates"][0]["url"] if rem and rem["candidates"] else "")
            if url:
                approvals.append({"key": key, "url": url, "reviewer": rv["reviewer"]})
        reviewer = reviewer or next((x["reviewer"] for x in approvals if x.get("reviewer")), "") or "reviewer"
    if not approvals:
        print("Nothing approved.")
        return 0
    log = run.apply(approvals, reviewer)
    ok = sum(r["status"] == "applied" for r in log)
    print(f"{ok} of {len(log)} link places changed; fixed copies in {run.dir / 'fixed'}; log in change_log.csv")
    return 0


def explain_run(run, models_dir, use_model: bool = True, quiet: bool = False) -> int:
    from .explain import Explainer, add_to_report
    from .llm import LocalLLM
    ex = Explainer(LocalLLM(Path(models_dir) / "explainer") if use_model else None)
    st = ex.status()
    if not quiet:
        print(f"Explanations: {'worded by ' + st['model'] if st['on'] else st['note']}")
    texts = {}
    for n, key in enumerate(run.state["remedies"], start=1):
        out = ex.text(run.dir, run.state, key)
        texts[key] = out["text"]
        if not quiet:
            print(f"\n[{n}/{len(run.state['remedies'])}] {run.state['results'][key]['url']}\n  {out['text']}")
    report = run.dir / "link_report.xlsx"
    try:
        done = add_to_report(report, texts) if report.exists() else 0
    except PermissionError:
        print(f"{report} is open in another program: close it and run explain again.", file=sys.stderr)
        return 1
    if not quiet:
        print(f"\n{done} explanations added to the Review sheet of {report}")
    return 0


def cmd_explain(a) -> int:
    from .runner import Run
    return explain_run(Run.load(Path(a.run_dir)), a.models, not a.no_model)


def cmd_stats(a) -> int:
    from .linkdb import LinkDB
    print(json.dumps(LinkDB(a.db).stats(), indent=1))
    return 0


def cmd_replace(a) -> int:
    from .runner import Run
    run = Run.load(Path(a.run_dir))
    if a.list:
        for r in run.originals():
            print(f"{r['status']:<14} {r['file']}  ({r['changes']} changes)")
        return 0
    res = run.replace_originals(a.file or None, a.reviewer)
    for r in res:
        print(f"{r['status']}: {r['file']}")
    return 0 if all(r["status"] in ("replaced", "updated", "already replaced") for r in res) else 1


def cmd_undo(a) -> int:
    from .runner import Run
    run = Run.load(Path(a.run_dir))
    res = run.undo(a.file or None, a.reviewer, a.force)
    for r in res:
        print(f"{r['status']}: {r['file']}")
    return 0 if all(r["status"] == "restored" for r in res) else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="linkguard", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", default=str(DEFAULT_DB), help="LinkGuard database (cache + history)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sc = sub.add_parser("scan", help="scan a folder")
    sc.add_argument("folder")
    sc.add_argument("--out", default=str(ROOT / "workspace" / "runs"))
    sc.add_argument("--private", action="store_true", help="never call any outside service")
    sc.add_argument("--internal-domain", action="append", help="treat this domain as internal (repeatable)")
    sc.add_argument("--block-private", action="store_true",
                    help="never fetch private/internal addresses (use on a shared server)")
    sc.add_argument("--no-render-js", action="store_true", help="do not open JavaScript-only pages in a browser")
    sc.add_argument("--models", default=str(ROOT / "models"))
    sc.add_argument("--no-models", action="store_true")
    sc.add_argument("--no-cache", action="store_true", help="re-read every file and re-check every link")
    sc.add_argument("--max-age-hours", type=float, default=24.0, help="reuse link checks younger than this")
    sc.add_argument("--workers", type=int, default=16, help="parallel link checks")
    sc.add_argument("--extract-workers", type=int, default=max(1, (os.cpu_count() or 2) - 1))
    sc.add_argument("--timeout", type=float, default=12.0)
    sc.add_argument("--fail-on", choices=["none", "broken", "wrong"], default="none")
    sc.add_argument("--explain", action="store_true", help="also explain every suggestion in plain English")
    sc.add_argument("--json", action="store_true")
    sc.add_argument("--quiet", action="store_true")
    sc.set_defaults(fn=cmd_scan)

    rp = sub.add_parser("replace", help="put the fixed copies into the original files (undo possible)")
    rp.add_argument("run_dir")
    rp.add_argument("--file", action="append", help="only this file, as --list shows it (repeatable)")
    rp.add_argument("--list", action="store_true", help="show what can be replaced, change nothing")
    rp.add_argument("--reviewer", default=os.environ.get("USERNAME") or os.environ.get("USER") or "reviewer")
    rp.set_defaults(fn=cmd_replace)

    ud = sub.add_parser("undo", help="put the original files back")
    ud.add_argument("run_dir")
    ud.add_argument("--file", action="append")
    ud.add_argument("--force", action="store_true", help="restore even if the file was edited after replacing")
    ud.add_argument("--reviewer", default=os.environ.get("USERNAME") or os.environ.get("USER") or "reviewer")
    ud.set_defaults(fn=cmd_undo)

    apl = sub.add_parser("apply", help="write approved fixes from a scan")
    apl.add_argument("run_dir")
    apl.add_argument("--review", help="filled-in link_report.xlsx (default: the one in RUN_DIR)")
    apl.add_argument("--auto-only", action="store_true", help="apply only AUTO decisions, no review sheet")
    apl.add_argument("--reviewer")
    apl.set_defaults(fn=cmd_apply)

    xp = sub.add_parser("explain", help="explain every suggestion in plain English, in the Review sheet")
    xp.add_argument("run_dir")
    xp.add_argument("--models", default=str(ROOT / "models"))
    xp.add_argument("--no-model", action="store_true", help="let the rules write the text, without the language model")
    xp.set_defaults(fn=cmd_explain)

    stt = sub.add_parser("stats", help="what the database holds")
    stt.set_defaults(fn=cmd_stats)

    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
