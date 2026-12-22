"""Put approved fixes into the original files, safely, with undo.

Until now LinkGuard only wrote fixed copies next to the scan; someone had to move them back by hand. This module does
that step for them, under three rules:

1. Only a file that has not changed since it was backed up is replaced. If someone edited the original after the
   scan, its fingerprint (SHA-256) no longer matches and the file is skipped with a clear reason, so their edit is
   never overwritten.
2. The swap is atomic: the fixed copy is written next to the original under a temporary name and then renamed over
   it in one step, so a crash or power cut leaves either the old file or the new one, never half of each.
3. Every replacement can be undone. The untouched original is kept in the run's backup folder (it was copied there
   when the fix was first approved). Undo checks that the file is still exactly what LinkGuard wrote; if someone has
   edited it since, undo refuses unless forced, and even then their version is saved first.

Everything is recorded in replacements.json (current state) and replace_log.csv (one line per action).
"""
from __future__ import annotations

import csv
import json
import os
import shutil
from pathlib import Path

from .writeback import as_text, load_manifest, fixed_name, sha, now

LOG_FIELDS = ["time", "action", "file", "original_path", "by", "status", "sha_before", "sha_after"]


def _state_path(run_dir: Path) -> Path:
    return Path(run_dir) / "replacements.json"


def load_state(run_dir: Path) -> dict:
    p = _state_path(run_dir)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def _save_state(run_dir: Path, state: dict):
    p = _state_path(run_dir)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1), encoding="utf-8")
    tmp.replace(p)


def _log(run_dir: Path, rows: list[dict]):
    if not rows:
        return
    p = Path(run_dir) / "replace_log.csv"
    new = not p.exists()
    with open(p, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=LOG_FIELDS)
        if new:
            w.writeheader()
        w.writerows({k: as_text(v) for k, v in r.items()} for r in rows)


def _atomic_copy(src: Path, dst: Path):
    """Copy src over dst in one rename (same folder, so the rename is atomic on Windows and Linux)."""
    tmp = dst.with_name(f".~linkguard-{os.getpid()}-{dst.name}")
    try:
        shutil.copyfile(src, tmp)
        if dst.exists():
            shutil.copymode(dst, tmp)
        os.replace(tmp, dst)
    finally:
        if tmp.exists():
            tmp.unlink()


def _why(e: Exception) -> str:
    if isinstance(e, PermissionError):
        return "failed: the file is open in another program or read-only; close it and try again"
    return f"failed: {type(e).__name__}: {e}"


def overview(run_dir: Path) -> list[dict]:
    """Every document with approved fixes, and what can be done with it now.

    status: ready (can be replaced) | replaced (undo possible) | update (replaced, and newer fixes were approved
    since) | changed (the original was edited after the scan: not touched) | missing (original gone) |
    no_fixed_copy (no fix was written for it)."""
    run_dir = Path(run_dir)
    manifest, state = load_manifest(run_dir), load_state(run_dir)
    out = []
    for doc_path, m in sorted(manifest.items(), key=lambda kv: kv[1]["rel"]):
        rel = m["rel"]
        fixed = run_dir / "fixed" / fixed_name(Path(rel))
        orig = Path(doc_path)
        st = state.get(rel, {})
        row = {"file": rel, "original_path": doc_path, "fixed_copy": fixed_name(Path(rel)).as_posix(),
               "changes": len(m.get("mapping", {})), "replaced_at": st.get("replaced_at", ""),
               "replaced_by": st.get("by", ""), "undone_at": st.get("undone_at", "")}
        if not fixed.exists():
            row["status"] = "no_fixed_copy"
        elif not orig.exists():
            row["status"] = "missing"
        else:
            cur = sha(orig)
            active = st and not st.get("undone_at")
            if active and cur == st["fixed_sha"]:
                row["status"] = "update" if sha(fixed) != st["fixed_sha"] else "replaced"
            elif cur == m["original_sha"]:
                row["status"] = "ready"
            else:
                row["status"] = "changed"
        out.append(row)
    return out


def replace_originals(run_dir: Path, files: list[str] | None = None, by: str = "reviewer") -> list[dict]:
    """Replace originals with their fixed copies. files: relative paths as overview() lists them (None = all ready)."""
    run_dir = Path(run_dir)
    manifest, state = load_manifest(run_dir), load_state(run_dir)
    by_rel = {m["rel"]: (doc, m) for doc, m in manifest.items()}
    wanted = files if files is not None else [r["file"] for r in overview(run_dir) if r["status"] in ("ready", "update")]
    results, log = [], []
    for rel in wanted:
        if rel not in by_rel:
            results.append({"file": rel, "status": "skipped: no approved fixes for this file"})
            continue
        doc, m = by_rel[rel]
        orig, fixed = Path(doc), run_dir / "fixed" / fixed_name(Path(rel))
        backup = run_dir / "backup" / rel
        st = state.get(rel, {})
        if not fixed.exists():
            status = "skipped: no fixed copy"
        elif not orig.exists():
            status = "skipped: the original file is no longer there"
        elif not backup.exists() or sha(backup) != m["original_sha"]:
            status = "skipped: backup of the original is missing or damaged, so undo would not be possible"
        else:
            cur = sha(orig)
            still_ours = st and not st.get("undone_at") and cur == st.get("fixed_sha")
            if cur != m["original_sha"] and not still_ours:
                status = "skipped: the original was edited after the scan; scan again to fix the new version"
            elif still_ours and sha(fixed) == cur:
                status = "already replaced"
            else:
                try:
                    _atomic_copy(fixed, orig)
                    after = sha(orig)
                    state[rel] = {"doc_path": doc, "replaced_at": now(), "by": by, "original_sha": m["original_sha"],
                                  "fixed_sha": after, "undone_at": ""}
                    status = "updated" if still_ours else "replaced"
                    log.append({"time": now(), "action": "replace", "file": rel, "original_path": doc, "by": by,
                                "status": status, "sha_before": cur[:16], "sha_after": after[:16]})
                except Exception as e:
                    status = _why(e)
        results.append({"file": rel, "original_path": doc, "status": status})
    _save_state(run_dir, state)
    _log(run_dir, log)
    return results


def undo(run_dir: Path, files: list[str] | None = None, by: str = "reviewer", force: bool = False) -> list[dict]:
    """Put the original back. Refuses if the file was edited after LinkGuard replaced it, unless force=True
    (then that edited version is first saved to undo_saved/ in the run folder)."""
    run_dir = Path(run_dir)
    state = load_state(run_dir)
    wanted = files if files is not None else [rel for rel, s in state.items() if not s.get("undone_at")]
    results, log = [], []
    for rel in wanted:
        st = state.get(rel)
        if not st or st.get("undone_at"):
            results.append({"file": rel, "status": "skipped: not replaced, nothing to undo"})
            continue
        orig, backup = Path(st["doc_path"]), run_dir / "backup" / rel
        if not backup.exists() or sha(backup) != st["original_sha"]:
            results.append({"file": rel, "original_path": st["doc_path"],
                            "status": "failed: backup of the original is missing or damaged"})
            continue
        cur = sha(orig) if orig.exists() else ""
        if cur and cur != st["fixed_sha"] and not force:
            results.append({"file": rel, "original_path": st["doc_path"],
                            "status": "skipped: the file was edited after LinkGuard changed it; "
                                      "undo with force to restore the original anyway (the edited version is kept)"})
            continue
        try:
            if cur and cur != st["fixed_sha"]:
                keep = run_dir / "undo_saved" / (rel + "." + now().replace(":", "-"))
                keep.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(orig, keep)
            orig.parent.mkdir(parents=True, exist_ok=True)
            _atomic_copy(backup, orig)
            st["undone_at"], st["undone_by"] = now(), by
            status = "restored"
            log.append({"time": now(), "action": "undo", "file": rel, "original_path": st["doc_path"], "by": by,
                        "status": status, "sha_before": cur[:16], "sha_after": st["original_sha"][:16]})
        except Exception as e:
            status = _why(e)
        results.append({"file": rel, "original_path": st["doc_path"], "status": status})
    _save_state(run_dir, state)
    _log(run_dir, log)
    return results
