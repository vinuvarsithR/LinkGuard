"""Open pages that are built by JavaScript in a real (headless) browser.

Many modern sites send an almost empty HTML page and draw the content with JavaScript. A plain download sees no
text, so LinkGuard cannot tell a working page from a "not found" page, or compare it with the original. For those
pages only, the checker asks this module to open the page in headless Chromium and read the text a person would see.

Optional: needs `pip install playwright` and a Chromium (`python -m playwright install chromium`, or point
settings "browser_path" / LINKGUARD_BROWSER at an existing Chrome/Chromium). Without it, such pages are reported as
"can't verify" instead of being judged on an empty page.

Playwright's sync API must stay on one thread, so a single worker thread owns the browser and the checker's threads
hand it work through a queue. Images, fonts and media are not downloaded. With an AddressGuard, every request the page
makes (scripts, API calls, redirects) is checked against it, so a page cannot pull the browser onto a private address.
"""
from __future__ import annotations

import os
import queue
import re
import threading
from concurrent.futures import Future
from dataclasses import dataclass

SPA_MARKERS = re.compile(
    r'(id=["\'](?:root|app|__next|__nuxt|svelte|main-app)["\']|ng-app|ng-version|data-reactroot|data-v-app|'
    r'enable javascript|requires javascript|javascript is (?:required|disabled)|<app-root)', re.I)


def needs_js(kind: str, status: int, html: str, text: str) -> bool:
    """Does this downloaded page look like an empty shell that JavaScript fills in?"""
    if kind != "html" or status != 200 or not html:
        return False
    if len(text) >= 600:
        return False
    scripts = html.lower().count("<script")
    return scripts >= 1 and (bool(SPA_MARKERS.search(html)) or len(text) < 150)


@dataclass
class Rendered:
    ok: bool
    title: str = ""
    text: str = ""
    final_url: str = ""
    status: int = 0
    error: str = ""


def available() -> bool:
    try:
        import playwright.sync_api  # noqa: F401
        return True
    except Exception:
        return False


class Renderer:
    def __init__(self, guard=None, browser_path: str | None = None, timeout_s: float = 20.0, user_agent: str = ""):
        self.guard = guard
        self.browser_path = browser_path or os.environ.get("LINKGUARD_BROWSER") or None
        self.timeout_ms = int(timeout_s * 1000)
        self.user_agent = user_agent
        self._q: queue.Queue = queue.Queue()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self.broken = ""          # set when the browser cannot start; then render() answers at once
        self.pages_rendered = 0

    def _start(self):
        with self._lock:
            if self._thread is None:
                self._thread = threading.Thread(target=self._loop, name="linkguard-render", daemon=True)
                self._thread.start()

    def render(self, url: str) -> Rendered:
        if self.broken:
            return Rendered(False, error=self.broken)
        self._start()
        fut: Future = Future()
        self._q.put((url, fut))
        try:
            return fut.result(timeout=self.timeout_ms / 1000 + 15)
        except Exception as e:
            return Rendered(False, error=type(e).__name__)

    def close(self):
        if self._thread is not None:
            self._q.put(None)

    # ------------------------------------------------------------ browser thread
    def _loop(self):
        try:
            from playwright.sync_api import sync_playwright
            pw = sync_playwright().start()
            kw = {"headless": True, "args": ["--no-sandbox"]}
            if self.browser_path:
                kw["executable_path"] = self.browser_path
            browser = pw.chromium.launch(**kw)
        except Exception as e:
            self.broken = f"browser could not start: {type(e).__name__}: {str(e)[:200]}"
            while True:   # answer anyone already waiting
                try:
                    item = self._q.get_nowait()
                except queue.Empty:
                    return
                if item:
                    item[1].set_result(Rendered(False, error=self.broken))
        ctx = browser.new_context(user_agent=self.user_agent or None, java_script_enabled=True,
                                  accept_downloads=False, service_workers="block")
        ctx.route("**/*", self._route)
        while True:
            item = self._q.get()
            if item is None:
                break
            url, fut = item
            try:
                fut.set_result(self._render_one(ctx, url))
            except Exception as e:
                fut.set_result(Rendered(False, error=f"{type(e).__name__}: {str(e)[:200]}"))
        try:
            ctx.close()
            browser.close()
            pw.stop()
        except Exception:
            pass

    def _route(self, route):
        req = route.request
        if req.resource_type in ("image", "media", "font"):
            return route.abort()
        if not req.url.startswith(("http://", "https://")):
            return route.abort()
        if self.guard is not None:
            try:
                self.guard.check_url(req.url)
            except Exception:
                return route.abort("blockedbyclient")
        return route.continue_()

    def _render_one(self, ctx, url: str) -> Rendered:
        page = ctx.new_page()
        try:
            resp = page.goto(url, wait_until="domcontentloaded", timeout=self.timeout_ms)
            try:
                page.wait_for_load_state("networkidle", timeout=min(8000, self.timeout_ms))
            except Exception:
                pass   # pages that poll forever: use what is there
            title = page.title() or ""
            text = page.evaluate("() => document.body ? document.body.innerText : ''") or ""
            text = re.sub(r"\s+", " ", text).strip()
            self.pages_rendered += 1
            return Rendered(True, title=title.strip(), text=text[:20000], final_url=page.url,
                            status=resp.status if resp else 0)
        finally:
            page.close()
