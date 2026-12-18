"""Human labels for the page-state TEST set (two people label independently, then agree).

1) Export a sheet:      python training/label_sheet.py export --data data/datasets --out labels/page_state_test.csv
2) Two team members fill the columns  annotator_a  and  annotator_b  with one of:
       ok | not_found | parked | login
   (open the URL if the snippet is not enough). Do not look at each other's column.
3) Fill  final  only where they disagree (discuss and decide).
4) Merge:               python training/label_sheet.py merge --sheet labels/page_state_test.csv --data data/datasets
   -> prints Cohen's kappa (agreement) and writes data/datasets/page_state_test_human.jsonl
"""
from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path

from common import ROOT, read_jsonl
from metrics import cohen_kappa

LABELS = ["ok", "not_found", "parked", "login"]


def export(a):
    rows = read_jsonl(Path(a.data) / "page_state_test.jsonl")
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    with open(a.out, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["row", "url", "title", "text_start", "annotator_a", "annotator_b", "final"])
        for i, r in enumerate(rows):
            w.writerow([i, r.get("url", ""), r["title"][:150], r["text"][:400].replace("\n", " "), "", "", ""])
    print(f"wrote {len(rows)} rows to {a.out} (the rule label is deliberately not shown)")


def merge(a):
    rows = read_jsonl(Path(a.data) / "page_state_test.jsonl")
    with open(a.sheet, encoding="utf-8") as f:
        sheet = list(csv.DictReader(f))
    la, lb, out, missing = [], [], [], 0
    for s in sheet:
        x, y, fin = s["annotator_a"].strip().lower(), s["annotator_b"].strip().lower(), s["final"].strip().lower()
        if x not in LABELS or y not in LABELS:
            missing += 1
            continue
        la.append(x); lb.append(y)
        label = x if x == y else fin
        if label not in LABELS:
            missing += 1
            continue
        r = dict(rows[int(s["row"])])
        r["weak_label"], r["label"] = r["label"], label
        out.append(r)
    dst = Path(a.data) / "page_state_test_human.jsonl"
    with open(dst, "w", encoding="utf-8") as f:
        for r in out:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    agree = sum(x == y for x, y in zip(la, lb))
    print(f"labelled rows: {len(out)}  skipped/unresolved: {missing}")
    print(f"raw agreement: {agree}/{len(la)}   Cohen's kappa: {cohen_kappa(la, lb)}")
    print(f"rule label matched the human label on {sum(r['weak_label'] == r['label'] for r in out)}/{len(out)} rows")
    print(f"wrote {dst}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("export"); e.add_argument("--data", default=str(ROOT / "data" / "datasets"))
    e.add_argument("--out", default=str(ROOT / "labels" / "page_state_test.csv"))
    m = sub.add_parser("merge"); m.add_argument("--data", default=str(ROOT / "data" / "datasets"))
    m.add_argument("--sheet", default=str(ROOT / "labels" / "page_state_test.csv"))
    a = ap.parse_args()
    export(a) if a.cmd == "export" else merge(a)


if __name__ == "__main__":
    main()
