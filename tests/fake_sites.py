"""Synthetic 'organisation' websites for testing the data pipeline offline.

Each site is served on its own port: topic pages that cite each other inside
sentences, a menu on every page, a soft-404 folder, a parked page and a login page.
Text is generated from small word lists, so it is only for testing the plumbing,
never for reporting results.
"""
from __future__ import annotations

import random
import threading

from fastapi import FastAPI
from fastapi.responses import HTMLResponse

TOPICS = ["leave policy", "travel claims", "laptop security", "data retention", "onboarding checklist",
          "expense approval", "fire safety", "code review", "release process", "incident response",
          "password rules", "procurement", "vendor contracts", "training budget", "remote work",
          "performance review", "health insurance", "parking permits", "meeting rooms", "printing"]
WORDS = ("employees must submit form request manager approval within days policy applies all staff "
         "department records system access annual review guidance team process document template "
         "deadline exception finance office security update version owner contact steps").split()


def make_site(name: str, seed: int):
    rnd = random.Random(seed)
    topics = rnd.sample(TOPICS, 12)
    pages = {}
    for i, t in enumerate(topics):
        body = " ".join(rnd.choice(WORDS) for _ in range(120))
        slug = t.replace(" ", "-")
        pages[f"/docs/{slug}"] = (f"{t.title()} - {name}", f"This page explains the {t} at {name}. {body}")
    app = FastAPI()
    keys = list(pages)

    def menu():
        return "<nav>" + "".join(f"<a href='{k}'>{pages[k][0]}</a> " for k in keys[:4]) + "</nav>"

    def render(path):
        title, text = pages[path]
        r = random.Random(path)
        cites = r.sample([k for k in keys if k != path], 3)
        sents = "".join(f"<p>For details on {pages[c][0].split(' - ')[0].lower()}, staff should read "
                        f"<a href='{c}'>the {pages[c][0].split(' - ')[0].lower()} guide</a> before starting.</p>"
                        for c in cites)
        return HTMLResponse(f"<html><head><title>{title}</title></head><body>{menu()}<h1>{title}</h1>"
                            f"<p>{text}</p>{sents}<a href='http://parked-example.invalid/'>old partner</a></body></html>")

    @app.get("/")
    def home():
        return HTMLResponse(f"<html><head><title>{name} intranet</title></head><body>{menu()}"
                            + "".join(f"<p>See <a href='{k}'>{pages[k][0]}</a> for the {k} rules and owners "
                                      f"in the {name} handbook.</p>" for k in keys)
                            + "<p>Welcome to the home page of the staff handbook with news and updates for all employees "
                              "and departments across offices.</p></body></html>")

    @app.get("/docs/{slug}")
    def doc(slug: str):
        p = f"/docs/{slug}"
        if p in pages:
            return render(p)
        return HTMLResponse(f"<html><head><title>Page not found - {name}</title></head><body>Sorry, the page you "
                            f"are looking for could not be found.</body></html>", status_code=404)

    @app.get("/login")
    def login():
        return HTMLResponse("<html><head><title>Sign in</title></head><body><form><input type='password'></form>"
                            "Sign in to continue to the staff portal.</body></html>")
    return app


def serve(apps_ports):
    import uvicorn
    for app, port in apps_ports:
        threading.Thread(target=uvicorn.run, args=(app,), kwargs={"host": "127.0.0.1", "port": port,
                                                                 "log_level": "error"}, daemon=True).start()
