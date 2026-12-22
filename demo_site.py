"""A small fake website + fake Wayback Machine for offline, repeatable demos.

Every kind of link problem the pipeline detects has one page here, so the demo
works even when the college network blocks real sites. It runs on port 8765.
Scanning a folder or chosen files ignores this and uses real sites + archive.org.
"""
from __future__ import annotations

import asyncio
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse

PORT = 8765
BASE = f"http://localhost:{PORT}"
ALT = f"http://127.0.0.1:{PORT}"   # a "different domain" for the off-topic case

app = FastAPI(docs_url=None, redoc_url=None, redirect_slashes=False)

TABLES = ("HTML Tables Tutorial",
          "An HTML table is defined with the table tag. Each table row is defined with the tr tag. "
          "A table header is defined with the th tag and table data cells with the td tag. "
          "Use colspan and rowspan to merge cells, and the caption element to give the table a title. "
          "Borders and spacing are controlled with CSS. Tables should hold tabular data, not page layout.")
GUIDE = ("Getting Started Guide - Programming Basics",
         "This guide introduces variables, data types, operators and control flow. You will write your first "
         "program, compile it, and run it. Later chapters cover functions, arrays, and debugging techniques "
         "used by beginner programmers in an introductory computing course.")
CS101 = ("CS101 Introduction to Computing - Course Page",
         "Course outline for CS101 Introduction to Computing. Lecture handouts, assignments, quizzes and the "
         "grading policy. Topics include number systems, computer hardware, operating systems, networks, "
         "the internet and web, HTML basics and an introduction to programming.")
NETSCAPE = ("Netscape HTML Table Sample",
            "Sample table markup from the Netscape HTML guide showing border, cellpadding, cellspacing and "
            "width attributes. The sample table has three rows and three columns with header cells.")
IEEE = ("Software Quality in Practice - IEEE Software Article",
        "This article reports how software teams measure quality in practice, comparing defect density, "
        "code review coverage and customer reported issues across twelve industrial projects.")
TEXTBOOK = ("Computer Science: An Overview - Textbook Companion Site",
            "Companion website for the textbook. Chapter summaries, review questions, slides and additional "
            "readings on algorithms, data storage, operating systems and networking for students.")
WHATIS = ("What is HTML? - Definition",
          "HTML (HyperText Markup Language) is the standard markup language used to create web pages. "
          "It describes the structure of a page using elements such as headings, paragraphs and links.")
KB = ("Knowledge Base Article 77: Configuring a Web Browser",
      "Step by step instructions to configure browser settings, clear the cache, and enable cookies "
      "for the student portal.")
CATALOG = ("Catalog.com Web Hosting", "Affordable web hosting and domain registration services since 1995.")
NCSA = ("NCSA Mosaic Home Page", "NCSA Mosaic was one of the first graphical web browsers, developed at the "
        "National Center for Supercomputing Applications.")
PORTAL = ("Example Learning Portal", "Welcome to the learning portal. Browse courses, news and events.")
SECTION = ("IEEE Software Magazine", "IEEE Software magazine home. Current issue, past issues, columns and "
           "calls for papers.")

# CS101 moved to a new address with no redirect: only a search of the site's own pages finds it
CS101_NEW = ("CS101 Introduction to Computing - Academics",
             "Course outline for CS101 Introduction to Computing. Lecture handouts, assignments, quizzes and the "
             "grading policy for this semester. Topics include number systems, computer hardware, operating "
             "systems, networks, the internet and the web, HTML basics and a first introduction to programming.")
CS102 = ("CS102 Programming Fundamentals - Academics",
         "Course outline for CS102 Programming Fundamentals. Variables, loops, functions, arrays and debugging, "
         "with weekly lab exercises and a final programming project.")

ARCHIVE = {   # original URL -> (timestamp, (title, text))
    f"{BASE}/old/html-tables.html": ("20090314101500", TABLES),
    f"{BASE}/guide/intro": ("20100602080000", GUIDE),
    f"{BASE}/courses/cs101": ("20091120120000", CS101),
    f"{BASE}/netscape/table_sample.html": ("20080110093000", NETSCAPE),
    f"{BASE}/ieee/software/2009/article-42": ("20091005140000", IEEE),
    f"{BASE}/textbook/compsci": ("20090801000000", TEXTBOOK),
    f"{BASE}/whatis/definition/html": ("20090412000000", WHATIS),
    f"{BASE}/kb/article-77": ("20100101000000", KB),
    f"{BASE}/catalog": ("20070101000000", CATALOG),
    "http://old-ncsa-server.invalid/mosaic/": ("19990101000000", NCSA),
}


def page(title, text, extra=""):
    return HTMLResponse(f"<!doctype html><html><head><title>{title}</title></head>"
                        f"<body style='font-family:sans-serif;max-width:720px;margin:40px auto'>"
                        f"{extra}<h1>{title}</h1><p>{text}</p></body></html>")


@app.get("/")
async def home():
    links = "".join(f"<li><a href='{u}'>{t}</a></li>" for u, t in [
        ("/academics/cs101-introduction-to-computing", "CS101 Introduction to Computing"),
        ("/academics/cs102-programming-fundamentals", "CS102 Programming Fundamentals"),
        ("/tutorials/html-tables", "HTML tables tutorial"), ("/guide/intro/", "Getting started guide"),
        ("/ieee/software/", "IEEE Software")])
    return page(PORTAL[0], PORTAL[1] + f"<ul>{links}</ul>")


@app.get("/academics/cs101-introduction-to-computing")
async def cs101_new():
    return page(*CS101_NEW)


@app.get("/academics/cs102-programming-fundamentals")
async def cs102():
    return page(*CS102)


@app.get("/tutorials/html-tables")
async def tables():
    return page(*TABLES)


@app.get("/old/html-tables.html")
async def tables_old():
    return RedirectResponse("/tutorials/html-tables", status_code=301)


@app.get("/guide/intro/")
async def guide_slash():
    return page(*GUIDE)


@app.get("/netscape/table_sample.html")
async def netscape():
    return RedirectResponse("/", status_code=302)


@app.get("/ieee/software/2009/article-42")
async def ieee():
    return RedirectResponse("/ieee/software/", status_code=301)


@app.get("/ieee/software/")
async def ieee_section():
    return page(*SECTION)


@app.get("/textbook/compsci")
async def textbook():
    return RedirectResponse(f"{ALT}/play", status_code=301)


@app.get("/play")
async def casino():
    return page("Mega Slots Casino - Play Online", "Spin the slots, live casino, poker and sports betting. "
                "Claim your welcome bonus today.")


@app.get("/catalog")
async def parked():
    return page("catalog.com", "This domain is for sale! Buy this domain today. Related searches: hosting, "
                "web design, cheap domains.")


@app.get("/whatis/definition/{rest:path}")
async def whatis(rest: str):
    return page("Page Not Found | TechTarget", "Sorry, the page you are looking for could not be found.")


@app.get("/kb/{rest:path}")
async def kb(rest: str):
    # every address here returns the same generic page with HTTP 200 (a soft-404 with no error words)
    return page("Support Centre", "Browse our help topics or contact support. Popular topics: accounts, "
                "billing, downloads, browser settings and student portal access.")


@app.get("/members/report")
async def blocked():
    return HTMLResponse("<title>Access denied</title>Forbidden", status_code=403)


@app.get("/slow")
async def slow():
    await asyncio.sleep(6)
    return page("Slow page", "finally")


# ---------------------------------------------------------------- fake Wayback Machine

@app.get("/wayback/available")
async def available(url: str, timestamp: str = ""):
    hit = ARCHIVE.get(url) or ARCHIVE.get(url.rstrip("/")) or ARCHIVE.get(url + "/")
    if not hit:
        return JSONResponse({"url": url, "archived_snapshots": {}})
    ts, _ = hit
    return JSONResponse({"url": url, "archived_snapshots": {"closest": {
        "available": True, "status": "200", "timestamp": ts, "url": f"{BASE}/web/{ts}/{url}"}}})


@app.get("/web/{ts}/{rest:path}")
async def snapshot(ts: str, rest: str, request: Request):
    orig = rest.replace("http:/", "http://", 1) if rest.startswith("http:/") and not rest.startswith("http://") else rest
    hit = ARCHIVE.get(orig) or ARCHIVE.get(orig.rstrip("/")) or ARCHIVE.get(orig + "/")
    if not hit:
        return HTMLResponse("not archived", status_code=404)
    title, text = hit[1]
    banner = "" if ts.endswith("id_") else (
        f"<div style='background:#222;color:#fff;padding:8px'>DEMO ARCHIVE &middot; snapshot {hit[0][:8]} "
        f"of {orig}</div>")
    return page(title, text, banner)


def run():
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="error")       # a warning for each https try would only puzzle


if __name__ == "__main__":
    run()
