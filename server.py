"""LinkGuard web app. Start with:  python server.py   then open http://localhost:8000"""
from __future__ import annotations

import json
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

ROOT = Path(__file__).parent
WORK = ROOT / "workspace"
RUNS = WORK / "runs"
UPLOADS = WORK / "uploads"
DEMO_DOCS = ROOT / "demo_docs"
MODELS_DIR = ROOT / "models"
SETTINGS_FILE = ROOT / "settings.json"
PORT = 8000


def load_settings() -> dict:
    """settings.json (optional): {"private": true, "internal_domains": ["corp.example.com"], "use_models": true}"""
    s = {"private": False, "internal_domains": [], "use_models": True}
    if SETTINGS_FILE.exists():
        try:
            s.update(json.loads(SETTINGS_FILE.read_text(encoding="utf-8")))
        except Exception as e:
            print("settings.json ignored:", e)
    return s


SETTINGS = load_settings()
_models: Models | None = None
_stores: dict[str, SnapshotStore] = {}


def get_models() -> Models | None:
    global _models
    if not SETTINGS.get("use_models", True):
        return None
    if _models is None:
        _models = Models(MODELS_DIR)
        for k, v in _models.status.items():
            print(f"model {k}: {v}")
    return _models


def get_store(name: str) -> SnapshotStore:
    if name not in _stores:
        _stores[name] = SnapshotStore(WORK / f"{name}.db")
    return _stores[name]

app = FastAPI(title="LinkGuard", docs_url=None, redoc_url=None)
runs: dict[str, Run] = {}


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
            "private": SETTINGS["private"], "snapshots": get_store("snapshots").count()}


@app.post("/api/upload")
async def upload(files: list[UploadFile] = File(...)):
    up = UPLOADS / uuid.uuid4().hex[:8]
    up.mkdir(parents=True)
    saved = []
    for f in files:
        name = Path(f.filename).name
        if Path(name).suffix.lower() not in (".pdf", ".docx"):
            continue
        with open(up / name, "wb") as out:
            shutil.copyfileobj(f.file, out)
        saved.append(name)
    if not saved:
        shutil.rmtree(up, ignore_errors=True)
        raise HTTPException(400, "Only PDF and DOCX files are supported")
    return {"folder": str(up), "files": saved}


@app.post("/api/run")
async def start_run(req: Request):
    body = await req.json()
    mode = body.get("mode", "demo")
    if mode == "demo":
        folder = DEMO_DOCS
        kw = dict(wayback_base="http://localhost:8765", wayback_web="http://localhost:8765",
                  timeout_read=3.0, retries=0, snapshots=get_store("demo_snapshots"))
    else:
        folder = Path(body.get("folder") or "").expanduser()
        if not folder.exists() or not folder.is_dir():
            raise HTTPException(400, f"Folder not found: {folder}")
        private = bool(body.get("private", SETTINGS["private"]))
        kw = dict(timeout_read=12.0, retries=1, snapshots=get_store("snapshots"), private=private,
                  internal_domains=tuple(SETTINGS.get("internal_domains", [])))
    kw["models"] = get_models()
    run_id = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]
    run = Run(run_id, folder, RUNS, kw)
    runs[run_id] = run
    run.start()
    return {"run_id": run_id, "folder": str(folder), "mode": mode}


@app.get("/api/events/{run_id}")
def events(run_id: str, since: int = 0):
    run = runs.get(run_id)
    if not run:
        raise HTTPException(404, "run not found")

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


@app.get("/api/state/{run_id}")
def state(run_id: str):
    run = runs.get(run_id)
    if not run:
        raise HTTPException(404, "run not found")
    return JSONResponse(json.loads(json.dumps(run.state, default=str)))


@app.post("/api/apply/{run_id}")
async def apply(run_id: str, req: Request):
    run = runs.get(run_id)
    if not run:
        raise HTTPException(404, "run not found")
    body = await req.json()
    log = run.apply(body.get("approvals", []), body.get("reviewer") or "reviewer")
    files = sorted(p.name for p in (run.dir / "fixed").glob("*")) if (run.dir / "fixed").exists() else []
    return {"changes": log, "files": files}


@app.get("/api/download/{run_id}/{name}")
def download(run_id: str, name: str):
    run = runs.get(run_id)
    if not run:
        raise HTTPException(404)
    safe = Path(name).name
    for p in (run.dir / safe, run.dir / "fixed" / safe):
        if p.exists():
            return FileResponse(p, filename=safe)
    raise HTTPException(404)


app.mount("/", StaticFiles(directory=ROOT / "static", html=True), name="static")


if __name__ == "__main__":
    import uvicorn
    threading.Timer(1.5, lambda: webbrowser.open(f"http://localhost:{PORT}")).start()
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")
