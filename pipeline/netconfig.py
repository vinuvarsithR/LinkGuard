"""Turn settings into the network-safety options of the checker (shared by server.py and the command line).

settings.json keys (all optional):
  "block_private_addresses": "auto" | true | false
        auto (default): on when the server listens on a non-local address (a shared server), off on a laptop.
  "allow_private_hosts": ["intranet.example.com"]   names that may still be fetched (internal_domains are added)
  "allow_private_cidrs": ["10.20.0.0/16"]           address ranges that may still be fetched
  "render_js": "auto" | true | false
        auto (default): open JavaScript-only pages in headless Chromium when Playwright is installed.
  "browser_path": "C:/Program Files/Google/Chrome/Application/chrome.exe"   (or LINKGUARD_BROWSER)
  "connectivity_probes": ["https://intranet.example.com/health"]   how to tell "we are offline" (default: well-known
        public addresses; none in private mode, where only "another site answered a moment ago" counts)
  "offline_wait_seconds": 60   how long a scan waits for a dropped connection to come back
"""
from __future__ import annotations

import threading

from .check import BROWSER_UA
from .netguard import AddressGuard
from . import render

_renderer = None
_lock = threading.Lock()


def _flag(v, auto: bool) -> bool:
    if v in (None, "auto", ""):
        return auto
    if isinstance(v, str):
        return v.lower() in ("1", "true", "yes", "on")
    return bool(v)


def is_shared_host(host: str) -> bool:
    return (host or "127.0.0.1") not in ("127.0.0.1", "localhost", "::1")


def make_guard(settings: dict, shared: bool) -> AddressGuard | None:
    if not _flag(settings.get("block_private_addresses"), shared):
        return None
    hosts = list(settings.get("allow_private_hosts") or []) + list(settings.get("internal_domains") or [])
    from .check import share_host
    shares = [share_host(r.replace("\\", "/") if r.startswith("\\\\") else r)
              for r in settings.get("allowed_roots") or []]
    return AddressGuard(allow_hosts=hosts, allow_cidrs=settings.get("allow_private_cidrs") or [],
                        share_hosts=[h for h in shares if h])


def get_renderer(settings: dict, guard: AddressGuard | None):
    """One headless browser per process, started the first time a JavaScript-only page is met."""
    global _renderer
    if not _flag(settings.get("render_js"), render.available()):
        return None
    with _lock:
        if _renderer is None:
            _renderer = render.Renderer(guard=guard, browser_path=settings.get("browser_path"),
                                        user_agent=BROWSER_UA)
        elif guard is not None and _renderer.guard is None:
            _renderer.guard = guard
        return _renderer


def checker_network_kwargs(settings: dict, shared: bool) -> dict:
    guard = make_guard(settings, shared)
    kw = {"guard": guard, "renderer": get_renderer(settings, guard),
          "offline_wait": float(settings.get("offline_wait_seconds", 60))}
    if settings.get("connectivity_probes") is not None:
        kw["connectivity_probes"] = tuple(settings["connectivity_probes"])
    return kw


def status(settings: dict, shared: bool) -> dict:
    """For /api/setup: what is switched on, in plain words."""
    return {
        "block_private_addresses": make_guard(settings, shared) is not None,
        "render_js": _flag(settings.get("render_js"), render.available()),
        "browser_available": render.available(),
        "offline_wait_seconds": float(settings.get("offline_wait_seconds", 60)),
    }
