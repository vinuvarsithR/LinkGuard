"""A small stand-in for Microsoft's sign-in service and Graph, written from their documentation, for tests without the
internet. It proves that LinkGuard speaks the documented protocol; it does not prove that the real service agrees.
"""
from __future__ import annotations

import base64
import email
import email.policy
import threading
import time

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

TENANT, CLIENT, SECRET = "contoso.onmicrosoft.com", "11111111-2222-3333-4444-555555555555", "s3cret~Value"


def error(status: int, code: str, message: str = "", **headers) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message or code}}, status_code=status, headers=headers)


class FakeMicrosoft:
    def __init__(self):
        self.tokens: set[str] = set()
        self.mails: list = []                     # sent with sendMail
        self.mailboxes = {"alerts@contoso.com"}
        self.busy = 0                             # answer 429 this many times
        self.app = FastAPI()
        self.routes()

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


def serve(app) -> tuple[uvicorn.Server, str]:
    """Run an app on a free port in the background; the server object and its address."""
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="error"))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.01)
    return server, f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"
