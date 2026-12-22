"""Email: talking to a real (local) mail server, the Microsoft 365 way, and what must never end up in a message."""
import datetime as dt
import email
import email.policy
import ssl
import time

import pytest

from conftest import GOOD
from fake_microsoft import CLIENT, SECRET, TENANT, FakeMicrosoft, serve
from team import graph, mail
from team.common import Problem

aiosmtpd = pytest.importorskip("aiosmtpd", reason="pip install -r requirements-dev.txt")
from aiosmtpd.controller import Controller  # noqa: E402
from aiosmtpd.smtp import AuthResult  # noqa: E402

PASSWORD = "right horse battery"


class Inbox:
    def __init__(self):
        self.messages, self.recipients, self.logins, self.unknown = [], [], [], set()

    async def handle_RCPT(self, server, session, envelope, address, options):
        if address in self.unknown:
            return "550 5.1.1 No such user here"
        envelope.rcpt_tos.append(address)
        return "250 OK"

    async def handle_DATA(self, server, session, envelope):
        self.messages.append(email.message_from_bytes(envelope.content, policy=email.policy.default))
        self.recipients.append(envelope.rcpt_tos)
        return "250 OK"

    def login(self, server, session, envelope, mechanism, data):
        self.logins.append((data.login, data.password))
        ok = (data.login, data.password) == (b"alerts@acme.com", PASSWORD.encode())
        return AuthResult(success=ok, handled=ok)          # not handled: aiosmtpd sends the 535 itself


@pytest.fixture
def mail_server():
    """mail_server(tls=...) starts one; returns (inbox, port)."""
    running = []

    def start(tls=None, **options):
        inbox = Inbox()
        c = Controller(inbox, hostname="127.0.0.1", port=0, tls_context=tls, authenticator=inbox.login, **options)
        c.port = _free_port()
        c.start()
        running.append(c)
        return inbox, c.port
    yield start
    for c in running:
        c.stop()


def _free_port() -> int:
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def certificate(tmp_path_factory):
    """A certificate for localhost that nobody trusts yet."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "localhost")])
    now = dt.datetime.now(dt.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(1).not_valid_before(now - dt.timedelta(days=1)).not_valid_after(now + dt.timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False)
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .sign(key, hashes.SHA256()))
    d = tmp_path_factory.mktemp("tls")
    (d / "cert.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (d / "key.pem").write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                  serialization.NoEncryption()))
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.load_cert_chain(d / "cert.pem", d / "key.pem")
    return context, d / "cert.pem"


PLAIN = {"method": "smtp", "host": "localhost", "security": "none", "username": "", "from": "LinkGuard <alerts@acme.com>"}


def problem(call) -> dict:
    r = call
    assert r.status_code in (400, 409, 502), r.text
    return r.json()


# ---------------------------------------------------------------- sending through a mail server

def test_a_test_message_arrives(site, mail_server):
    inbox, port = mail_server()
    c = site()
    assert c.get("/api/email").json() == {"configured": False, "public_url": ""}
    saved = c.put("/api/email", json=PLAIN | {"port": port, "public_url": "https://linkguard.acme.com/"}).json()
    assert saved["configured"] and saved["public_url"] == "https://linkguard.acme.com" and saved["has_password"] is False
    assert c.post("/api/email/test", json={"to": "me@acme.com"}).json() == {"ok": True, "note": ""}
    m, = inbox.messages
    assert inbox.recipients == [["me@acme.com"]]
    assert str(m["from"]) == "LinkGuard <alerts@acme.com>" and m["to"] == "me@acme.com"
    assert m["message-id"].endswith("@acme.com>") and m["auto-submitted"] == "auto-generated" and m["date"]
    assert "This is only a test" in m.get_body(("plain",)).get_content()
    assert "https://linkguard.acme.com" in m.get_body(("html",)).get_content()
    assert c.delete("/api/email").json() == {"ok": True}
    assert "not set up" in problem(c.post("/api/email/test", json={"to": "me@acme.com"}))["detail"]


def test_password_only_goes_to_a_trusted_encrypted_server(site, mail_server, certificate, monkeypatch):
    tls, ca = certificate
    inbox, port = mail_server(tls=tls)
    c = site()
    body = PLAIN | {"port": port, "security": "starttls", "username": "alerts@acme.com", "password": PASSWORD}
    assert c.put("/api/email", json=body).status_code == 200
    e = problem(c.post("/api/email/test", json={"to": "me@acme.com"}))
    assert "certificate of localhost is not trusted" in e["detail"] and not inbox.logins and not inbox.messages
    monkeypatch.setenv("SSL_CERT_FILE", str(ca))
    assert c.post("/api/email/test", json={"to": "me@acme.com"}).json()["ok"]
    assert inbox.logins == [(b"alerts@acme.com", PASSWORD.encode())] and len(inbox.messages) == 1

    c.put("/api/email", json=body | {"password": "wrong"})
    e = problem(c.post("/api/email/test", json={"to": "me@acme.com"}))
    assert e["field"] == "password" and "did not accept the user name and password" in e["detail"]


def test_never_falls_back_to_an_open_connection(site, mail_server):
    """Somebody in the middle could hide the server's STARTTLS offer."""
    inbox, port = mail_server(auth_require_tls=False)
    c = site()
    body = PLAIN | {"port": port, "username": "alerts@acme.com", "password": PASSWORD}
    for security, says in (("starttls", "does not offer STARTTLS"), ("ssl", "does not speak SSL")):
        c.put("/api/email", json=body | {"security": security})
        e = problem(c.post("/api/email/test", json={"to": "me@acme.com"}))
        assert says in e["detail"] and e["field"] == "security"
    assert not inbox.logins and not inbox.messages


def test_mistakes_are_explained(site, mail_server, monkeypatch):
    c = site()
    inbox, port = mail_server()
    c.put("/api/email", json=PLAIN | {"port": port})
    inbox.unknown = {"gone@acme.com"}
    e = problem(c.post("/api/email/test", json={"to": "gone@acme.com"}))
    assert e == {"detail": "The mail server refused gone@acme.com: 5.1.1 No such user here", "field": "to"}
    note = site.team.mail.send(["me@acme.com", "gone@acme.com"], "s", "t", "h")
    assert note == "Sent, but the mail server refused gone@acme.com" and len(inbox.messages) == 1
    c.put("/api/email", json=PLAIN | {"port": _free_port()})
    assert "Could not connect to localhost" in problem(c.post("/api/email/test", json={"to": "me@acme.com"}))["detail"]
    c.put("/api/email", json=PLAIN | {"host": "no-such-host.invalid"})
    assert "no mail server called" in problem(c.post("/api/email/test", json={"to": "me@acme.com"}))["detail"]


def test_known_refusals_say_what_to_do():
    import smtplib
    gmail = mail._why_no_login("smtp.gmail.com", smtplib.SMTPAuthenticationError(535, b"5.7.8 Username and Password not accepted"))
    assert "app password" in gmail
    m365 = mail._why_no_login("smtp.office365.com", smtplib.SMTPAuthenticationError(
        535, b"5.7.139 Authentication unsuccessful, SmtpClientAuthentication is disabled for the Tenant"))
    assert "Choose Microsoft 365" in m365


# ---------------------------------------------------------------- the settings form

def test_saved_password_stays_secret(site):
    c = site()
    body = PLAIN | {"host": "smtp.gmail.com", "security": "starttls", "username": "alerts@acme.com",
                    "password": "abcd efgh ijkl mnop", "from": ""}
    r = c.put("/api/email", json=body)
    s = c.get("/api/email").json()
    assert s["has_password"] is True and s["port"] == 587 and s["from"] == "LinkGuard <alerts@acme.com>"
    assert "sealed" not in s and "abcd" not in r.text
    assert site.team.vault.open(site.team.mail.saved["sealed"]) == {"password": "abcdefghijklmnop"}   # Google's spaces
    assert "abcd" not in "\n".join(site.team.db._db.iterdump())
    # changing another field keeps it; sending it to another server needs it typed again
    assert c.put("/api/email", json={"from": "Links <alerts@acme.com>"}).json()["has_password"] is True
    for change in ({"host": "mail.evil.example"}, {"port": 2525}, {"security": "ssl"}, {"username": "x@acme.com"}):
        e = problem(c.put("/api/email", json=change))
        assert e["field"] == "password", change
    assert site.team.mail.saved["host"] == "smtp.gmail.com"


@pytest.mark.parametrize("change, field", [
    ({"host": ""}, "host"), ({"host": "http://mail"}, "host"), ({"port": "abc"}, "port"), ({"port": 70000}, "port"),
    ({"security": "maybe"}, "security"), ({"from": "nobody"}, "from"), ({"method": "pigeon"}, "method"),
    ({"username": "u"}, "password"), ({"host": "mail.acme.com", "username": "u", "password": "p"}, "security"),
    ({"from": "x\r\nBcc: all@acme.com <a@acme.com>"}, None), ({"public_url": "linkguard.acme.com"}, "public_url"),
    ({"public_url": "https://a.com/x?y"}, "public_url"), ({"public_url": "javascript:alert(1)"}, "public_url")])
def test_form_mistakes(site, change, field):
    r = site().put("/api/email", json=PLAIN | change)
    if field is None:
        assert r.status_code == 400 or "\n" not in r.json()["from"]
    else:
        assert r.status_code == 400 and r.json()["field"] == field, r.text


def test_only_admins_see_email_settings(site):
    admin = site.admin()
    ravi = site.person(admin, "reviewer")
    for call in (ravi.get("/api/email"), ravi.put("/api/email", json=PLAIN), ravi.post("/api/email/test", json={})):
        assert call.status_code == 403


# ---------------------------------------------------------------- Microsoft 365

@pytest.fixture
def microsoft(monkeypatch):
    fake = FakeMicrosoft()
    s, url = serve(fake.app)
    monkeypatch.setattr(graph, "LOGIN", url + "/login")
    monkeypatch.setattr(graph, "GRAPH", url + "/v1.0")
    yield fake
    s.should_exit = True


M365 = {"method": "microsoft365", "tenant_id": TENANT, "client_id": CLIENT, "client_secret": SECRET,
        "mailbox": "alerts@contoso.com"}


def test_microsoft_365(site, microsoft):
    c = site()
    s = c.put("/api/email", json=M365).json()
    assert s["has_secret"] is True and s["from"] == "LinkGuard <alerts@contoso.com>" and "client_secret" not in s
    microsoft.busy = 2                                                      # "wait and try again"
    assert c.post("/api/email/test", json={"to": "me@acme.com"}).json()["ok"]
    m, = microsoft.mails
    assert m["to"] == "me@acme.com" and "only a test" in m.get_body(("plain",)).get_content()


@pytest.mark.parametrize("change, says", [
    ({"client_secret": "wrong"}, "not its Secret ID"), ({"client_id": "99999999-2222"}, "no app with this client ID"),
    ({"tenant_id": "fabrikam.com"}, "no organisation with this tenant ID"), ({"mailbox": "x@contoso.com"}, "no mailbox x@")])
def test_microsoft_365_mistakes(site, microsoft, change, says):
    c = site()
    assert c.put("/api/email", json=M365 | change).status_code == 200
    r = c.post("/api/email/test", json={"to": "me@acme.com"})
    assert r.status_code == 502 and says in r.json()["detail"]


# ---------------------------------------------------------------- what the messages say

def a_schedule(**more) -> dict:
    return {"name": "HR policies", "alert": "new", "created_by": "Asha Rao", "recipients": ["it@acme.com"]} | more


def a_state(n=1, **more) -> dict:
    results = {f"https://a.example/{i}": {"url": f"https://a.example/{i}", "name": "Page gone (404/410)", "group": "broken"}
               for i in range(n)}
    return {"folder": "/srv/hr", "documents": [{"path": "/srv/hr/leave/policy.docx", "name": "policy.docx"}], "summary": {},
            "results": results, "remedies": {}, "counts": {},
            "occurrences": [{"key": k, "doc_path": "/srv/hr/leave/policy.docx", "doc_name": "policy.docx"} for k in results]} | more


def test_words_from_documents_cannot_become_markup_or_headers():
    evil = '<img src=x onerror=alert(1)>'
    state = a_state()
    k = "https://a.example/0"
    state["results"][k]["url"] = f"https://a.example/{evil}"
    state["documents"][0] |= {"remote_path": f"{evil}.docx"}
    s = a_schedule(name=f"HR {evil}\r\nBcc: all@acme.com", created_by=evil)
    diff = {"first": False, "new": [k], "still": [], "fixed": []}
    subject, text, html = mail.alert_message(s, "Every day at 08:00", state, diff, "Tuesday", 'https://x/"><b>')
    assert "<img" not in html and "<b>" not in html and "&lt;img" in html
    m = mail.compose("LinkGuard <a@acme.com>", ["it@acme.com"], subject, text, html)
    assert m["bcc"] is None and "\n" not in str(m["subject"])
    assert email.message_from_bytes(m.as_bytes())["bcc"] is None


def test_a_broken_address_is_not_a_link():
    _, _, html = mail.alert_message(a_schedule(), "Every day at 08:00", a_state(), {"first": False, "new": ["https://a.example/0"],
                                    "still": [], "fixed": []}, "Tuesday", "https://linkguard.acme.com/?run=1")
    assert 'href="https://a.example' not in html and 'href="https://linkguard.acme.com/?run=1"' in html


def test_a_long_list_is_cut():
    state = a_state(40)
    _, text, _ = mail.alert_message(a_schedule(), "Every day at 08:00", state, {"first": True, "new": list(state["results"]),
                                    "still": [], "fixed": []}, "Tuesday", "")
    assert text.count("Page gone") == mail.SHOWN and "and 15 more in the report" in text


# ---------------------------------------------------------------- invites and forgotten passwords by email

@pytest.fixture
def letters(site, monkeypatch):
    """Email that works, with the messages kept here."""
    sent = []
    site.team.db.set_setting("email", PLAIN | {"port": 25})
    site.team.set_public_url("https://linkguard.acme.com")
    monkeypatch.setattr(type(site.team.mail), "send", lambda self, to, subject, text, html: sent.append((to, subject, text)) or "")
    return sent


def test_invites_go_out_by_email(site, letters, monkeypatch):
    admin = site.admin()
    r = admin.post("/api/users", json={"name": "Ravi", "email": "ravi@acme.com", "role": "viewer"}).json()
    assert r["emailed"] is True and r["email_error"] == ""
    to, subject, text = letters.pop()
    assert to == ["ravi@acme.com"] and "https://linkguard.acme.com" + r["link"] in text
    assert "Asha Rao has invited you" in text and "once and for 7 days" in text

    def broken(self, *a):
        raise Problem("The mail server refused the message: no", status=502)
    monkeypatch.setattr(type(site.team.mail), "send", broken)
    r = admin.post("/api/users", json={"name": "Mei", "email": "mei@acme.com", "role": "viewer"}).json()
    assert r["emailed"] is False and "refused" in r["email_error"] and r["link"].startswith("/?invite=")


def wait_for(what, seconds=3.0):
    end = time.time() + seconds
    while not what() and time.time() < end:
        time.sleep(0.01)
    return what()


def test_forgotten_password(site, letters):
    site.admin()
    c = site()
    assert c.get("/api/session").json()["email_ready"] is True and c.get("/api/session").json()["can_email"] is True
    # a forged Host header must not get into the link, or the token would go to somebody else's server
    r = c.post("/api/forgot-password", json={"email": "asha@acme.com"}, headers={"host": "evil.example.com"})
    assert r.json() == {"ok": True} and wait_for(lambda: letters)
    to, _, text = letters.pop()
    assert to == ["asha@acme.com"] and "evil" not in text
    link = text.split("https://linkguard.acme.com/?invite=")[1].split()[0]
    assert c.post(f"/api/invite/{link}", json={"password": "seven green ladders"}).status_code == 200
    assert site().post("/api/login", json={"email": "asha@acme.com", "password": GOOD}).status_code == 401


def test_forgotten_password_tells_nothing_about_who_has_an_account(site, letters):
    site.admin()
    c = site()
    known = c.post("/api/forgot-password", json={"email": "asha@acme.com"})
    unknown = c.post("/api/forgot-password", json={"email": "nobody@acme.com"})
    assert (known.status_code, known.json()) == (unknown.status_code, unknown.json()) == (200, {"ok": True})
    assert wait_for(lambda: letters) and len(letters) == 1
    codes = [c.post("/api/forgot-password", json={"email": "asha@acme.com"}).status_code for _ in range(4)]
    assert codes[-1] == 429                                       # nobody's mailbox gets flooded


def test_forgotten_password_without_email_says_so(site):
    site.admin()
    c = site()
    assert c.get("/api/session").json()["email_ready"] is False and c.get("/api/session").json()["can_email"] is False
    r = c.post("/api/forgot-password", json={"email": "asha@acme.com"})
    assert r.status_code == 409 and "Ask an admin" in r.json()["detail"]
