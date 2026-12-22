"""Sending email: through a company mail server (SMTP) or from a Microsoft 365 mailbox, and what the messages say."""
from __future__ import annotations

import base64
import datetime as dt
import re
import smtplib
import socket
import ssl
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import format_datetime, make_msgid, parseaddr
from html import escape
from pathlib import Path
from urllib.parse import quote, urlsplit

from .common import Problem, clean_email, clean_text, plural
from .graph import Graph, error_of, refusal

KEY = "email"                       # in the settings table
TIMEOUT = 20                        # seconds for each step of talking to the mail server
SECURITY = ("starttls", "ssl", "none")
SECRET = {"smtp": "password", "microsoft365": "client_secret"}
SHOWN = 25                          # links listed in one email; the report has them all


# ---------------------------------------------------------------- settings

class Mail:
    """The saved settings, and sending with them."""

    def __init__(self, team):
        self.team = team

    @property
    def saved(self) -> dict:
        return self.team.db.get_setting(KEY) or {}

    def ready(self) -> bool:
        return bool(self.saved)

    def can_link(self) -> bool:
        """Ready, and we know the address of LinkGuard, so an invite or a new-password link can be sent."""
        return self.ready() and bool(self.team.public_url())

    def public(self) -> dict:
        """The settings without the secrets."""
        s = self.saved
        out = {k: v for k, v in s.items() if k != "sealed"}
        if s:
            out["has_password" if s["method"] == "smtp" else "has_secret"] = bool(s.get("sealed"))
        return {"configured": bool(s), **out, "public_url": self.team.public_url()}

    def save(self, body: dict) -> dict:
        old = self.saved
        method = str(body.get("method") or old.get("method") or "smtp")
        if method not in SECRET:
            raise Problem("Choose how to send email", field="method")
        if method != old.get("method"):
            old = {}
        get = lambda k, default="": body[k] if body.get(k) is not None else old.get(k, default)
        s = {"method": method}
        if method == "smtp":
            s["host"] = clean_host(get("host"))
            s["security"] = str(get("security", "starttls"))
            if s["security"] not in SECURITY:
                raise Problem("Choose the kind of encryption", field="security")
            try:
                s["port"] = int(get("port", {"starttls": 587, "ssl": 465, "none": 25}[s["security"]]))
            except (TypeError, ValueError):
                s["port"] = 0
            if not 0 < s["port"] < 65536:
                raise Problem("The port is a number such as 587", field="port")
            s["username"] = clean_text(get("username"), "username", "a user name", max_len=254, required=False)
            same = all(s[k] == old.get(k) for k in ("host", "port", "security", "username"))
            sender = get("from") or s["username"]
        else:
            s["tenant_id"] = clean_id(get("tenant_id"), "tenant_id", "the tenant ID")
            s["client_id"] = clean_id(get("client_id"), "client_id", "the client ID")
            s["mailbox"] = clean_email(get("mailbox"), "mailbox")
            same = all(s[k] == old.get(k) for k in ("tenant_id", "client_id"))
            sender = s["mailbox"]           # Graph sends as that mailbox
        s["from"] = clean_sender(sender)

        field = SECRET[method]
        typed = body.get(field)
        if typed is None and old.get("sealed"):
            if not same:                    # never send a saved password to a server it was not typed for
                raise Problem("Enter the password again, because the server or the account has changed" if method == "smtp"
                              else "Enter the client secret again, because the app has changed", field=field)
            s["sealed"] = old["sealed"]
        elif typed:
            # Google shows an app password in four groups; the spaces are not part of it
            secret = re.sub(r"\s", "", str(typed)) if s.get("host") == "smtp.gmail.com" else str(typed).strip()
            s["sealed"] = self.team.vault.seal({field: secret})
        if method == "microsoft365" and not s.get("sealed"):
            raise Problem("Enter the client secret", field=field)
        if method == "smtp":
            if s["username"] and not s.get("sealed"):
                raise Problem("Enter the password for this user name", field=field)
            if s.get("sealed") and s["security"] == "none" and not is_this_computer(s["host"]):
                raise Problem("Without encryption the password would travel in the open. Choose STARTTLS or SSL.",
                              field="security")
        if body.get("public_url") is not None:
            self.team.set_public_url(body["public_url"])
        self.team.db.set_setting(KEY, s)
        self.team.db.run("UPDATE outbox SET next_try_at=0")      # waiting emails may go through now
        return self.public()

    def clear(self):
        self.team.db.drop_setting(KEY)

    # ------------------------------------------------------------ sending
    def send(self, to: list[str], subject: str, text: str, html: str) -> str:
        """Send one message. "" when everybody was accepted, else a sentence about those who were not.
        Raises Problem when nothing was sent."""
        s = self.saved
        if not s:
            raise Problem("Email is not set up yet. An admin can do that under Settings.", status=409)
        m = compose(s["from"], to, subject, text, html)
        secret = self.team.vault.open(s.get("sealed", "")).get(SECRET[s["method"]], "")
        return _by_graph(s, secret, m) if s["method"] == "microsoft365" else _by_smtp(s, secret, m)


def clean_host(value) -> str:
    v = str(value or "").strip().lower()
    if not re.fullmatch(r"[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?|\[?[0-9a-f:]+\]?", v):
        raise Problem("Enter the mail server's name, such as smtp.gmail.com", field="host")
    return v.strip("[]")


def clean_id(value, field: str, what: str) -> str:
    """A tenant or client ID: a GUID, or a domain name for the tenant. It becomes part of an address, so nothing else."""
    v = str(value or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]{2,100}", v):
        raise Problem(f"Enter {what} from Entra", field=field)
    return v


def clean_sender(value) -> str:
    """"LinkGuard <alerts@acme.com>" from that, or from a bare address."""
    name, address = parseaddr(str(value or ""))
    address = clean_email(address, "from")
    name = clean_text(name, "from", "a name", max_len=60, required=False) or "LinkGuard"
    return f"{name} <{address}>"


def clean_public_url(value) -> str:
    v = str(value or "").strip().rstrip("/")
    if not v:
        return ""
    try:
        u = urlsplit(v)
        ok = u.scheme in ("http", "https") and u.hostname and not (u.path or u.query or u.fragment or u.username)
        u.port                               # raises when it is not a number
    except ValueError:
        ok = False
    if not ok or re.search(r"[\s<>\"']", v):
        raise Problem("Enter the address people open, such as https://linkguard.acme.com", field="public_url")
    return v


def is_this_computer(host: str) -> bool:
    return host in ("localhost", "::1") or host.startswith("127.")


def compose(sender: str, to: list[str], subject: str, text: str, html: str) -> EmailMessage:
    name, address = parseaddr(sender)
    m = EmailMessage()
    m["From"] = Address(display_name=name, addr_spec=address)
    m["To"] = [Address(addr_spec=a) for a in to]
    m["Subject"] = re.sub(r"[\r\n]+", " ", subject)
    m["Date"] = format_datetime(dt.datetime.now(dt.timezone.utc))
    m["Message-ID"] = make_msgid(domain=address.split("@")[1])     # not this computer's own name
    m["Auto-Submitted"] = "auto-generated"                         # no "out of office" answers, please
    m["X-Auto-Response-Suppress"] = "All"
    m.set_content(text)
    m.add_alternative(html, subtype="html")
    return m


def _by_smtp(s: dict, password: str, m: EmailMessage) -> str:
    where = f"{s['host']}, port {s['port']}"
    try:
        context = ssl.create_default_context()
        if s["security"] == "ssl":
            server = smtplib.SMTP_SSL(s["host"], s["port"], timeout=TIMEOUT, context=context)
        else:
            server = smtplib.SMTP(s["host"], s["port"], timeout=TIMEOUT)
        with server:
            if s["security"] == "starttls":
                server.starttls(context=context)
            if s["username"]:
                server.login(s["username"], password)
            refused = server.send_message(m)
    except smtplib.SMTPNotSupportedError as e:
        if "STARTTLS" in str(e):
            raise Problem(f"{where} does not offer STARTTLS. Try SSL, usually on port 465.", status=502, field="security")
        raise Problem(f"{s['host']} does not take a user name and password this way. Leave them empty, or try another "
                      "kind of encryption.", status=502, field="username")
    except smtplib.SMTPAuthenticationError as e:
        raise Problem(_why_no_login(s["host"], e), status=502, field="password")
    except smtplib.SMTPSenderRefused as e:
        raise Problem(f"The mail server does not let this account send as {parseaddr(s['from'])[1]}: {_said(e.smtp_error)}",
                      status=502, field="from")
    except smtplib.SMTPRecipientsRefused as e:
        who, (_, said) = next(iter(e.recipients.items()))
        raise Problem(f"The mail server refused {who}: {_said(said)}", status=502, field="to")
    except smtplib.SMTPResponseException as e:
        raise Problem(f"The mail server refused the message: {_said(e.smtp_error)}", status=502)
    except smtplib.SMTPServerDisconnected:
        raise Problem(f"{where} closed the connection. Check the port and the kind of encryption.", status=502, field="port")
    except ssl.SSLCertVerificationError as e:
        raise Problem(f"The certificate of {s['host']} is not trusted ({e.verify_message}), so nothing was sent.",
                      status=502, field="host")
    except ssl.SSLError:
        raise Problem(f"{where} does not speak SSL. Try STARTTLS, usually on port 587.", status=502, field="security")
    except socket.gaierror:
        raise Problem(f"There is no mail server called {s['host']}. Check the name.", status=502, field="host")
    except TimeoutError:
        raise Problem(f"{where} did not answer within {TIMEOUT} seconds. A firewall may be blocking outgoing mail.",
                      status=502, field="port")
    except OSError as e:
        raise Problem(f"Could not connect to {where}: {e.strerror or e}", status=502, field="host")
    if refused:
        return "Sent, but the mail server refused " + ", ".join(refused)
    return ""


def _said(raw) -> str:
    text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
    return re.sub(r"\s+", " ", text).strip()[:200]


def _why_no_login(host: str, e: smtplib.SMTPAuthenticationError) -> str:
    said = _said(e.smtp_error)
    if "5.7.139" in said:
        return ("Microsoft 365 does not accept passwords for sending mail in this organisation any more. "
                "Choose Microsoft 365 as the method instead.")
    if "gmail" in host or "google" in host:
        return ("Gmail did not accept this user name and password. It needs an app password: Google Account, Security, "
                "2-Step Verification, App passwords. The normal password does not work here.")
    return f"The mail server did not accept the user name and password: {said}"


def _by_graph(s: dict, secret: str, m: EmailMessage) -> str:
    g = Graph(s["tenant_id"], s["client_id"], secret)
    try:
        r = g.call("POST", f"/users/{quote(s['mailbox'])}/sendMail", headers={"Content-Type": "text/plain"},
                   content=base64.b64encode(m.as_bytes()))
    finally:
        g.close()
    if r.status_code == 202:
        return ""
    code, _ = error_of(r)
    if r.status_code == 403:
        raise Problem(f"The app may not send mail as {s['mailbox']}. In Entra it needs the application permission "
                      "Mail.Send, with admin consent.", status=502, field="mailbox")
    if r.status_code == 404 or code in ("ErrorInvalidUser", "MailboxNotEnabledForRESTAPI"):
        raise Problem(f"There is no mailbox {s['mailbox']} in this organisation.", status=502, field="mailbox")
    raise refusal(r)


# ---------------------------------------------------------------- the messages
# Every message has a plain text and an HTML version. Addresses of broken links are shown but never made clickable:
# a dead site may belong to somebody else by now.

FONT = "font-family:-apple-system,'Segoe UI',Roboto,'Helvetica Neue',Arial,sans-serif"


def page(heading: str, body: str, footer: str) -> str:
    return (f'<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
            f'</head><body style="margin:0;padding:0;background:#ffffff">'
            f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr><td style="padding:28px 20px">'
            f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="max-width:600px;{FONT};'
            f'color:#1d1d1b;font-size:15px;line-height:1.5"><tr><td>'
            f'<h1 style="margin:0 0 14px;font-size:21px;line-height:1.3;font-weight:600">{escape(heading)}</h1>'
            f'{body}'
            f'<p style="margin:30px 0 0;padding-top:14px;border-top:1px solid #dddcd8;color:#6b6a66;font-size:13px">'
            f'{footer}</p></td></tr></table></td></tr></table></body></html>')


def para(text: str) -> str:
    return '<p style="margin:0 0 14px">' + escape(text).replace("\n", "<br>") + "</p>"


def button(url: str, label: str) -> str:
    return (f'<p style="margin:22px 0"><a href="{escape(url, quote=True)}" style="display:inline-block;padding:10px 18px;'
            f'background:#1d1d1b;color:#ffffff;text-decoration:none;border-radius:4px;font-weight:600">{escape(label)}</a></p>')


def test_message(public_url: str) -> tuple[str, str, str]:
    text = "Email from LinkGuard works. This is only a test."
    html = para(text)
    if public_url:
        text += f"\n\n{public_url}"
        html += button(public_url, "Open LinkGuard")
    return "LinkGuard: test message", text + "\n", page("It works", html, "Sent because an admin pressed Send test.")


def link_message(purpose: str, name: str, url: str, valid: str, invited_by: str = "") -> tuple[str, str, str]:
    """An invite, or a link for choosing a new password. valid: "7 days"."""
    if purpose == "invite":
        subject, heading = "Your LinkGuard account", f"Welcome to LinkGuard, {name}"
        what = (f"{invited_by} has invited you to LinkGuard, " if invited_by else "You have been invited to LinkGuard, ") + \
            "which finds broken links in your team's documents and helps repair them. Choose a password to get started."
        label, footer = "Choose a password", "If you did not expect this, you can ignore it."
    else:
        subject, heading = "Choose a new LinkGuard password", "Choose a new password"
        what = f"Hello {name}. Somebody asked for a new password for your LinkGuard account."
        label, footer = "Choose a new password", "If that was not you, ignore this message: your password stays as it is."
    once = f"The link works once and for {valid}."
    return (subject, f"{heading}\n\n{what}\n\n{url}\n\n{once}\n{footer}\n",
            page(heading, para(what) + button(url, label) + para(once), escape(footer)))


def spell_time(t: float, tz) -> str:
    d = dt.datetime.fromtimestamp(t, tz)
    return f"{d:%A} {d.day} {d:%B %Y} at {d:%H:%M}"


def _footer(s: dict, when: str) -> str:
    return (f"You get this because your address is on the LinkGuard schedule \"{s['name']}\" ({when[0].lower()}{when[1:]}), "
            f"set up by {s['created_by']}.")


def alert_message(s: dict, when: str, state: dict, diff: dict, started: str, link: str) -> tuple[str, str, str]:
    """After a scheduled scan. s: the schedule, diff: from Schedules.compare, link: address of the report or ""."""
    new, still, fixed, name = diff["new"], diff["still"], diff["fixed"], s["name"]
    broken = plural(len(new), "broken link")
    if diff["first"]:
        subject = f"First scan of {name}: {broken}" if new else f"First scan of {name}: no broken links"
        heading = f"{name}: {broken} in the first scan" if new else f"{name}: no broken links"
    elif new:
        subject = heading = f"{name}: {plural(len(new), 'link')} newly broken"
    elif still:
        subject = heading = f"{name}: nothing new, {plural(len(still), 'link')} still broken"
    else:
        subject = heading = f"{name}: no broken links"

    ready = sum(1 for k in new if any(c.get("bucket") in ("AUTO", "SUGGEST") and not c.get("unverified")
                                      for c in (state["remedies"].get(k) or {}).get("candidates", [])))
    offline = state["summary"].get("offline", 0)
    facts = [f"Scanned {plural(len(state['documents']), 'document')} on {started}."]
    if ready:
        facts.append(f"Replacements found, waiting for approval: {ready:,}")
    if new and still:
        facts.append(f"Still broken from before: {len(still):,}")
    if fixed:
        facts.append(f"Repaired or removed since last time: {len(fixed):,}")
    if offline:
        facts.append(f"Not checked, because the internet connection was down: {offline:,}")

    items = new or (still if s["alert"] in ("problems", "always") else [])
    text, html = [heading, "", *facts, ""], para("\n".join(facts))
    if items:
        text += ["Newly broken:" if new and not diff["first"] else "Broken:", ""]
        rows, names, used_in = [], doc_names(state), {k: {} for k in items[:SHOWN]}
        for o in state["occurrences"]:
            if o["key"] in used_in:
                used_in[o["key"]][names.get(o["doc_path"], o["doc_name"])] = True      # a dict keeps the order
        for k, docs in used_in.items():
            r, docs = state["results"][k], list(docs)
            where = ", ".join(docs[:3]) + (f" and {plural(len(docs) - 3, 'more document')}" if len(docs) > 3 else "")
            text += [f"- {r['url']}", f"  {r['name']}. In {where}"]
            rows.append(f'<tr><td style="padding:11px 0;border-top:1px solid #e8e7e3">'
                        f'<div style="font-weight:600;word-break:break-all">{escape(r["url"])}</div>'
                        f'<div style="color:#b3261e">{escape(r["name"])}</div>'
                        f'<div style="color:#6b6a66;font-size:14px">In {escape(where)}</div></td></tr>')
        if len(items) > SHOWN:
            rest = f"and {len(items) - SHOWN:,} more in the report"
            text.append(rest)
            rows.append(f'<tr><td style="padding:11px 0;border-top:1px solid #e8e7e3">{rest}</td></tr>')
        html += f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="{FONT};font-size:15px;' \
                f'line-height:1.45">{"".join(rows)}</table>'
        text.append("")
    if link:
        text += [f"Open the report: {link}", ""]
        html += button(link, "Open the report")
    foot = _footer(s, when)
    return subject, "\n".join(text + [foot]) + "\n", page(heading, html, escape(foot))


def doc_names(state: dict) -> dict[str, str]:
    """Document path -> how people know it: its path in the connected library, or below the scanned folder."""
    root, out = Path(state["folder"]), {}
    for d in state["documents"]:
        p = Path(d["path"])
        out[d["path"]] = d.get("remote_path") or (p.relative_to(root).as_posix() if p.is_relative_to(root) else p.name)
    return out


def failure_message(s: dict, when: str, error: str, started: str, link: str) -> tuple[str, str, str]:
    heading = f"{s['name']}: the scan could not run"
    facts = f"The scheduled scan on {started} failed. {error}"
    more = "LinkGuard keeps trying on schedule. You will not get this message again until a scan has worked in between."
    foot = _footer(s, when)
    text = [heading, "", facts, "", more, ""] + ([f"Open LinkGuard: {link}", ""] if link else []) + [foot]
    return heading, "\n".join(text) + "\n", page(heading, para(facts) + para(more) + (
        button(link, "Open LinkGuard") if link else ""), escape(foot))
