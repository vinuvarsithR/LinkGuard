"""Regression tests for lost fixes, offline scans, linked documents, JavaScript pages and private addresses.
No network needed.   Run:  python -m pytest -q"""
import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pipeline.writeback import apply_changes, fixed_files
from pipeline.linkdb import LinkDB, VOLATILE
from pipeline import check as checkmod
from pipeline.check import Checker, classify, Fetch, kind_of, document_title_text
from pipeline.netguard import AddressGuard, BlockedAddress, ip_is_public
from pipeline.render import needs_js

A = "https://old.example.org/a"
B = "https://old.example.org/b"


def _item(doc, old, new):
    return {"doc_path": str(doc), "old_raw": old, "new_url": new, "key": old, "clickable": True, "location": "line 1"}


# ---------------------------------------------------------------- bug 1: same file name in two folders

def test_same_name_in_two_folders_both_kept(tmp_path):
    root = tmp_path / "docs"
    (root / "hr").mkdir(parents=True)
    (root / "it").mkdir()
    hr, it = root / "hr" / "policy.md", root / "it" / "policy.md"
    hr.write_text(f"HR [x]({A})\n", encoding="utf-8")
    it.write_text(f"IT [x]({A})\n", encoding="utf-8")
    run = tmp_path / "run"
    log = apply_changes(run, [_item(hr, A, "https://new/hr"), _item(it, A, "https://new/it")], root=root)
    assert [r["status"] for r in log] == ["applied", "applied"]
    assert fixed_files(run) == ["hr/policy.fixed.md", "it/policy.fixed.md"]
    assert "https://new/hr" in (run / "fixed" / "hr" / "policy.fixed.md").read_text()
    assert "https://new/it" in (run / "fixed" / "it" / "policy.fixed.md").read_text()
    assert (run / "backup" / "hr" / "policy.md").read_text().startswith("HR")
    assert (run / "backup" / "it" / "policy.md").read_text().startswith("IT")
    assert A in hr.read_text() and A in it.read_text()          # originals untouched


# ---------------------------------------------------------------- bug 2: second round of approvals

def test_second_round_keeps_the_first(tmp_path):
    root = tmp_path / "docs"
    root.mkdir()
    doc = root / "guide.md"
    doc.write_text(f"[a]({A}) and [b]({B})\n", encoding="utf-8")
    run = tmp_path / "run"
    apply_changes(run, [_item(doc, A, "https://new/a")], root=root)
    log = apply_changes(run, [_item(doc, B, "https://new/b")], root=root)
    assert log[0]["status"] == "applied"
    out = (run / "fixed" / "guide.fixed.md").read_text()
    assert "https://new/a" in out and "https://new/b" in out
    # changing your mind about A later: the newest approval wins, B stays fixed
    apply_changes(run, [_item(doc, A, "https://newer/a")], root=root)
    out = (run / "fixed" / "guide.fixed.md").read_text()
    assert "https://newer/a" in out and "https://new/b" in out and "https://new/a)" not in out


# ---------------------------------------------------------------- bug 3: lost connection

def test_network_failures_are_never_cached():
    for label in ("DNS_FAILURE", "CONNECTION_FAILURE", "TIMEOUT", "OFFLINE"):
        assert label in VOLATILE


def test_offline_is_not_called_dead(tmp_path, monkeypatch):
    ck = Checker(retries=0, use_wayback=False, connectivity_probes=("https://probe.invalid/",), offline_wait=0)

    def down(url, ua=None, max_hops=15):
        raise httpx.ConnectError("[Errno -3] Temporary failure in name resolution")
    monkeypatch.setattr(ck, "_fetch_once", down)
    monkeypatch.setattr(checkmod.httpx, "get", lambda *a, **k: (_ for _ in ()).throw(httpx.ConnectError("down")))
    r = classify(ck, A, A, "web")
    assert r.label == "OFFLINE" and r.group == "unknown"
    assert not ck._dead_hosts                                   # the site is not remembered as dead
    db = LinkDB(tmp_path / "lg.db")
    db.put_check(A, r.to_dict())
    assert db.get_check(A) is None                              # and the answer is not reused next scan


def test_dead_site_with_working_internet_is_dead(monkeypatch):
    ck = Checker(retries=0, use_wayback=False, connectivity_probes=("https://probe.example/",), offline_wait=0)

    def gone(url, ua=None, max_hops=15):
        raise httpx.ConnectError("[Errno -2] Name or service not known")
    monkeypatch.setattr(ck, "_fetch_once", gone)
    monkeypatch.setattr(checkmod.httpx, "get", lambda *a, **k: None)   # probe answers: we are online
    monkeypatch.setattr(checkmod.socket, "getaddrinfo", lambda *a, **k: (_ for _ in ()).throw(OSError("nx")))
    assert classify(ck, A, A, "web").label == "DNS_FAILURE"


def test_connection_comes_back_during_wait(monkeypatch):
    ck = Checker(retries=0, use_wayback=False, connectivity_probes=("https://probe.example/",), offline_wait=1)
    state = {"online": False}

    def fetch_once(url, ua=None, max_hops=15):
        if not state["online"]:
            raise httpx.ConnectError("[Errno -3] Temporary failure in name resolution")
        f = Fetch(url=url, final_url=url, status=200, chain=[[200, url]], title="Fine", text="x" * 3000,
                  content_type="text/html", kind="html")
        return f

    def probe(*a, **k):
        if not state["online"]:
            state["online"] = True          # the connection returns while we wait
            raise httpx.ConnectError("down")
    monkeypatch.setattr(ck, "_fetch_once", fetch_once)
    monkeypatch.setattr(checkmod.httpx, "get", probe)
    monkeypatch.setattr(checkmod.time, "sleep", lambda s: None)
    r = classify(ck, "https://example.org/", "https://example.org/", "web", light=True)
    assert r.label == "OK"


# ---------------------------------------------------------------- linked PDFs and other non-pages

def _pdf_bytes(text: str) -> bytes:
    import pymupdf
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), text)
    doc.set_metadata({"title": "Annual Safety Report"})
    data = doc.tobytes()
    doc.close()
    return data


def test_linked_pdf_is_read_as_a_document():
    data = _pdf_bytes("Chapter one explains the fire drill procedure.")
    assert kind_of("application/pdf", "https://x/r.pdf", data[:8]) == "pdf"
    assert kind_of("application/octet-stream", "https://x/r", data[:8]) == "pdf"
    title, text = document_title_text(data, "pdf")
    assert title == "Annual Safety Report" and "fire drill" in text
    assert kind_of("image/png", "https://x/a.png", b"\x89PNG") == "binary"
    assert kind_of("text/html; charset=utf-8", "https://x/", b"<!doctype") == "html"


def test_fetch_reads_a_linked_pdf(monkeypatch):
    data = _pdf_bytes("The grading policy is described here in full.")

    def handler(request):
        return httpx.Response(200, headers={"content-type": "application/pdf"}, content=data)
    ck = Checker(retries=0, use_wayback=False, check_network=False)
    ck.client = httpx.Client(transport=httpx.MockTransport(handler))
    f = ck.fetch("https://files.example.org/policy.pdf")
    assert f.kind == "pdf" and f.title == "Annual Safety Report" and "grading policy" in f.text


# ---------------------------------------------------------------- JavaScript pages

SHELL = '<html><head><title>App</title><script src="/main.js"></script></head><body><div id="root"></div></body></html>'


def test_js_shell_detection():
    assert needs_js("html", 200, SHELL, "")
    assert not needs_js("html", 200, "<html><body>" + "words " * 300 + "</body></html>", "words " * 300)
    assert not needs_js("pdf", 200, SHELL, "")


def test_js_shell_without_browser_is_not_judged(monkeypatch):
    def handler(request):
        return httpx.Response(200, headers={"content-type": "text/html"}, content=SHELL.encode())
    ck = Checker(retries=0, use_wayback=False, check_network=False)
    ck.client = httpx.Client(transport=httpx.MockTransport(handler))
    r = classify(ck, "https://app.example.org/docs/page", "https://app.example.org/docs/page", "web")
    assert r.label == "BLOCKED" and "JavaScript" in r.rule      # never a false SOFT_404 from two empty shells


def test_js_shell_with_browser_uses_rendered_text(monkeypatch):
    from pipeline.render import Rendered

    class FakeRenderer:
        def render(self, url):
            if "docs/page" in url:
                return Rendered(True, title="Install guide", text="Step one: download the installer. " * 40,
                                final_url=url, status=200)
            return Rendered(True, title="Not found", text="Sorry, page not found", final_url=url, status=200)

    def handler(request):
        return httpx.Response(200, headers={"content-type": "text/html"}, content=SHELL.encode())
    ck = Checker(retries=0, use_wayback=False, check_network=False, renderer=FakeRenderer())
    ck.client = httpx.Client(transport=httpx.MockTransport(handler))
    good = classify(ck, "https://app.example.org/docs/page", "https://app.example.org/docs/page", "web")
    assert good.label == "OK" and good.title == "Install guide"
    bad = classify(ck, "https://app.example.org/docs/gone", "https://app.example.org/docs/gone", "web")
    assert bad.label == "SOFT_404"


# ---------------------------------------------------------------- private addresses on a shared server

def test_private_addresses_are_refused():
    import ipaddress
    for ip in ("127.0.0.1", "10.1.2.3", "172.16.0.9", "192.168.1.1", "169.254.169.254", "100.64.1.1", "::1",
               "fd00::1", "::ffff:10.0.0.1", "0.0.0.0"):
        assert not ip_is_public(ipaddress.ip_address(ip)), ip
    assert ip_is_public(ipaddress.ip_address("93.184.216.34"))
    g = AddressGuard()
    with pytest.raises(BlockedAddress):
        g.check_host("10.0.0.5")
    with pytest.raises(BlockedAddress):
        g.check_host("localhost")
    AddressGuard(allow_hosts=["localhost"]).check_host("localhost")
    AddressGuard(allow_cidrs=["10.0.0.0/8"]).check_host("10.0.0.5")


def test_guard_blocks_in_classify():
    ck = Checker(retries=0, use_wayback=False, check_network=False, guard=AddressGuard())
    r = classify(ck, "http://127.0.0.1:6379/", "http://127.0.0.1:6379/", "web")
    assert r.label == "BLOCKED" and "private" in r.rule


def test_guard_pins_the_checked_address(monkeypatch):
    """A name that is public when checked but private when connecting (DNS rebinding) is still refused,
    because the connection goes to the address that was checked, and every lookup is checked."""
    import socket
    answers = iter([[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 80))]])
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: next(answers))
    g = AddressGuard()
    with pytest.raises(BlockedAddress):
        g.resolve_checked("rebind.example", 80)
