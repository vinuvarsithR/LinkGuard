"""Creates the demo documents (a PDF handout and a Word policy file) in demo_docs/."""
from pathlib import Path

import pymupdf
import docx
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt, RGBColor

from demo_site import BASE

OUT = Path(__file__).parent / "demo_docs"


def make_pdf(path: Path):
    doc = pymupdf.open()
    doc.set_metadata({"title": "Sample course handout (DEMO - links point to the built-in test site)",
                      "creationDate": "D:20091115000000"})
    pages = [
        ("Lecture 1: The Web and HTML",
         [f"Course page with all lecture handouts: {BASE}/courses/cs101",
          f"Read the HTML table tutorial at {BASE}/old/html-tables.html before the lab.",
          f"Netscape's original table example is still a good reference: {BASE}/netscape/table_sample.html",
          "The first graphical browser came from NCSA, see http://old-ncsa-server.invalid/mosaic/",
          f"For a definition of HTML visit {BASE}/whatis/definition/html."]),
        ("Lecture 2: Programming basics",
         [f"Beginners should start with the guide at {BASE}/guide/intro",
          f"Textbook companion website: {BASE}/textbook/compsci",
          f"Quality in practice (journal article): {BASE}/ieee/software/2009/",
          "article-42",   # URL split across two lines, as often happens in PDFs
          f"Browser setup help: {BASE}/kb/article-77",
          f"Domain and hosting background: {BASE}/catalog"]),
        ("Lecture 3: Further reading",
         [f"Faculty-only report (login needed): {BASE}/members/report",
          f"Mirror of slides (slow server): {BASE}/slow",
          f"Portal home page: {BASE}/",
          "Contact the course team for help."]),
    ]
    for title, lines in pages:
        page = doc.new_page()
        page.insert_text((60, 70), title, fontsize=16)
        y = 110
        for ln in lines:
            page.insert_text((60, y), ln, fontsize=10)
            y += 22
    # two clickable links (annotations) on page 3
    p = doc[2]
    p.insert_text((60, y + 10), "Clickable: HTML Tables Tutorial (old address)", fontsize=10, color=(0, 0, 0.8))
    p.insert_link({"kind": pymupdf.LINK_URI, "from": pymupdf.Rect(58, y - 2, 330, y + 14),
                   "uri": f"{BASE}/old/html-tables.html"})
    p.insert_text((60, y + 32), "Clickable: Getting Started Guide", fontsize=10, color=(0, 0, 0.8))
    p.insert_link({"kind": pymupdf.LINK_URI, "from": pymupdf.Rect(58, y + 20, 300, y + 36),
                   "uri": f"{BASE}/guide/intro"})
    doc.save(path)


def add_hyperlink(paragraph, url, text):
    r_id = paragraph.part.relate_to(url, RT.HYPERLINK, is_external=True)
    h = OxmlElement("w:hyperlink")
    h.set(qn("r:id"), r_id)
    run = OxmlElement("w:r")
    rpr = OxmlElement("w:rPr")
    color = OxmlElement("w:color"); color.set(qn("w:val"), "1F4FD8"); rpr.append(color)
    u = OxmlElement("w:u"); u.set(qn("w:val"), "single"); rpr.append(u)
    run.append(rpr)
    t = OxmlElement("w:t"); t.text = text; run.append(t)
    h.append(run)
    paragraph._p.append(h)


def make_docx(path: Path):
    d = docx.Document()
    d.core_properties.title = "Sample lab policy (DEMO)"
    import datetime as dt
    d.core_properties.created = dt.datetime(2010, 3, 1)
    d.add_heading("Student Lab Policy", 1)
    p = d.add_paragraph("All students must complete the ")
    add_hyperlink(p, f"{BASE}/guide/intro", "Getting Started Guide")
    p.add_run(" before using the lab machines.")
    p = d.add_paragraph("Formatting rules for submitted reports follow the ")
    add_hyperlink(p, f"{BASE}/old/html-tables.html", "HTML tables tutorial")
    p.add_run(".")
    p = d.add_paragraph("Course information is published on the ")
    add_hyperlink(p, f"{BASE}/courses/cs101", "CS101 course page")
    p.add_run(".")
    p = d.add_paragraph("Recommended textbook: ")
    add_hyperlink(p, f"{BASE}/textbook/compsci", "companion website")
    d.add_paragraph("Lab manual: see the copy in this folder.")
    p = d.add_paragraph("Lab manual (local copy): ")
    add_hyperlink(p, "resources/lab-manual.txt", "lab-manual.txt")
    d.add_paragraph(f"Browser configuration steps are described at {BASE}/kb/article-77 (plain text, not clickable).")
    p = d.add_paragraph("Questions: ")
    add_hyperlink(p, "mailto:labhelp@example.edu", "labhelp@example.edu")
    t = d.add_table(rows=1, cols=2)
    t.cell(0, 0).text = "Reference"
    c = t.cell(0, 1).paragraphs[0]
    add_hyperlink(c, f"{BASE}/netscape/table_sample.html", "Table sample")
    d.save(path)


def main():
    OUT.mkdir(exist_ok=True)
    for old in OUT.glob("*.*"):          # remove samples made by older versions
        if old.suffix in (".pdf", ".docx"):
            old.unlink()
    (OUT / "resources").mkdir(exist_ok=True)
    (OUT / "resources" / "lab_manual.txt").write_text("Lab manual (demo file).", encoding="utf-8")
    make_pdf(OUT / "Sample_Course_Handout_DEMO.pdf")
    make_docx(OUT / "Sample_Lab_Policy_DEMO.docx")
    return OUT


if __name__ == "__main__":
    print(main())
