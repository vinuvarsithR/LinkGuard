"""A small stand-in for Microsoft's sign-in service and Graph, written from their documentation, for tests without the
internet. It proves that LinkGuard speaks the documented protocol; it does not prove that the real service agrees.
"""
from __future__ import annotations

import base64
import email
import email.policy
import re
import threading
import time
from urllib.parse import quote, unquote

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response

TENANT, CLIENT, SECRET = "contoso.onmicrosoft.com", "11111111-2222-3333-4444-555555555555", "s3cret~Value"
HOST = "contoso.sharepoint.com"


def error(status: int, code: str, message: str = "", **headers) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message or code}}, status_code=status, headers=headers)


class FakeMicrosoft:
    def __init__(self):
        self.tokens: set[str] = set()
        self.mails: list = []                     # sent with sendMail
        self.mailboxes = {"alerts@contoso.com"}
        self.busy = 0                             # answer 429 this many times
        self.library = Library("b!docs", f"https://{HOST}/sites/HR/Shared%20Documents")
        self.sites = {"sites/HR": {"id": f"{HOST},aaa,bbb", "name": "HR", "displayName": "Human Resources",
                                   "webUrl": f"https://{HOST}/sites/HR"}}
        self.drives = [{"id": "b!docs", "name": "Documents", "webUrl": self.library.url, "driveType": "documentLibrary"},
                       {"id": "b!forms", "name": "Forms", "webUrl": f"https://{HOST}/sites/HR/FormServerTemplates",
                        "driveType": "documentLibrary"}]
        self.may_write = True
        self.app = FastAPI()
        self.routes()
        self.sharepoint_routes()

    def routes(self):
        app = self.app

        @app.post("/login/{tenant}/oauth2/v2.0/token")
        async def token(tenant: str, request: Request):
            form = await request.form()
            bad = None
            if tenant != TENANT:
                bad = "AADSTS90002: Tenant 'x' not found."
            elif form["client_id"] != CLIENT:
                bad = "AADSTS700016: Application with identifier 'x' was not found in the directory 'Contoso'."
            elif form["client_secret"] != SECRET:
                bad = "AADSTS7000215: Invalid client secret provided. Ensure the secret being sent is the client secret value."
            if bad:
                return JSONResponse({"error": "invalid_client", "error_description": bad + "\r\nTrace ID: 1"}, status_code=401)
            assert form["grant_type"] == "client_credentials" and form["scope"] == "https://graph.microsoft.com/.default"
            t = f"token-{len(self.tokens) + 1}"
            self.tokens.add(t)
            return {"token_type": "Bearer", "expires_in": 3599, "access_token": t}

        @app.middleware("http")
        async def gate(request: Request, call_next):
            if request.url.path.startswith("/v1.0/"):
                if request.headers.get("authorization", "").removeprefix("Bearer ") not in self.tokens:
                    return error(401, "InvalidAuthenticationToken")
                if self.busy > 0:
                    self.busy -= 1
                    return error(429, "TooManyRequests", **{"Retry-After": "0"})
            return await call_next(request)

        @app.post("/v1.0/users/{mailbox}/sendMail")
        async def send_mail(mailbox: str, request: Request):
            if mailbox not in self.mailboxes:
                return error(404, "ErrorInvalidUser", "The requested user 'x' is invalid.")
            assert request.headers["content-type"] == "text/plain"
            raw = base64.b64decode(await request.body(), validate=True)
            self.mails.append(email.message_from_bytes(raw, policy=email.policy.default))
            return Response(status_code=202)


    # ------------------------------------------------------------ SharePoint
    def sharepoint_routes(self):
        app, lib = self.app, self.library

        @app.get("/v1.0/sites/{rest:path}")
        def site(rest: str):
            if rest.endswith("/drives"):
                return {"value": self.drives}
            host, _, path = rest.partition(":/")
            return self.sites.get(path) if host == HOST and path in self.sites else error(404, "itemNotFound")

        @app.get("/v1.0/drives/{drive}/root/delta")
        def delta(drive: str, request: Request):
            """Three at a time, and every changed item twice (first as it was), which the real one may do."""
            if self.library.broken_page is not None and int(request.query_params.get("token", 0)) >= lib.broken_page:
                return error(500, "generalException")
            assert drive == lib.id and "eTag" in request.query_params["$select"]
            rows = [{"id": "root", "name": "root", "root": {}, "folder": {}}]
            for i in lib.items.values():
                if i["version"] > 1:
                    rows.append(lib.show(i, in_list=True) | {"name": "old-" + i["name"], "eTag": "old"})
                rows.append(lib.show(i, in_list=True))
            rows.append({"id": "gone", "name": "gone.docx", "file": {}, "deleted": {"state": "deleted"}})
            at = int(request.query_params.get("token", 0))
            page = {"value": rows[at:at + 3]}
            if at + 3 < len(rows):
                page["@odata.nextLink"] = (f"{str(request.base_url).rstrip('/')}/v1.0/drives/{drive}/root/delta?token={at + 3}"
                                           f"&%24select={quote(request.query_params['$select'])}")
            return page

        @app.get("/v1.0/drives/{drive}/items/{item}/children")
        def children(drive: str, item: str):
            return {"value": [lib.show(i) for i in lib.items.values() if i["up"] == item]}

        @app.get("/v1.0/drives/{drive}/items/{item}")
        def one(drive: str, item: str):
            if item in lib.items and lib.items[item].get("hidden"):
                return error(403, "accessDenied", "Access denied")
            return lib.show(lib.items[item]) if item in lib.items else error(404, "itemNotFound")

        @app.get("/v1.0/drives/{drive}/items/{item}/content")
        def content(drive: str, item: str, request: Request):
            if item not in lib.items:
                return error(404, "itemNotFound")
            lib.downloads.append(lib.items[item]["name"])
            return RedirectResponse(f"{request.base_url}download/{item}?tempauth=key", status_code=302)

        @app.get("/download/{item}")
        def download(item: str, request: Request):
            if "authorization" in request.headers:
                lib.leaks.append(request.url.path)
            if lib.items[item].get("refuse"):
                return Response(status_code=404)
            return Response(lib.items[item]["content"])

        @app.get("/v1.0/drives/{drive}/{path:path}")
        def by_path(drive: str, path: str):
            i = lib.find(path.removeprefix("root").removeprefix(":/")) if path.startswith("root") else None
            return lib.show(i) if i else error(404, "itemNotFound")

        @app.post("/v1.0/drives/{drive}/items/{item}/createUploadSession")
        def new_upload(drive: str, item: str, request: Request):
            i = lib.items[item]
            if not self.may_write:
                return error(403, "accessDenied")
            if i.get("locked"):
                return error(423, "resourceLocked")
            if request.headers["if-match"] != lib.tag(i):
                return error(412, "resourceModified")
            lib.uploads[f"up{len(lib.uploads)}"] = {"item": item, "tag": lib.tag(i), "bytes": b""}
            return {"uploadUrl": f"{request.base_url}upload/up{len(lib.uploads) - 1}?tempauth=key"}

        @app.put("/upload/{key}")
        async def put(key: str, request: Request):
            if "authorization" in request.headers:
                lib.leaks.append(request.url.path)
            up, body = lib.uploads[key], await request.body()
            first, last, size = map(int, re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", request.headers["content-range"]).groups())
            assert first == len(up["bytes"]) and len(body) == last - first + 1
            assert last + 1 == size or len(body) % (320 * 1024) == 0
            up["bytes"] += body
            if last + 1 < size:
                return JSONResponse({"nextExpectedRanges": [f"{last + 1}-"]}, status_code=202)
            i = lib.items[up["item"]]
            if lib.tag(i) != up["tag"]:
                return error(412, "resourceModified")
            lib.save(up["item"], lib.on_save(up["bytes"]))
            return lib.show(i)

        @app.get("/v1.0/shares/{token}/driveItem")
        def shared(token: str):
            raw = token.removeprefix("u!")
            url = base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)).decode()
            return {"id": "x", "name": "x"} if url in lib.shared else error(403, "accessDenied")


class Library:
    """The documents of one SharePoint library, changed by the tests as if by colleagues."""

    def __init__(self, drive_id: str, url: str):
        self.id, self.url = drive_id, url
        self.items: dict[str, dict] = {}
        self.uploads: dict[str, dict] = {}
        self.downloads: list[str] = []
        self.shared: set[str] = set()                   # sharing links that open something
        self.leaks: list[str] = []                      # requests that carried our token where it must not go
        self.broken_page: int | None = None             # the listing breaks off here
        self.on_save = lambda content: content          # SharePoint writes its own properties into Office files

    def put(self, path: str, content: bytes) -> str:
        """Add a file, with its folders; its id."""
        up, parts = "root", path.split("/")
        for n, name in enumerate(parts):
            there = next((k for k, i in self.items.items() if i["up"] == up and i["name"] == name), None)
            if there is None:
                there = f"item{len(self.items) + 1}"
                self.items[there] = {"id": there, "name": name, "up": up, "version": 1, "modified": 1_700_000_000,
                                     "content": content if n == len(parts) - 1 else None}
            up = there
        return up

    def save(self, item: str, content: bytes):
        i = self.items[item]
        i["content"], i["version"], i["modified"] = content, i["version"] + 1, i["modified"] + 60

    def touch(self, item: str, **changes):
        """Something other than the content changed: a name, a folder, a column."""
        self.items[item].update(changes)
        self.items[item]["version"] += 1

    def tag(self, i: dict) -> str:
        return f'"{{{i["id"].upper()}}},{i["version"]}"'

    def path(self, i: dict) -> str:
        return (self.path(self.items[i["up"]]) + "/" if i["up"] != "root" else "") + i["name"]

    def find(self, path: str) -> dict | None:
        return next((i for i in self.items.values() if self.path(i).lower() == unquote(path).lower()), None)

    def show(self, i: dict, in_list: bool = False) -> dict:
        out = {"id": i["id"], "name": i["name"], "eTag": self.tag(i), "parentReference": {"driveId": self.id, "id": i["up"]},
               "webUrl": self.url + "/" + quote(self.path(i)),
               "lastModifiedDateTime": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(i["modified"]))}
        if i["content"] is None:
            return out | {"folder": {"childCount": 1}}
        return out | {"file": {}, "size": i.get("size", len(i["content"]))} | ({"malware": {}} if i.get("malware") else {})


def serve(app) -> tuple[uvicorn.Server, str]:
    """Run an app on a free port in the background; the server object and its address."""
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="error"))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.01)
    return server, f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"
