"""Places that keep documents online. Each one is a class with the same methods, so the rest of LinkGuard does not need to
know which service it is talking to:

    find()                 look up the place the settings describe; what to remember about it
    files()                every file in it
    get(item_id)           one file as it is now, or None
    download(file, to)     its content
    upload(file, content)  save new content, if it is still the version `file` describes; raises Changed otherwise
    owns(url)              is this an address of this service, which only opens for people who are signed in?
    look(url)              such an address, tried with LinkGuard's own access: (label, reason), or None if it can't tell
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field


@dataclass
class RemoteFile:
    id: str
    parts: tuple[str, ...]       # its folders and its name, as people see them
    version: str                 # changes whenever the file changes
    size: int = 0
    modified: float = 0.0
    web_url: str = ""            # opens it in the browser
    native: str = ""             # Google's own formats, which are not files: document / spreadsheet / presentation
    refused: str = ""            # why its content can't be had, when the listing already says so
    extra: dict = field(default_factory=dict)

    @property
    def name(self) -> str:
        return self.parts[-1] if self.parts else ""

    @property
    def path(self) -> str:
        return "/".join(self.parts)


class Changed(Exception):
    """Somebody saved a newer version in the meantime."""


def seconds(iso_time: str) -> float:
    """"2026-12-22T09:30:00Z" -> seconds since 1970 (0 when it cannot be read)."""
    try:
        return dt.datetime.fromisoformat(iso_time.replace("Z", "+00:00")).timestamp()
    except (ValueError, AttributeError):
        return 0.0


def open_source(kind: str, settings: dict, secret: str, allow_write: bool):
    from .gdrive import GoogleDrive
    from .sharepoint import SharePoint
    return {"sharepoint": SharePoint, "gdrive": GoogleDrive}[kind](settings, secret, allow_write)
