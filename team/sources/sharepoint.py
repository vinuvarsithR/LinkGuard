"""SharePoint and OneDrive for Business document libraries, through Microsoft Graph.

One connection is one document library (or one folder in it). LinkGuard signs in as an app, so it sees what the
administrator gave that app, not what one person may see.
"""
from __future__ import annotations

import base64
import re
from pathlib import Path
from typing import Iterator
from urllib.parse import parse_qs, quote, unquote, urlsplit

from ..common import Problem, clean_id, clean_text
from ..graph import Graph
from ..web import error_of, json_of
from . import Changed, RemoteFile, seconds

FIELDS = "id,name,eTag,size,webUrl,file,folder,package,deleted,root,parentReference,lastModifiedDateTime,malware"
CHUNK = 320 * 1024 * 16          # upload in pieces of 5 MB; Graph wants multiples of 320 KiB
HOST = re.compile(r"[a-z0-9-]+\.sharepoint\.com")


class SharePoint:
    type = "sharepoint"
    title = "SharePoint"
    secret_field, ask_secret = "client_secret", "Enter the client secret"

    def __init__(self, settings: dict, secret: str, allow_write: bool = False):
        self.s, self.allow_write = settings, allow_write
        self.graph = Graph(settings["tenant_id"], settings["client_id"], secret)

    def close(self):
        self.graph.close()

    # ------------------------------------------------------------ settings
    @staticmethod
    def clean(body: dict, old: dict) -> dict:
        """The form fields, checked. Nothing is asked of Microsoft yet."""
        get = lambda k: body[k] if body.get(k) is not None else old.get(k, "")
        host, path = site_address(get("site_url"))
        return {"tenant_id": clean_id(get("tenant_id"), "tenant_id", "the tenant ID"),
                "client_id": clean_id(get("client_id"), "client_id", "the client ID"),
                "site_url": f"https://{host}{path}",
                "library": clean_text(get("library"), "library", "a library", max_len=255, required=False),
                "folder": clean_text(get("folder"), "folder", "a folder", max_len=400, required=False).strip("/\\ ")
                .replace("\\", "/")}

    @staticmethod
    def secret_from(typed: str) -> str:
        return typed.strip()

    @staticmethod
    def same_account(new: dict, old: dict) -> bool:
        """May the saved client secret be used with the new settings?"""
        return all(new[k] == old.get(k) for k in ("tenant_id", "client_id"))

    def find(self) -> dict:
        """Look up the site, the library and the folder. Returns the settings with what was found, plus "message" and
        "libraries" for the form."""
        site = self._site()
        libraries = list(self._pages(f"/sites/{site['id']}/drives", **{"$select": "id,name,webUrl,driveType"}))
        names = [d["name"] for d in libraries]
        if not libraries:
            raise Problem(f"The site {site.get('displayName')} has no document library the app may see.", status=502,
                          field="site_url")
        found = {"site_name": site.get("displayName") or site.get("name") or "", "libraries": names,
                 "message": f"Found the site {site.get('displayName')} with "
                            f"{len(names)} {'library' if len(names) == 1 else 'libraries'}"}
        library = self._choose(libraries)
        s = {**self.s, "library": library["name"], "library_url": library["webUrl"], "drive_id": library["id"],
             "folder_id": "", "site_name": found["site_name"]}
        if s["folder"]:
            r = self.graph.call("GET", f"/drives/{s['drive_id']}/root:/{quote(s['folder'])}")
            item = json_of(r)
            if r.status_code == 404 or (r.status_code == 200 and "folder" not in item):
                raise Problem(f"There is no folder {s['folder']} in the library {library['name']}.", status=502,
                              field="folder")
            if r.status_code != 200:
                raise self.graph.refusal(r)
            s["folder_id"] = item["id"]
        s["site_url"] = site["webUrl"]
        return {**found, "settings": s}

    def _site(self) -> dict:
        """The site of the pasted address. People paste whatever page they have open, such as a library or a document,
        so the address is cut back until it is a site; but never past /sites/NAME, that would be another site."""
        host, path = site_address(self.s["site_url"])
        parts = [p for p in path.split("/") if p]
        least = 2 if parts and parts[0].lower() in ("sites", "teams", "personal") else 0
        while True:
            r = self.graph.call("GET", f"/sites/{host}" + (":/" + quote("/".join(parts)) if parts else ""))
            if r.status_code == 200:
                return json_of(r)
            if r.status_code in (400, 404) and len(parts) > least:
                parts.pop()
                continue
            if r.status_code in (401, 403):
                raise Problem("The app may not read this site. In Entra it needs the application permission "
                              f"Sites.Read{'Write' if self.allow_write else ''}.All with admin consent (or "
                              "Sites.Selected and access to this site).", status=502, field="site_url")
            if r.status_code in (400, 404):
                said = error_of(r)[1]
                raise Problem(f"There is no site at https://{host}/{'/'.join(parts)} that the app may see."
                              + (f" Microsoft says: {said[:200]}" if said else ""), status=502, field="site_url")
            raise self.graph.refusal(r)

    def _choose(self, libraries: list[dict]) -> dict:
        wanted = self.s["library"].casefold()
        if wanted:
            for d in libraries:            # by its name, or as it is written in addresses ("Shared Documents")
                if wanted in (d["name"].casefold(), unquote(d["webUrl"].rstrip("/").rsplit("/", 1)[-1]).casefold()):
                    return d
            raise Problem(f"There is no library called {self.s['library']} here. This site has: "
                          + ", ".join(d["name"] for d in libraries), status=502, field="library")
        pasted = unquote(self.s["site_url"]).casefold() + "/"
        for d in libraries:                # the pasted address may be one of the library itself
            if pasted.startswith(unquote(d["webUrl"]).casefold().rstrip("/") + "/"):
                return d
        for d in libraries:
            if d["name"].casefold() in ("documents", "shared documents"):
                return d
        return libraries[0]

    def place(self) -> str:
        host, path = site_address(self.s["site_url"])
        return f"{host}{path}, {self.s['library']}" + (f"/{self.s['folder']}" if self.s.get("folder") else "")

    # ------------------------------------------------------------ reading
    def _pages(self, url: str, **params) -> Iterator[dict]:
        page = self.graph.get(url, **params)
        while True:
            yield from page.get("value", [])
            if not page.get("@odata.nextLink"):
                return
            page = self.graph.get(page["@odata.nextLink"])

    def files(self) -> Iterator[RemoteFile]:
        """Every file. A whole library comes from "delta", which lists it in a few big pages; one folder is walked,
        because delta only works from the top."""
        if self.s.get("folder_id"):
            todo = [(self.s["folder_id"], tuple(self.s["folder"].split("/")))]
            while todo:
                folder, parts = todo.pop()
                for it in self._pages(f"/drives/{self.s['drive_id']}/items/{folder}/children",
                                      **{"$top": 500, "$select": FIELDS}):
                    if "folder" in it:
                        todo.append((it["id"], parts + (it["name"],)))
                    elif "file" in it:
                        yield self._file(it, parts)
            return
        folders: dict[str, tuple[str, str]] = {}      # id -> (id of the folder it is in, name)
        found: dict[str, tuple[str, RemoteFile]] = {}
        for it in self._pages(f"/drives/{self.s['drive_id']}/root/delta", **{"$top": 500, "$select": FIELDS}):
            up = (it.get("parentReference") or {}).get("id", "")
            folders.pop(it["id"], None)               # listed twice: the last one counts
            found.pop(it["id"], None)
            if "deleted" in it or "root" in it:
                continue
            if "folder" in it:
                folders[it["id"]] = (up, it["name"])
            elif "file" in it:
                found[it["id"]] = (up, self._file(it))
        for up, f in found.values():
            parts = f.parts
            while up in folders and len(parts) < 200:
                up, name = folders[up]
                parts = (name,) + parts
            f.parts = parts
            yield f

    @staticmethod
    def _file(it: dict, folders: tuple[str, ...] = ()) -> RemoteFile:
        return RemoteFile(id=it["id"], parts=folders + (it["name"],), version=it.get("eTag", ""), size=it.get("size", 0),
                          modified=seconds(it.get("lastModifiedDateTime", "")), web_url=it.get("webUrl", ""),
                          refused="SharePoint reports malware in it" if "malware" in it else "")

    def _item(self, item_id: str) -> str:
        return f"/drives/{self.s['drive_id']}/items/{quote(item_id)}"

    def get(self, item_id: str) -> RemoteFile | None:
        r = self.graph.call("GET", self._item(item_id), params={"$select": FIELDS})
        if r.status_code == 404:
            return None
        if r.status_code != 200:
            raise self.graph.refusal(r)
        return self._file(json_of(r))

    def download(self, f: RemoteFile, to: Path, limit: int = 0) -> int:
        r = self.graph.call("GET", self._item(f.id) + "/content")
        if r.status_code == 302:                 # a ready-made address that needs no sign-in, good for a short time
            return self.graph.save(r.headers["location"], to, limit=limit)
        if r.status_code != 200:
            raise self.graph.refusal(r)
        to.write_bytes(r.content)
        return len(r.content)

    # ------------------------------------------------------------ writing
    def upload(self, f: RemoteFile, content: Path) -> RemoteFile:
        """Save new content as a new version of the same document (SharePoint keeps the old ones in its version
        history). SharePoint itself refuses when the document is not the version `f` describes any more."""
        r = self.graph.call("POST", self._item(f.id) + "/createUploadSession", headers={"If-Match": f.version},
                            json={"item": {"@microsoft.graph.conflictBehavior": "replace"}})
        if r.status_code != 200:
            raise self._not_saved(r)
        address, size, answer = json_of(r)["uploadUrl"], content.stat().st_size, None
        with open(content, "rb") as file:
            for start in range(0, size, CHUNK):
                piece = file.read(CHUNK)
                # this address already holds the permission: signing in to it as well would be refused
                answer = self.graph.http.put(address, content=piece, headers={
                    "Content-Range": f"bytes {start}-{start + len(piece) - 1}/{size}"}, timeout=300)
                if answer.status_code not in (200, 201, 202):
                    self.graph.http.delete(address)
                    raise self._not_saved(answer)
        return self._file(json_of(answer))

    def _not_saved(self, r) -> Exception:
        code, _ = error_of(r)
        if r.status_code in (409, 412):
            return Changed()
        if r.status_code == 423 or code in ("resourceLocked", "notAllowed"):
            return Problem("somebody has this document open or checked out; try again when it is closed", status=409)
        if r.status_code == 403:
            return Problem("the app may only read this library. In Entra it needs the application permission "
                           "Sites.ReadWrite.All with admin consent", status=403)
        return self.graph.refusal(r)

    # ------------------------------------------------------------ links in documents
    def owns(self, url: str) -> bool:
        return (urlsplit(url).hostname or "").lower() == site_address(self.s["site_url"])[0]

    def look(self, url: str) -> tuple[str, str] | None:
        inside = self.path_in_library(url)
        if inside is not None:
            r = self.graph.call("GET", f"/drives/{self.s['drive_id']}/root" + (f":/{quote(inside)}" if inside else ""),
                                params={"$select": "id,name"})
            if r.status_code == 200:
                return "OK", f"it is in the SharePoint library {self.s['library']}"
            if r.status_code == 404:
                return "LOCAL_MISSING", f"it is not in the SharePoint library {self.s['library']} any more"
            return None
        token = base64.urlsafe_b64encode(url.encode("utf-8")).decode("ascii").rstrip("=")
        r = self.graph.call("GET", f"/shares/u!{token}/driveItem", params={"$select": "id,name"})
        return ("OK", "SharePoint opens it for LinkGuard") if r.status_code == 200 else None

    def path_in_library(self, url: str) -> str | None:
        """The document's path below the connected library ("" for the library itself), when the address spells it out."""
        u = urlsplit(url)
        # "Copy link" can make /:w:/r/sites/HR/Shared Documents/a.docx?d=...: the plain address with a prefix
        inside = _below(re.sub(r"^/:[a-z]:/r/", "/", unquote(u.path)), self.s["library_url"])
        if inside and inside.lower().startswith("forms/"):         # the library's own page, showing one folder
            query = parse_qs(u.query)
            shown = (query.get("id") or query.get("RootFolder") or [""])[0]
            inside = _below(shown, self.s["library_url"]) or ""
        return inside

    def address_of(self, path: str) -> str:
        """The plain address of a document, for links to it."""
        return self.s["library_url"].rstrip("/") + "/" + quote(path)


def _below(path: str, library_url: str) -> str | None:
    """"Policies/a.docx" for "/sites/HR/Shared Documents/Policies/a.docx"; None when it is somewhere else.
    SharePoint does not care about upper and lower case."""
    root = [p for p in unquote(urlsplit(library_url).path).split("/") if p]
    parts = [p for p in path.split("/") if p]
    if [p.lower() for p in parts[:len(root)]] != [p.lower() for p in root]:
        return None
    return "/".join(parts[len(root):])


def site_address(value) -> tuple[str, str]:
    """("contoso.sharepoint.com", "/sites/HR") from any address people may paste, also of a library or a sharing link."""
    v = str(value or "").strip()
    try:
        u = urlsplit(v if "://" in v else "https://" + v)
        host, path = (u.hostname or "").lower(), unquote(u.path)
    except ValueError:
        host, path = "", ""
    if not HOST.fullmatch(host):
        raise Problem("Paste the address of the SharePoint site, such as https://contoso.sharepoint.com/sites/HR",
                      field="site_url")
    shared = re.match(r"/:[a-z]:/([a-z])/([^/]*)(.*)", path)
    if shared:
        kind, first, rest = shared.groups()
        path = {"s": f"/sites/{first}", "t": f"/teams/{first}"}.get(kind, f"/{first}{rest}")
    path = re.sub(r"/(_layouts|SitePages|Forms|Lists)(/.*)?$", "", path, flags=re.I)
    return host, path.rstrip("/")
