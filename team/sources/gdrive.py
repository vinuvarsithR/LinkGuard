"""Google Drive: one folder or shared drive, through a service account that the folder was shared with.

A service account is a robot with its own email address. It sees nothing of the company's Drive except the folders
people share with that address, exactly like a colleague.

Google Docs are not files. LinkGuard reads them through the Docs API, keeps a simple HTML version for scanning, and
changes a link by changing just that link in the live document. Sheets and Slides are exported for scanning; their links
have to be changed by hand.
"""
from __future__ import annotations

import base64
import json
import re
import time
from html import escape
from pathlib import Path
from typing import Iterator
from urllib.parse import parse_qs, quote, urlsplit

from ..common import Problem
from ..web import Api, Unreachable, error_of, json_of
from . import Changed, RemoteFile, seconds

TOKEN = "https://oauth2.googleapis.com/token"
DRIVE = "https://www.googleapis.com/drive/v3"
UPLOAD = "https://www.googleapis.com/upload/drive/v3"
DOCS = "https://docs.googleapis.com/v1"
SCOPE = "https://www.googleapis.com/auth/drive"

APPS = "application/vnd.google-apps."
NATIVE = {APPS + "document": "document", APPS + "spreadsheet": "spreadsheet", APPS + "presentation": "presentation"}
OFFICE = "application/vnd.openxmlformats-officedocument."
EXPORT = {"spreadsheet": OFFICE + "spreadsheetml.sheet", "presentation": OFFICE + "presentationml.presentation"}
FIELDS = ("id,name,mimeType,parents,size,modifiedTime,md5Checksum,headRevisionId,webViewLink,trashed,driveId,"
          "capabilities(canDownload,canEdit)")
ID = r"([A-Za-z0-9_-]{15,})"


class Google(Api):
    name = "Google"

    def __init__(self, key: dict, scope: str):
        super().__init__()
        self.key, self.scope = key, scope
        self.homes = (DRIVE + "/", UPLOAD + "/", DOCS + "/")

    def sign_in(self) -> tuple[str, float]:
        """A service account proves who it is by signing a short note with its private key (RFC 7523)."""
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding
        now = int(time.time())
        note = ".".join(_b64(json.dumps(x).encode()) for x in (
            {"alg": "RS256", "typ": "JWT", "kid": self.key["private_key_id"]},
            {"iss": self.key["client_email"], "scope": self.scope, "aud": TOKEN, "iat": now, "exp": now + 3600}))
        private = serialization.load_pem_private_key(self.key["private_key"].encode(), password=None)
        signature = private.sign(note.encode(), padding.PKCS1v15(), hashes.SHA256())
        r = self.post_sign_in(TOKEN, grant_type="urn:ietf:params:oauth:grant-type:jwt-bearer",
                              assertion=note + "." + _b64(signature))
        body = json_of(r)
        if r.status_code == 200 and body.get("access_token"):
            return body["access_token"], float(body.get("expires_in") or 3600)
        why = str(body.get("error_description") or body.get("error") or f"error {r.status_code}")
        if "iat" in why or "timeframe" in why:
            raise Problem("Google refused the sign-in because this computer's clock is wrong. Set the time and try again.",
                          status=502)
        if body.get("error") in ("invalid_grant", "invalid_client"):
            raise Problem("Google does not accept this key any more. Make a new key for the service account and paste it "
                          f"here. ({why[:200]})", status=502, field="service_account_json")
        raise Problem(f"Google refused the sign-in: {why[:300]}", status=502)

    def is_busy(self, r) -> bool:
        return super().is_busy(r) or (r.status_code == 403 and error_of(r)[0] in ("rateLimitExceeded",
                                                                                   "userRateLimitExceeded"))

    def refusal(self, r) -> Problem:
        code, message = error_of(r)
        if code in ("accessNotConfigured", "SERVICE_DISABLED") or "has not been used in project" in message:
            which = "Docs" if str(r.request.url).startswith(DOCS) else "Drive"
            return Problem(f"The Google {which} API is switched off for this service account's project. Switch it on in "
                           "Google Cloud (APIs & Services, Library) and try again in a minute.", status=502,
                           field="service_account_json")
        return super().refusal(r)


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


class GoogleDrive:
    type = "gdrive"
    title = "Google Drive"
    secret_field, ask_secret = "service_account_json", "Paste the key file of the service account"

    def __init__(self, settings: dict, secret: str, allow_write: bool = False):
        self.s, self.allow_write = settings, allow_write
        # read-only until somebody switches writing on, whatever the folder's sharing would allow
        self.google = Google(json.loads(secret), SCOPE if allow_write else SCOPE + ".readonly")

    def close(self):
        self.google.close()

    # ------------------------------------------------------------ settings
    @staticmethod
    def clean(body: dict, old: dict) -> dict:
        url = body["folder_url"] if body.get("folder_url") is not None else old.get("folder_url", "")
        s = {"folder_url": str(url).strip()[:500], "folder_id": folder_id(url)}
        typed = body.get("service_account_json")
        s["robot_email"] = (json.loads(GoogleDrive.secret_from(typed))["client_email"] if typed
                            else old.get("robot_email", ""))
        return s

    @staticmethod
    def secret_from(typed: str) -> str:
        """The parts of the key file that are needed. The addresses in it are ignored: LinkGuard only ever signs in at
        Google itself, whatever a pasted file says."""
        try:
            key = json.loads(typed)
            from cryptography.hazmat.primitives import serialization
            serialization.load_pem_private_key(key["private_key"].encode(), password=None)
            return json.dumps({"client_email": str(key["client_email"]), "private_key": key["private_key"],
                               "private_key_id": str(key.get("private_key_id") or "")})
        except (ValueError, TypeError, KeyError, AttributeError):
            raise Problem("That is not a service account key. In Google Cloud open the service account, then Keys, Add "
                          "key, JSON, and paste the whole file.", field="service_account_json")

    @staticmethod
    def same_account(new: dict, old: dict) -> bool:
        return True                      # the account is in the key itself

    def find(self) -> dict:
        g, fid = self.google, self.s["folder_id"]
        r = g.call("GET", f"{DRIVE}/files/{fid}", params={"fields": FIELDS, "supportsAllDrives": "true"})
        if r.status_code == 404:
            raise Problem(f"LinkGuard can't see this folder. Share it with {self.s['robot_email']} and try again.",
                          status=502, field="folder_url")
        if r.status_code != 200:
            raise g.refusal(r)
        f = json_of(r)
        if f.get("mimeType") != APPS + "folder":
            raise Problem("That is a document, not a folder.", status=502, field="folder_url")
        if self.allow_write and not (f.get("capabilities") or {}).get("canEdit"):
            raise Problem(f"To put fixes back, share the folder with {self.s['robot_email']} as Editor, not as Viewer.",
                          status=502, field="allow_write")
        name = f["name"]
        if f.get("driveId") == fid:      # the top of a shared drive is just called "Drive"
            name = g.get(f"{DRIVE}/drives/{fid}", fields="name")["name"]
        # Google Docs need a second API; asking for a document that does not exist shows whether it is switched on
        r = g.call("GET", f"{DOCS}/documents/linkguard-check")
        if r.status_code == 403:
            raise g.refusal(r)
        return {"message": f"Found the folder {name}", "libraries": [],
                "settings": {**self.s, "folder_name": name, "drive_id": f.get("driveId", "")}}

    def place(self) -> str:
        return self.s.get("folder_name", "")

    # ------------------------------------------------------------ reading
    def _list(self, q: str) -> Iterator[dict]:
        where = {"corpora": "drive", "driveId": self.s["drive_id"]} if self.s.get("drive_id") else {}
        params = {"q": q, "pageSize": 1000, "fields": f"nextPageToken,files({FIELDS})", "supportsAllDrives": "true",
                  "includeItemsFromAllDrives": "true", **where}
        while True:
            page = self.google.get(f"{DRIVE}/files", **params)
            yield from page.get("files", [])
            if not page.get("nextPageToken"):
                return
            params["pageToken"] = page["nextPageToken"]

    def files(self) -> Iterator[RemoteFile]:
        if self.get(self.s["folder_id"]) is None:          # asking for its files would only give an empty list
            raise Unreachable(f"LinkGuard can't see the folder {self.s['folder_name']} any more. Is it deleted, or no "
                              f"longer shared with {self.s['robot_email']}?", status=502)
        folders: dict[str, tuple[str, ...]] = {self.s["folder_id"]: ()}
        todo = list(folders)
        while todo:
            some, todo = todo[:20], todo[20:]              # 20 folders in one question
            q = "(" + " or ".join(f"'{i}' in parents" for i in some) + ") and trashed = false"
            for f in self._list(q):
                parts = folders[next(p for p in f["parents"] if p in folders)]
                if f["mimeType"] == APPS + "folder":
                    if f["id"] not in folders:
                        folders[f["id"]] = parts + (f["name"],)
                        todo.append(f["id"])
                elif f["mimeType"] in NATIVE or not f["mimeType"].startswith(APPS):
                    yield self._file(f, parts)             # the rest (forms, maps, shortcuts) has no text of its own

    @staticmethod
    def _file(f: dict, folders: tuple[str, ...] = ()) -> RemoteFile:
        native = NATIVE.get(f["mimeType"], "")
        may = (f.get("capabilities") or {}).get("canDownload", True)
        return RemoteFile(id=f["id"], parts=folders + (f["name"],), size=int(f.get("size") or 0), native=native,
                          version=f["modifiedTime"] if native else f.get("headRevisionId") or f["modifiedTime"],
                          modified=seconds(f["modifiedTime"]), web_url=f.get("webViewLink", ""),
                          refused="" if may else "its owner does not allow downloads",
                          extra={"mime": f["mimeType"]})

    def get(self, item_id: str) -> RemoteFile | None:
        r = self.google.call("GET", f"{DRIVE}/files/{quote(item_id)}",
                             params={"fields": FIELDS, "supportsAllDrives": "true"})
        if r.status_code == 404 or (r.status_code == 200 and json_of(r).get("trashed")):
            return None
        if r.status_code != 200:
            raise self.google.refusal(r)
        return self._file(json_of(r))

    def download(self, f: RemoteFile, to: Path, limit: int = 0) -> int:
        if f.native == "document":
            return to.write_text(as_html(self._document(f.id)), encoding="utf-8")
        if f.native:
            url = f"{DRIVE}/files/{quote(f.id)}/export?mimeType={quote(EXPORT[f.native], safe='')}"
        else:
            url = f"{DRIVE}/files/{quote(f.id)}?alt=media&supportsAllDrives=true"
        return self.google.save(url, to, signed_in=True, limit=limit)

    # ------------------------------------------------------------ writing files
    def upload(self, f: RemoteFile, content: Path) -> RemoteFile:
        """Save new content as a new revision of the same file (Drive keeps the old one for 30 days). Google has no
        "only if nobody changed it" for this, so the version is compared right before: a gap of about a second."""
        now = self.get(f.id)
        if now is None or now.version != f.version:
            raise Changed()
        r = self.google.call("PATCH", f"{UPLOAD}/files/{quote(f.id)}",
                             params={"uploadType": "resumable", "supportsAllDrives": "true", "fields": FIELDS},
                             headers={"X-Upload-Content-Type": f.extra.get("mime") or "application/octet-stream",
                                      "X-Upload-Content-Length": str(content.stat().st_size)}, json={})
        if r.status_code != 200:
            raise self._not_saved(r)
        # this address already holds the permission, so the token stays out of it
        r = self.google.http.put(r.headers["location"], content=content.read_bytes(), timeout=300)
        if r.status_code not in (200, 201):
            raise self._not_saved(r)
        return self._file(json_of(r))

    def _not_saved(self, r) -> Exception:
        code, message = error_of(r)
        if r.status_code == 403 and code in ("insufficientFilePermissions", "forbidden", "insufficientPermissions",
                                             "cannotModifyContent", "fileWriterTeamDriveMoveInDisabled"):
            return Problem(f"the file is read-only for LinkGuard. Share the folder with {self.s['robot_email']} as Editor",
                           status=403)
        if code == "storageQuotaExceeded":
            return Problem("Google does not let a service account save into this Drive. Keep the folder in a shared drive "
                           "instead", status=403)
        return self.google.refusal(r)

    # ------------------------------------------------------------ writing Google Docs
    def _document(self, item_id: str) -> dict:
        return self.google.get(f"{DOCS}/documents/{quote(item_id)}", includeTabsContent="true")

    def change_links(self, f: RemoteFile, choose) -> list[list[str]]:
        """Point links of a Google Doc somewhere else, in place. choose(links), with links = [(address, text)] in the
        order of the document, returns the new address of each, or None to leave it. Only the links are touched, so this
        never overwrites what somebody else is writing. Returns [old address, new address, text] of every change."""
        done = []
        for _ in range(5):
            doc = self._document(f.id)
            links = [x for x in links_of(doc) if x[4]]
            new = choose([(url, text) for _, _, text, url, _ in links])
            changes = [(link, to) for link, to in zip(links, new) if to and to != link[3]]
            if not changes:
                return done
            try:
                r = self.google.call("POST", f"{DOCS}/documents/{quote(f.id)}:batchUpdate", json={
                    "requests": [x for link, to in changes for x in _point_to(link, to)],
                    "writeControl": {"requiredRevisionId": doc["revisionId"]}})
            except Unreachable:          # the answer got lost: look at the document again to see whether it was done
                done = [[url, to, text] for (_, _, text, url, _), to in changes]
                continue
            if r.status_code == 200:
                return [[url, to, text] for (_, _, text, url, _), to in changes]
            if r.status_code != 400 or "revision" not in error_of(r)[1].lower():
                raise self._not_saved(r)
            done = []
            time.sleep(1)                # somebody typed something in this very moment, and nothing was changed: again
        raise Problem("somebody is typing in this document right now; try again in a minute", status=409)

    # ------------------------------------------------------------ links in documents
    def owns(self, url: str) -> bool:
        u = urlsplit(url)
        # /d/e/... is a page published for everybody: that one can be checked like any other page
        return (u.hostname or "").lower() in ("docs.google.com", "drive.google.com") and "/d/e/" not in u.path

    @staticmethod
    def path_in_library(url: str) -> None:
        return None                      # Drive addresses hold an ID, not a path: a moved file keeps its address

    def look(self, url: str) -> tuple[str, str] | None:
        item = file_id(url)
        if not item:
            return None
        r = self.google.call("GET", f"{DRIVE}/files/{item}", params={"fields": "id,trashed", "supportsAllDrives": "true"})
        if r.status_code != 200:
            return None                  # "not found" also means "not shared with LinkGuard"
        if json_of(r).get("trashed"):
            return "LOCAL_MISSING", "it is in the Google Drive bin"
        return "OK", "it is in Google Drive"


def file_id(url: str) -> str:
    u = urlsplit(url)
    m = re.search(r"/(?:d|folders)/" + ID, u.path)
    return m[1] if m else next(iter(re.findall("^" + ID + "$", (parse_qs(u.query).get("id") or [""])[0])), "")


def folder_id(value) -> str:
    v = str(value or "").strip()
    found = re.fullmatch(ID, v)
    if found:
        return v
    u = urlsplit(v)
    if (u.hostname or "").lower() == "drive.google.com" and file_id(v):
        return file_id(v)
    raise Problem("Paste the address of the folder, such as https://drive.google.com/drive/folders/1AbC...",
                  field="folder_url")


# ---------------------------------------------------------------- Google Docs as text

def paragraphs(doc: dict) -> Iterator[tuple[str, str, dict]]:
    """(tab, segment, paragraph) for everything in a document: every tab, tables, headers, footers and footnotes."""
    def inside(content, tab, segment):
        for block in content or []:
            if "paragraph" in block:
                yield tab, segment, block["paragraph"]
            for row in (block.get("table") or {}).get("tableRows", []):
                for cell in row.get("tableCells", []):
                    yield from inside(cell.get("content"), tab, segment)

    def tabs(some):
        for t in some or []:
            yield (t.get("tabProperties") or {}).get("tabId", ""), t.get("documentTab") or {}
            yield from tabs(t.get("childTabs"))

    for tab, part in tabs(doc.get("tabs")):
        yield from inside((part.get("body") or {}).get("content"), tab, "")
        for kind in ("headers", "footers", "footnotes"):
            for segment, x in (part.get(kind) or {}).items():
                yield from inside(x.get("content"), tab, segment)


def spans(paragraph: dict) -> Iterator[tuple[str, str, list[dict]]]:
    """(text, address or "", pieces) of a paragraph. A link whose text is partly bold comes in several pieces: together
    they are one link. A smart chip has an address but no pieces, because it can only be changed by hand."""
    text, url, pieces = "", "", []
    for e in paragraph.get("elements", []):
        if "richLink" in e:
            chip = e["richLink"].get("richLinkProperties") or {}
            if text:
                yield text, url, pieces
            text, url, pieces = "", "", []
            yield chip.get("title") or chip.get("uri", ""), chip.get("uri", "").strip(), []
        elif "textRun" in e:
            run = e["textRun"]
            to = ((run.get("textStyle") or {}).get("link") or {}).get("url", "").strip()
            if to != url and text:
                yield text, url, pieces
                text, pieces = "", []
            url = to
            text += run.get("content", "")
            pieces = pieces + [e]
    if text:
        yield text, url, pieces


def links_of(doc: dict) -> Iterator[tuple[str, str, str, str, list[dict]]]:
    for tab, segment, p in paragraphs(doc):
        for text, url, pieces in spans(p):
            if url:
                yield tab, segment, text, url, pieces


def _point_to(link: tuple, address: str) -> list[dict]:
    """The requests that give a link (from links_of) a new address, one for each of its pieces."""
    tab, segment, _, _, pieces = link
    out = []
    for piece in pieces:
        style = piece["textRun"].get("textStyle") or {}
        where = {"startIndex": piece.get("startIndex", 0), "endIndex": piece["endIndex"], "segmentId": segment, "tabId": tab}
        # a new link also makes the text blue and underlined, unless the request says how it looks: exactly as before,
        # and a field that is named without a value stays unset
        look = {k: style[k] for k in ("foregroundColor", "underline") if k in style}
        out.append({"updateTextStyle": {"range": {k: v for k, v in where.items() if v != ""},
                                        "textStyle": {"link": {"url": address}, **look},
                                        "fields": "link,foregroundColor,underline"}})
    return out


def as_html(doc: dict) -> str:
    out = []
    for _, _, p in paragraphs(doc):
        style = (p.get("paragraphStyle") or {}).get("namedStyleType", "")
        tag = "h" + style[-1] if re.fullmatch(r"HEADING_[1-6]", style) else "p"
        inner = "".join(f'<a href="{escape(url)}">{escape(text)}</a>' if url else escape(text) for text, url, _ in spans(p))
        if inner.strip():
            out.append(f"<{tag}>{inner.strip()}</{tag}>")
    return (f'<!doctype html>\n<html><head><meta charset="utf-8"><title>{escape(doc.get("title", ""))}</title></head>\n'
            "<body>\n" + "\n".join(out) + "\n</body></html>\n")
