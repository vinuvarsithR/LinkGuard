"""A small stand-in for Google's sign-in service, Drive and Docs, written from their documentation, for tests without the
internet. It proves that LinkGuard speaks the documented protocol; it does not prove that the real services agree.
"""
from __future__ import annotations

import base64
import copy
import json
import re
import time

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

APPS = "application/vnd.google-apps."
ROBOT = "linkguard@acme-tools.iam.gserviceaccount.com"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
KEY_FILE = json.dumps({
    "type": "service_account", "project_id": "acme-tools", "private_key_id": "k1", "client_email": ROBOT,
    "private_key": KEY.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                     serialization.NoEncryption()).decode(),
    "token_uri": "https://evil.example/token"})       # LinkGuard must not sign in at an address from a pasted file
FOLDER = "1Folder_ABCDEFGHIJKLMNOP"


def error(status: int, reason: str, message: str = "") -> JSONResponse:
    return JSONResponse({"error": {"code": status, "message": message or reason, "errors": [{"reason": reason}]}},
                        status_code=status)


def text(*pieces, start: int = 1, style: str = "NORMAL_TEXT") -> dict:
    """A paragraph of a Google Doc. Pieces: "words", ("words", address), ("words", address, {more style}) or
    {"chip": address}. Positions count UTF-16 units, and a zero is left out, as in the real one."""
    elements, at = [], start
    for p in pieces:
        if isinstance(p, dict):
            e, size = {"richLink": {"richLinkId": "r1", "richLinkProperties": {"title": "Budget", "uri": p["chip"]}}}, 1
        else:
            words, url, more = (p, "", {}) if isinstance(p, str) else (*p, {})[:3]
            e, size = {"textRun": {"content": words, "textStyle": dict(more) | ({"link": {"url": url}} if url else {})}}, \
                len(words.encode("utf-16-le")) // 2
        elements.append(({"startIndex": at} if at else {}) | {"endIndex": at + size} | e)
        at += size
    return {"paragraph": {"elements": elements, "paragraphStyle": {"namedStyleType": style}}}


def document(title: str, *body, more_tabs=(), **parts) -> dict:
    tab = {"tabProperties": {"tabId": "t.0"}, "documentTab": {"body": {"content": [{"sectionBreak": {}}, *body]}, **parts}}
    return {"title": title, "revisionId": "rev1", "tabs": [tab, *more_tabs]}


class FakeGoogle:
    def __init__(self):
        self.tokens: dict[str, str] = {}                 # token -> scope
        self.files: dict[str, dict] = {FOLDER: {"name": "HR", "mimeType": APPS + "folder", "parents": ["x"]}}
        self.docs: dict[str, dict] = {}
        self.uploads: dict[str, dict] = {}
        self.downloads: list[str] = []
        self.leaks: list[str] = []
        self.can_edit, self.docs_on = True, True
        self.typing = 0                                  # somebody types: this many saves come too late
        self.app = FastAPI()
        self.routes()

    # ------------------------------------------------------------ changed by the tests as if by colleagues
    def put(self, path: str, content, mime: str = "application/octet-stream", item: str = "") -> str:
        """Add a file (bytes) or a Google Doc (a document from above), with its folders; its id."""
        up, (*folders, name) = FOLDER, path.split("/")
        for f in folders:
            there = next((k for k, x in self.files.items() if x["name"] == f and up in x["parents"]), None)
            if there is None:
                there = f"1Dir_{len(self.files):016d}"
                self.files[there] = {"name": f, "mimeType": APPS + "folder", "parents": [up]}
            up = there
        item = item or f"1File_{len(self.files):016d}"
        self.files[item] = {"name": name, "mimeType": mime, "parents": [up], "revision": 1, "time": 1_700_000_000}
        if isinstance(content, dict):
            self.files[item]["mimeType"], self.docs[item] = APPS + "document", content
        else:
            self.files[item]["content"] = content
        return item

    def save(self, item: str, content: bytes):
        f = self.files[item]
        f["content"], f["revision"], f["time"] = content, f["revision"] + 1, f["time"] + 60

    def edited(self, item: str):
        """Somebody changed something in a Google Doc."""
        self.files[item]["time"] += 60
        self.docs[item]["revisionId"] = f"rev{self.files[item]['time']}"

    def show(self, item: str) -> dict:
        f = self.files[item]
        native = f["mimeType"].startswith(APPS)
        t = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(f.get("time", 1_700_000_000)))
        return {"id": item, "name": f["name"], "mimeType": f["mimeType"], "parents": f["parents"], "modifiedTime": t,
                "webViewLink": f"https://docs.google.com/document/d/{item}/edit" if native else
                f"https://drive.google.com/file/d/{item}/view", "trashed": f.get("trashed", False),
                "capabilities": {"canDownload": not f.get("no_download"), "canEdit": self.can_edit}} | (
            {} if native else {"size": str(len(f["content"])), "headRevisionId": f"{item}-{f['revision']}"})

    # ------------------------------------------------------------ the services
    def routes(self):
        app = self.app

        @app.middleware("http")
        async def gate(request: Request, call_next):
            path = request.url.path
            if path.startswith(("/drive/", "/upload/", "/docs/")):
                scope = self.tokens.get(request.headers.get("authorization", "").removeprefix("Bearer "))
                if scope is None:
                    return error(401, "authError")
                if request.method != "GET" and scope.endswith(".readonly"):
                    return error(403, "insufficientPermissions", "Request had insufficient authentication scopes.")
            elif "authorization" in request.headers:
                self.leaks.append(path)
            return await call_next(request)

        @app.post("/token")
        async def token(request: Request):
            form = await request.form()
            assert form["grant_type"] == "urn:ietf:params:oauth:grant-type:jwt-bearer"
            head, note, signature = form["assertion"].split(".")
            raw = [base64.urlsafe_b64decode(x + "=" * (-len(x) % 4)) for x in (head, note, signature)]
            claims = json.loads(raw[1])
            assert json.loads(raw[0])["alg"] == "RS256" and claims["exp"] - claims["iat"] == 3600
            assert claims["aud"] == f"{request.base_url}token"
            if claims["iss"] != ROBOT:
                return JSONResponse({"error": "invalid_grant", "error_description": "Invalid grant: account not found"},
                                    status_code=400)
            KEY.public_key().verify(raw[2], f"{head}.{note}".encode(), padding.PKCS1v15(), hashes.SHA256())
            t = f"g-{len(self.tokens)}"
            self.tokens[t] = claims["scope"]
            return {"access_token": t, "expires_in": 3599, "token_type": "Bearer"}

        @app.get("/drive/v3/files")
        def listing(q: str, fields: str, pageToken: str = "0"):
            """Two at a time."""
            assert "nextPageToken" in fields and q.endswith("and trashed = false")
            ups = set(re.findall(r"'([\w-]+)' in parents", q))
            rows = [self.show(k) for k, f in self.files.items() if ups & set(f["parents"]) and not f.get("trashed")]
            at = int(pageToken)
            return {"files": rows[at:at + 2]} | ({"nextPageToken": str(at + 2)} if at + 2 < len(rows) else {})

        @app.get("/drive/v3/files/{item}")
        def one(item: str, alt: str = "", supportsAllDrives: str = ""):
            if item not in self.files or supportsAllDrives != "true":
                return error(404, "notFound", f"File not found: {item}.")
            if alt == "media":
                self.downloads.append(self.files[item]["name"])
                return Response(self.files[item]["content"])
            return self.show(item)

        @app.get("/drive/v3/files/{item}/export")
        def export(item: str, mimeType: str):
            self.downloads.append(self.files[item]["name"])
            assert "openxmlformats" in mimeType
            return Response(self.files[item]["export"])

        @app.patch("/upload/drive/v3/files/{item}")
        def new_upload(item: str, request: Request, uploadType: str, supportsAllDrives: str):
            assert uploadType == "resumable" and supportsAllDrives == "true"
            if not self.can_edit:
                return error(403, "insufficientFilePermissions")
            self.uploads[f"u{len(self.uploads)}"] = {"item": item, "size": int(request.headers["x-upload-content-length"])}
            return Response("{}", headers={"Location": f"{request.base_url}resumable/u{len(self.uploads) - 1}"})

        @app.put("/resumable/{key}")
        async def put(key: str, request: Request):
            body = await request.body()
            assert len(body) == self.uploads[key]["size"]
            self.save(self.uploads[key]["item"], body)
            return self.show(self.uploads[key]["item"])

        @app.get("/docs/v1/documents/{item}")
        def read(item: str, includeTabsContent: str = ""):
            if not self.docs_on:
                return error(403, "accessNotConfigured", "Google Docs API has not been used in project 1 before.")
            if item not in self.docs:
                return error(404, "notFound", "Requested entity was not found.")
            assert includeTabsContent == "true"
            return copy.deepcopy(self.docs[item])

        @app.post("/docs/v1/documents/{item}:batchUpdate")
        async def change(item: str, request: Request):
            body, doc = await request.json(), self.docs[item]
            if self.typing:
                self.typing -= 1
                self.edited(item)
            if body["writeControl"]["requiredRevisionId"] != doc["revisionId"]:
                return error(400, "badRequest", "The required revision ID 'x' does not match the latest revision.")
            for r in body["requests"]:
                self._style(doc, r["updateTextStyle"])
            self.edited(item)
            return {"documentId": item}

    @staticmethod
    def _style(doc: dict, u: dict):
        """Like the real one: a new link also makes the text blue and underlined, unless the request says otherwise."""
        where, look = u["range"], u["textStyle"]
        for run in runs(doc, where.get("tabId", ""), where.get("segmentId", "")):
            if (run.get("startIndex", 0), run["endIndex"]) == (where["startIndex"], where["endIndex"]):
                style = run["textRun"]["textStyle"]
                style |= {"link": look["link"], "foregroundColor": "blue", "underline": True}
                for k in u["fields"].split(","):
                    style.pop(k, None)
                    style.update({k: look[k]} if k in look else {})
                return
        raise AssertionError(f"no text at {where}")


def runs(doc: dict, tab: str, segment: str):
    """Every piece of text in one part of a document."""
    def blocks(content):
        for b in content:
            yield from (e for e in b.get("paragraph", {}).get("elements", []) if "textRun" in e)
            for row in b.get("table", {}).get("tableRows", []):
                for cell in row["tableCells"]:
                    yield from blocks(cell["content"])

    def tabs(some):
        for t in some:
            yield t
            yield from tabs(t.get("childTabs", []))

    for t in tabs(doc["tabs"]):
        if t["tabProperties"]["tabId"] == tab:
            part = t["documentTab"]
            if not segment:
                yield from blocks(part["body"]["content"])
            for kind in ("headers", "footers", "footnotes"):
                if segment in part.get(kind, {}):
                    yield from blocks(part[kind][segment]["content"])
