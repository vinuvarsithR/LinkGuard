"""LinkGuard web app. Start with:  python server.py   then open http://localhost:8000"""
from __future__ import annotations

import asyncio
import json
import mimetypes
import os
import queue
import re
import shutil
import threading
import time
import uuid
import webbrowser
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, UploadFile, File, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, StreamingResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from pipeline.runner import Run
from pipeline.snapshots import SnapshotStore
from pipeline.models import Models
from pipeline.linkdb import LinkDB
from pipeline.check import share_host
from pipeline.extract import SUPPORTED
from pipeline.writeback import fixed_files
from pipeline.dashboard import make_router
from pipeline.explain import Explainer, NotInScan
from pipeline.llm import LocalLLM
from pipeline.netconfig import checker_network_kwargs, status as network_status
from team.access import Identity, others_can_reach
from team.api import Team
from team.common import Problem, plural
from team.library import Library

ROOT = Path(__file__).parent
WORK = Path(os.environ.get("LINKGUARD_WORKSPACE") or ROOT / "workspace")
RUNS = WORK / "runs"
UPLOADS = WORK / "uploads"
DEMO_DOCS = ROOT / "demo_docs"
MODELS_DIR = ROOT / "models"
SETTINGS_FILE = Path(os.environ.get("LINKGUARD_SETTINGS") or ROOT / "settings.json")


def load_settings() -> dict:
    """settings.json (optional), e.g.
    {"private": true, "internal_domains": ["corp.example.com"], "use_models": true,
     "host": "127.0.0.1", "port": 8000, "api_key": "", "allowed_roots": ["D:/Shared/Docs"],
     "check_workers": 16, "max_age_hours": 24, "use_explainer": true,
     "public_url": "https://linkguard.example.com"}
    Environment variables LINKGUARD_HOST / LINKGUARD_PORT / LINKGUARD_API_KEY / LINKGUARD_PUBLIC_URL override the
    file (handy in Docker). TEAM.md explains the ones for a shared server."""
    s = {"private": False, "internal_domains": [], "use_models": True, "host": "127.0.0.1", "port": 8000,
         "api_key": "", "allowed_roots": [], "check_workers": 16, "max_age_hours": 24}
    if SETTINGS_FILE.exists():
        try:
            s.update(json.loads(SETTINGS_FILE.read_text(encoding="utf-8")))
        except Exception as e:
            print("settings.json ignored:", e)
    for k, env in (("host", "LINKGUARD_HOST"), ("port", "LINKGUARD_PORT"), ("api_key", "LINKGUARD_API_KEY"),
                   ("public_url", "LINKGUARD_PUBLIC_URL")):
        if os.environ.get(env):
            s[k] = int(os.environ[env]) if k == "port" else os.environ[env]
    return s


SETTINGS = load_settings()
PORT = int(SETTINGS["port"])
SHARED = others_can_reach(SETTINGS)         # then people must sign in, and private addresses are refused by default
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


@asynccontextmanager
async def lifespan(app: FastAPI):
    startup()
    yield
    team.scheduler.stop()


app = FastAPI(title="LinkGuard", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
runs: dict[str, Run] = {}      # scans in memory, the last used one at the end
KEEP_OPEN = 30                 # finished scans kept in memory; others are read from disk when somebody opens them
_runs_lock = threading.Lock()
team = Team(WORK, SETTINGS, SHARED)      # logins, schedules, email... (team/); installed at the end of this file


def get_run(run_id: str) -> Run:
    """A scan from this session, or one saved on disk by an earlier session / the command line."""
    with _runs_lock:       # one Run object per scan, also when two people open an old one at the same moment
        run = runs.pop(run_id, None)
        if run is None:
            d = RUNS / Path(run_id).name
            if (d / "results.json").exists():
                run = Run.load(d)
                run.originals_in = library_of(run)
        if run is None:
            raise HTTPException(404, "run not found")
        keep_run(run)
    return run


def keep_run(run: Run):
    """Put a scan at the end of `runs` and forget the longest unused ones, so that a server that scans every hour
    does not fill its memory. Call with _runs_lock held."""
    runs[run.id] = run
    for old in [r for r in runs.values() if r.done][:-KEEP_OPEN]:
        del runs[old.id]


def library_of(run: Run) -> Library | None:
    """For a scan of a connected SharePoint or Drive library: what puts approved fixes back there."""
    return Library(team, run) if (run.state.get("source") or {}).get("connection_id") else None


def folder_allowed(folder: Path) -> bool:
    roots = SETTINGS.get("allowed_roots") or []
    if not roots:
        return True
    host = share_host(str(folder)).lower()
    if host and host not in {share_host(str(r)).lower() for r in roots}:
        return False                 # not even looked at: Windows would sign in to that server with our own account
    f = folder.resolve()
    return any(f == Path(r).resolve() or Path(r).resolve() in f.parents for r in roots)


def start_demo_site():
    import demo_site
    threading.Thread(target=demo_site.run, daemon=True).start()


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
    team.scheduler.start()


@app.get("/api/setup")
def setup():
    m = get_models()
    return {"models": m.status if m else {"all": "off (use_models is false in settings.json)"},
            "private": SETTINGS["private"], "snapshots": get_store("snapshots").count(),
            "memory": get_linkdb().stats(), "formats": sorted(SUPPORTED), "windows": os.name == "nt",
            "network": network_status(SETTINGS, SHARED), "explainer": explainer.status()}


@app.get("/api/runs")
def list_runs():
    """Earlier scans (newest first), from disk, so history survives a restart."""
    out = []
    for d in sorted(RUNS.glob("*/results.json"), reverse=True)[:50]:
        try:
            st = json.loads(d.read_text(encoding="utf-8"))
            out.append({"id": d.parent.name, "folder": st.get("folder"), "summary": st.get("summary", {}),
                        "source": st.get("source") or {"type": "folder", "name": st.get("folder")},
                        "started_by": st.get("started_by"), "error": st.get("error", "")})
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


def launch_scan(mode: str, folder: Path, private: bool, started_by: dict, source: dict | None = None,
                **run_kw) -> Run:
    """Start a scan in the background: from the web page, or from a schedule. run_kw: extra options of Run."""
    if mode == "demo":
        kw = dict(wayback_base="http://localhost:8765", wayback_web="http://localhost:8765",
                  timeout_read=3.0, retries=0, snapshots=get_store("demo_snapshots"), check_network=False)
        run_kw["animate"] = True
    else:
        kw = dict(timeout_read=12.0, retries=1, snapshots=get_store("snapshots"), private=private,
                  internal_domains=tuple(SETTINGS.get("internal_domains", [])), libraries=team.connections.links(),
                  **checker_network_kwargs(SETTINGS, SHARED))
        run_kw.update(workers=int(SETTINGS.get("check_workers", 16)), linkdb=get_linkdb(),
                      extract_workers=max(1, (os.cpu_count() or 2) - 1))
    if (source or {}).get("connection_id"):
        kw["scope"] = folder
    kw["models"] = get_models()
    run_id = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]
    run = Run(run_id, folder, RUNS, kw, info={"source": source or {"type": "folder", "name": str(folder)},
                                              "started_by": started_by}, **run_kw)
    run.originals_in = library_of(run)
    with _runs_lock:
        keep_run(run)
    run.start()
    return run


def launch_library(connection_id, private: bool, started_by: dict, **run_kw) -> Run:
    """Scan a connected SharePoint or Drive library: first bring our copy of it up to date, then scan that."""
    c = team.connections.get(connection_id)
    scan = team.connections.scan(c)
    return launch_scan("live", scan.folder, private, started_by,
                       {"type": c["type"], "name": c["name"], "connection_id": c["id"]},
                       prepare=scan.prepare, describe=scan.describe, **run_kw)


def launch_scheduled(s: dict) -> Run:
    """Start the scan of a schedule (team/schedules.py). It checks every link itself instead of believing yesterday's
    answers, looks twice before it reports a site as down, but does not search again for replacements it found lately."""
    by = {"name": s["name"], "kind": "schedule", "schedule_id": s["id"]}
    how = dict(second_look=600, check_age=1800, remedy_age=7 * 86400)
    if s["source"]["type"] == "connection":
        return launch_library(s["source"]["connection_id"], s["private"], by, **how)
    folder = Path(s["source"]["folder"])
    check_folder(folder)
    return launch_scan("live", folder, s["private"], by, **how)


def check_folder(folder: Path, who: Identity | None = None):
    """May this folder be scanned (by this person)? Raises with the reason if not."""
    if not folder_allowed(folder):
        raise Problem("This folder is outside the allowed_roots in settings.json", status=403, field="folder")
    if who is not None and not SETTINGS.get("allowed_roots") and not who.may("manage"):
        # on a team server an empty list means "nobody has decided yet", not "the whole disk for everyone"
        raise Problem("Only an admin can scan any folder on the server. Ask an admin to add this folder to "
                      "allowed_roots in settings.json, or upload the files instead.", status=403, field="folder")
    if not folder.is_dir():          # last, so that nobody can find out which other folders there are
        raise Problem(f"Folder not found: {folder}", field="folder")


@app.post("/api/run")
async def start_run(req: Request):
    body = await req.json()
    who = req.state.who
    mode, private = body.get("mode", "demo"), bool(body.get("private", SETTINGS["private"]))
    by, source = {"name": who.name, "kind": "person"}, None
    if mode == "connection":
        run = launch_library(body.get("connection_id"), private, by)
    elif mode == "demo":
        run = launch_scan(mode, DEMO_DOCS, private, by, {"type": "demo", "name": "Demo sites"})
    else:
        folder = Path(body.get("folder") or "").expanduser()
        if folder.is_dir() and folder.resolve().is_relative_to(UPLOADS.resolve()):
            names = sorted(p.name for p in folder.iterdir())
            source = {"type": "upload", "name": names[0] if len(names) == 1 else f"{len(names)} uploaded files"}
        else:
            check_folder(folder, who)
        run = launch_scan(mode, folder, private, by, source)
    team.db.log(who, "scan.started", f"Started a scan of {run.state['source']['name']}", run.id)
    return {"run_id": run.id, "folder": str(run.folder), "mode": mode}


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


def approver(req: Request, body: dict) -> str:
    """The name written into the change log. With logins it is the signed-in person, whatever the browser sends;
    without a login (one person at their own computer) it is the name they typed."""
    who = req.state.who
    return (str(body.get("reviewer") or "").strip() or who.name) if who.role == "owner" else who.label


UNSAFE_LINK = re.compile(r"[\s\x00-\x1f]*(javascript|vbscript|data)\s*:", re.I)    # would run code when clicked


def scanned(run: Run) -> str:
    return (run.state.get("source") or {}).get("name") or str(run.folder)


@app.post("/api/apply/{run_id}")
async def apply(run_id: str, req: Request):
    run = get_run(run_id)
    body = await req.json()
    # {key, url} only: a per-link "reviewer" is for the Excel review sheet and must not get around the login
    approvals = [{"key": str(a["key"]), "url": str(a["url"]).strip()} for a in body.get("approvals", [])
                 if a.get("key") and a.get("url")]
    for a in approvals:
        if UNSAFE_LINK.match(a["url"]):
            raise Problem(f"{a['url'][:60]} is not an address a document should link to")
    log = await run_in_threadpool(run.apply, approvals, approver(req, body))
    team.db.log(req.state.who, "fixes.approved", f"Approved {plural(len(approvals), 'fix', 'fixes')} in {scanned(run)}",
                run_id)
    return {"changes": log, "files": fixed_files(run.dir)}


def _replace_allowed(run: Run):
    """Changing the real files is on by default on a laptop. On a shared server it must be switched on with
    "allow_replace_originals": true, and the scanned folder must be inside allowed_roots. For a connected library
    an admin decides it for each connection (allow_write)."""
    if isinstance(run.originals_in, Library):
        return run.originals_in.check_writing()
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
    res = await run_in_threadpool(run.replace_originals, body.get("files"), approver(req, body))
    n = sum(r["status"] in ("replaced", "updated") for r in res)
    team.db.log(req.state.who, "originals.replaced", f"Put fixes into {plural(n, 'original file')} of {scanned(run)}",
                run_id)
    return {"results": res, "files": run.originals()}


@app.post("/api/originals/{run_id}/undo")
async def undo_originals(run_id: str, req: Request):
    """Body: {"files": [...] (optional, default all replaced), "reviewer": "name", "force": false}"""
    run = get_run(run_id)
    _replace_allowed(run)
    body = await req.json()
    res = await run_in_threadpool(run.undo, body.get("files"), approver(req, body), bool(body.get("force")))
    n = sum(r["status"] == "restored" for r in res)
    team.db.log(req.state.who, "originals.restored", f"Put back {plural(n, 'original file')} of {scanned(run)}", run_id)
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


team.install(app, check_folder, launch_scheduled)      # on one person's laptop it lets everything through
app.include_router(make_router(RUNS, UPLOADS, DEMO_DOCS, SETTINGS, SHARED, runs, get_run, folder_allowed))


# Windows takes file types from the registry, where .js is often "text/plain"; browsers refuse to run such a module.
for _ext, _type in ((".js", "text/javascript"), (".css", "text/css"), (".svg", "image/svg+xml"), (".woff2", "font/woff2")):
    mimetypes.add_type(_type, _ext)


class Interface(StaticFiles):
    """The web interface. The browser asks each time whether a file changed (a cheap 304 when it did not), so an
    updated LinkGuard never shows yesterday's screens."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "max-age=31536000" if path.endswith(".woff2") else "no-cache"
        return response


app.mount("/", Interface(directory=ROOT / "static", html=True), name="static")


if __name__ == "__main__":
    import uvicorn
    host, cert, cert_key = SETTINGS["host"], SETTINGS.get("https_cert"), SETTINGS.get("https_key")
    if not SHARED:
        threading.Timer(1.5, lambda: webbrowser.open(f"http://localhost:{PORT}")).start()
    print(team.welcome(PORT, https=bool(cert)))
    uvicorn.run(app, host=host, port=PORT, log_level="warning", ssl_certfile=cert or None, ssl_keyfile=cert_key or None,
                # addresses of proxies whose X-Forwarded-* headers may be believed
                forwarded_allow_ips=SETTINGS.get("trusted_proxies") or "127.0.0.1",
                timeout_graceful_shutdown=5)       # when stopped, do not wait half a minute for idle browsers
