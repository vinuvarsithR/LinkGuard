"""LinkGuard web app. Start with:  python server.py   then open http://localhost:8000"""
from __future__ import annotations

import asyncio
import json
import os
import queue
import secrets
import shutil
import threading
import time
import uuid
import webbrowser
from pathlib import Path

from fastapi import FastAPI, HTTPException, UploadFile, File, Request
from fastapi.responses import FileResponse, StreamingResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from pipeline.runner import Run
from pipeline.snapshots import SnapshotStore
from pipeline.models import Models
from pipeline.linkdb import LinkDB
from pipeline.extract import SUPPORTED
from pipeline.writeback import fixed_files
from pipeline.netconfig import checker_network_kwargs, is_shared_host, status as network_status
from pipeline.explain import Explainer, NotInScan
from pipeline.llm import LocalLLM

ROOT = Path(__file__).parent
WORK = ROOT / "workspace"
RUNS = WORK / "runs"
UPLOADS = WORK / "uploads"
DEMO_DOCS = ROOT / "demo_docs"
MODELS_DIR = ROOT / "models"
SETTINGS_FILE = ROOT / "settings.json"


def load_settings() -> dict:
    """settings.json (optional), e.g.
    {"private": true, "internal_domains": ["corp.example.com"], "use_models": true,
     "host": "127.0.0.1", "port": 8000, "api_key": "", "allowed_roots": ["D:/Shared/Docs"],
     "check_workers": 16, "max_age_hours": 24, "use_explainer": true}
    Environment variables LINKGUARD_HOST / LINKGUARD_PORT / LINKGUARD_API_KEY override the file
    (handy in Docker)."""
    s = {"private": False, "internal_domains": [], "use_models": True, "host": "127.0.0.1", "port": 8000,
         "api_key": "", "allowed_roots": [], "check_workers": 16, "max_age_hours": 24}
    if SETTINGS_FILE.exists():
        try:
            s.update(json.loads(SETTINGS_FILE.read_text(encoding="utf-8")))
        except Exception as e:
            print("settings.json ignored:", e)
    for k, env in (("host", "LINKGUARD_HOST"), ("port", "LINKGUARD_PORT"), ("api_key", "LINKGUARD_API_KEY")):
        if os.environ.get(env):
            s[k] = int(os.environ[env]) if k == "port" else os.environ[env]
    return s


SETTINGS = load_settings()
PORT = int(SETTINGS["port"])
SHARED = is_shared_host(SETTINGS["host"])   # reachable from other machines: refuse private addresses by default
_linkdb: LinkDB | None = None
# words the explanations; optional, loaded at the first one (models/explainer, see pipeline/llm.py)
explainer = Explainer(LocalLLM(MODELS_DIR / "explainer")
                      if SETTINGS.get("use_explainer", SETTINGS.get("use_models", True)) else None)


def get_linkdb() -> LinkDB:
    global _linkdb
    if _linkdb is None:
        _linkdb = LinkDB(WORK / "linkguard.db", max_age_hours=float(SETTINGS.get("max_age_hours", 24)))
    return _linkdb
_models: Models | None = None
_stores: dict[str, SnapshotStore] = {}


def get_models() -> Models | None:
    global _models
    if not SETTINGS.get("use_models", True):
        return None
    if _models is None:
        _models = Models(MODELS_DIR, use=Models.DEFAULT_USE + (("page_state",) if SETTINGS.get("use_page_state") else ()))
        for k, v in _models.status.items():
            print(f"model {k}: {v}")
    return _models


def get_store(name: str) -> SnapshotStore:
    if name not in _stores:
        _stores[name] = SnapshotStore(WORK / f"{name}.db")
    return _stores[name]

app = FastAPI(title="LinkGuard", docs_url=None, redoc_url=None)
runs: dict[str, Run] = {}


@app.middleware("http")
async def require_key(request: Request, call_next):
    """When an api_key is set (always do this if the server is reachable from other machines),
    every /api/ call needs it as the X-API-Key header or ?key=... (the browser UI asks once)."""
    key = SETTINGS.get("api_key")
    if key and request.url.path.startswith("/api/"):
        given = request.headers.get("x-api-key") or request.query_params.get("key") or ""
        if not secrets.compare_digest(given, key):
            return JSONResponse({"detail": "API key required"}, status_code=401)
    return await call_next(request)


def get_run(run_id: str) -> Run:
    """A scan from this session, or one saved on disk by an earlier session / the command line."""
    run = runs.get(run_id)
    if run is None:
        d = RUNS / Path(run_id).name
        if (d / "results.json").exists():
            run = runs[run_id] = Run.load(d)
    if run is None:
        raise HTTPException(404, "run not found")
    return run


def folder_allowed(folder: Path) -> bool:
    roots = SETTINGS.get("allowed_roots") or []
    if not roots:
        return True
    f = folder.resolve()
    return any(f == Path(r).resolve() or Path(r).resolve() in f.parents for r in roots)


def start_demo_site():
    import demo_site
    threading.Thread(target=demo_site.run, daemon=True).start()


@app.on_event("startup")
def startup():
    RUNS.mkdir(parents=True, exist_ok=True)
    UPLOADS.mkdir(parents=True, exist_ok=True)
    start_demo_site()
    time.sleep(0.5)
    import make_samples
    make_samples.main()
    # demo: index the fake site's own pages so "search your own pages" has something to find
    try:
        from pipeline.seed_snapshots import seed
        seed(["http://localhost:8765/"], get_store("demo_snapshots"), max_pages=50, delay=0, quiet=True)
    except Exception as e:
        print("demo seeding skipped:", e)


@app.get("/api/setup")
def setup():
    m = get_models()
    return {"models": m.status if m else {"all": "off (use_models is false in settings.json)"},
            "private": SETTINGS["private"], "snapshots": get_store("snapshots").count(),
            "memory": get_linkdb().stats(), "formats": sorted(SUPPORTED),
            "network": network_status(SETTINGS, SHARED), "explainer": explainer.status()}


@app.get("/api/runs")
def list_runs():
    """Earlier scans (newest first), from disk, so history survives a restart."""
    out = []
    for d in sorted(RUNS.glob("*/results.json"), reverse=True)[:50]:
        try:
            st = json.loads(d.read_text(encoding="utf-8"))
            out.append({"id": d.parent.name, "folder": st.get("folder"), "summary": st.get("summary", {})})
        except Exception:
            continue
    return out


@app.get("/healthz")
def healthz():
    return {"ok": True}


@app.post("/api/upload")
async def upload(files: list[UploadFile] = File(...)):
    up = UPLOADS / uuid.uuid4().hex[:8]
    up.mkdir(parents=True)
    saved = []
    for f in files:
        name = Path(f.filename).name
        if Path(name).suffix.lower() not in SUPPORTED:
            continue
        with open(up / name, "wb") as out:
            shutil.copyfileobj(f.file, out)
        saved.append(name)
    if not saved:
        shutil.rmtree(up, ignore_errors=True)
        raise HTTPException(400, "Supported files: " + ", ".join(sorted(SUPPORTED)))
    return {"folder": str(up), "files": saved}


@app.post("/api/run")
async def start_run(req: Request):
    body = await req.json()
    mode = body.get("mode", "demo")
    if mode == "demo":
        folder = DEMO_DOCS
        kw = dict(wayback_base="http://localhost:8765", wayback_web="http://localhost:8765",
                  timeout_read=3.0, retries=0, snapshots=get_store("demo_snapshots"), check_network=False)
    else:
        folder = Path(body.get("folder") or "").expanduser()
        if not folder.exists() or not folder.is_dir():
            raise HTTPException(400, f"Folder not found: {folder}")
        if not folder_allowed(folder) and not folder.resolve().is_relative_to(UPLOADS.resolve()):
            raise HTTPException(403, "This folder is outside the allowed_roots in settings.json")
        private = bool(body.get("private", SETTINGS["private"]))
        kw = dict(timeout_read=12.0, retries=1, snapshots=get_store("snapshots"), private=private,
                  internal_domains=tuple(SETTINGS.get("internal_domains", [])),
                  **checker_network_kwargs(SETTINGS, SHARED))
    kw["models"] = get_models()
    run_id = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]
    if mode == "demo":
        run = Run(run_id, folder, RUNS, kw, animate=True)
    else:
        run = Run(run_id, folder, RUNS, kw, workers=int(SETTINGS.get("check_workers", 16)), linkdb=get_linkdb(),
                  extract_workers=max(1, (os.cpu_count() or 2) - 1))
    runs[run_id] = run
    run.start()
    return {"run_id": run_id, "folder": str(folder), "mode": mode}


@app.get("/api/events/{run_id}")
def events(run_id: str, since: int = 0):
    run = get_run(run_id)

    def gen():
        i = since
        while True:
            evs, done = run.wait_events(i, timeout=10)
            for e in evs:
                yield f"data: {json.dumps(e, default=str)}\n\n"
            i += len(evs)
            if not evs:
                yield ": keep-alive\n\n"
            if done and i >= len(run.events):
                break

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.get("/api/explain/{run_id}")
async def explain(run_id: str, request: Request, link: str = "", url: str = ""):
    """What is wrong with one link and what the suggested page is, in plain English, as an event stream.
    link: the link's key as in /api/state; url: which suggestion (default: the best one).
    Each event carries {"text": whole sentences}; the last one {"done": true, "text": all of it, "source": "model" or
    "rules", "model": name, "seconds": n}. Closing the stream stops the model. Nothing here can change a decision."""
    events: queue.Queue = queue.Queue()
    closed = threading.Event()

    def work():
        try:
            run = get_run(run_id)
            for e in explainer.stream(run.dir, run.state, link, url, closed.is_set):
                events.put(e)
        except (NotInScan, HTTPException):
            events.put({"done": True, "error": "This link is not part of the scan."})
        except Exception as e:
            events.put({"done": True, "error": f"{type(e).__name__}: {e}"})

    async def gen():
        threading.Thread(target=work, daemon=True).start()
        try:
            while True:
                try:
                    e = await asyncio.to_thread(events.get, True, 0.5)
                except queue.Empty:
                    if await request.is_disconnected():
                        return
                    yield ": keep-alive\n\n"
                    continue
                yield f"data: {json.dumps(e, ensure_ascii=False)}\n\n"
                if e.get("done"):
                    return
        finally:
            closed.set()

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.get("/api/state/{run_id}")
def state(run_id: str):
    run = get_run(run_id)
    return JSONResponse(json.loads(json.dumps(run.state, default=str)))


@app.post("/api/apply/{run_id}")
async def apply(run_id: str, req: Request):
    run = get_run(run_id)
    body = await req.json()
    log = run.apply(body.get("approvals", []), body.get("reviewer") or "reviewer")
    return {"changes": log, "files": fixed_files(run.dir)}


def _replace_allowed(run: Run):
    """Changing the real files is on by default on a laptop. On a shared server it must be switched on with
    "allow_replace_originals": true, and the scanned folder must be inside allowed_roots."""
    allowed = SETTINGS.get("allow_replace_originals")
    if allowed is None:
        allowed = not SHARED
    if not allowed:
        raise HTTPException(403, "Replacing original files is switched off (allow_replace_originals in settings.json)")
    if SHARED and not SETTINGS.get("allowed_roots"):
        raise HTTPException(403, "On a shared server, set allowed_roots before replacing original files")
    if not folder_allowed(Path(run.state.get("folder", ""))):
        raise HTTPException(403, "This scan's folder is outside the allowed_roots in settings.json")


@app.get("/api/originals/{run_id}")
def originals(run_id: str):
    """Documents with approved fixes and what can be done with each: ready / replaced / update / changed / missing."""
    return {"files": get_run(run_id).originals()}


@app.post("/api/originals/{run_id}/replace")
async def replace_originals(run_id: str, req: Request):
    """Body: {"files": ["hr/policy.md", ...] (optional, default all ready), "reviewer": "name"}"""
    run = get_run(run_id)
    _replace_allowed(run)
    body = await req.json()
    res = run.replace_originals(body.get("files"), body.get("reviewer") or "reviewer")
    return {"results": res, "files": run.originals()}


@app.post("/api/originals/{run_id}/undo")
async def undo_originals(run_id: str, req: Request):
    """Body: {"files": [...] (optional, default all replaced), "reviewer": "name", "force": false}"""
    run = get_run(run_id)
    _replace_allowed(run)
    body = await req.json()
    res = run.undo(body.get("files"), body.get("reviewer") or "reviewer", bool(body.get("force")))
    return {"results": res, "files": run.originals()}


@app.get("/api/download/{run_id}/{name:path}")
def download(run_id: str, name: str):
    """A report in the run folder (link_report.xlsx, change_log.csv, ...) by bare name, or a fixed copy by its
    path below fixed/ as /api/apply and /api/state list it (for example hr/policy.fixed.md)."""
    run = get_run(run_id)
    for base in (run.dir, run.dir / "fixed"):
        p = (base / name).resolve()
        if p.is_file() and base.resolve() in p.parents and p.parent != (run.dir / "backup").resolve() \
                and (run.dir / "backup").resolve() not in p.parents:
            return FileResponse(p, filename=p.name)
    raise HTTPException(404)


app.mount("/", StaticFiles(directory=ROOT / "static", html=True), name="static")


if __name__ == "__main__":
    import uvicorn
    host = SETTINGS["host"]
    if host not in ("127.0.0.1", "localhost") and not SETTINGS.get("api_key"):
        raise SystemExit("Refusing to listen on " + host + " without an api_key (settings.json or LINKGUARD_API_KEY).")
    if host in ("127.0.0.1", "localhost"):
        threading.Timer(1.5, lambda: webbrowser.open(f"http://localhost:{PORT}")).start()
    uvicorn.run(app, host=host, port=PORT, log_level="warning")
