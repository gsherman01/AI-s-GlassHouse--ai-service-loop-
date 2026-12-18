"""Turn the presentation markdown files into PDFs: markdown → HTML → headless Chrome (or Edge) prints it.

Why this route: no LaTeX or pandoc needed, and the browser renders tables, code and box-drawing diagrams well.
Needs the `markdown` package (pip install markdown) and Chrome or Edge installed.
Run from anywhere:  python presentation/build_pdf.py
"""
from __future__ import annotations

import re
import subprocess
import sys
import tempfile
from pathlib import Path

import markdown

HERE = Path(__file__).resolve().parent
BROWSERS = [r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"]

BASE_CSS = """
body { font-family: "Segoe UI", Arial, sans-serif; color: #1d1d1f; line-height: 1.45; }
h1, h2, h3 { color: #0b3d5c; line-height: 1.2; }
code { font-family: Consolas, "Courier New", monospace; background: #f2f4f6; padding: 0 3px; border-radius: 3px; }
pre { background: #f6f8fa; border: 1px solid #dde3e8; border-radius: 6px; padding: 10px 12px;
      white-space: pre; overflow: hidden; line-height: 1.25; }
pre code { background: none; padding: 0; }
table { border-collapse: collapse; width: 100%; margin: 8px 0 14px; }
th, td { border: 1px solid #cfd8df; padding: 5px 8px; text-align: left; vertical-align: top; }
th { background: #e8f0f6; }
code.flag { white-space: nowrap; }  /* keep --verify-on-stop on one line */
tr { page-break-inside: avoid; }
hr { border: none; border-top: 2px solid #0b3d5c; margin: 22px 0; }
"""

DOC_CSS = BASE_CSS + """
@page { size: A4; margin: 16mm 15mm; }
body { font-size: 10.5pt; }
h1 { font-size: 22pt; } h2 { font-size: 15pt; page-break-after: avoid; } h3 { font-size: 12.5pt; page-break-after: avoid; }
pre { font-size: 8.3pt; page-break-inside: avoid; }
"""

SLIDE_CSS = BASE_CSS + """
@page { size: 297mm 167mm; margin: 0; }
body { margin: 0; font-size: 15pt; }
section { box-sizing: border-box; width: 297mm; height: 167mm; padding: 11mm 16mm; overflow: hidden;
          page-break-after: always; border-top: 9px solid #0b3d5c; }
section:last-child { page-break-after: auto; }
h1 { font-size: 27pt; margin: 0 0 8px; } h2 { font-size: 20pt; color: #2a6f97; }
td, th { padding: 4px 9px; font-size: 13pt; }
pre { font-size: 11.5pt; }
section.title { display: flex; flex-direction: column; justify-content: center; }
section.title h1 { font-size: 40pt; }
"""


def to_html(md_text: str) -> str:
    """Convert markdown to an HTML fragment with tables and fenced code."""
    html = markdown.markdown(md_text, extensions=["tables", "fenced_code", "sane_lists"])
    return re.sub(r"<code>(--[^<]*)</code>", r'<code class="flag">\1</code>', html)


def page(body: str, css: str, title: str) -> str:
    """Wrap an HTML fragment in a full page with its stylesheet."""
    return f'<!DOCTYPE html><html><head><meta charset="utf-8"><title>{title}</title><style>{css}</style></head>' \
           f"<body>{body}</body></html>"


def slides_html(md_text: str) -> str:
    """One <section> per slide: slides are separated by a line with only '---'."""
    parts = [p for p in md_text.split("\n---\n") if p.strip()]
    return "".join(f'<section class="{"title" if i == 0 else ""}">{to_html(p)}</section>' for i, p in enumerate(parts))


def print_pdf(html: str, out: Path):
    """Write the HTML to a temp file and print it to PDF with a headless browser."""
    browser = next((b for b in BROWSERS if Path(b).exists()), None)
    if not browser:
        sys.exit("No Chrome or Edge found. Install one, or edit BROWSERS in build_pdf.py.")
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "page.html"
        src.write_text(html, encoding="utf-8")
        subprocess.run([browser, "--headless=new", "--disable-gpu", "--no-pdf-header-footer",
                        f"--user-data-dir={Path(tmp) / 'profile'}", f"--print-to-pdf={out}", src.as_uri()],
                       check=True, capture_output=True, timeout=120)
    print(f"wrote {out}")


def main():
    """Build the document PDF and the slides PDF next to their markdown files."""
    doc = (HERE / "glasshouse_presentation.md").read_text(encoding="utf-8")
    print_pdf(page(to_html(doc), DOC_CSS, "AI's GlassHouse"), HERE / "glasshouse_presentation.pdf")
    slides = (HERE / "glasshouse_slides.md").read_text(encoding="utf-8")
    print_pdf(page(slides_html(slides), SLIDE_CSS, "AI's GlassHouse: slides"), HERE / "glasshouse_slides.pdf")


if __name__ == "__main__":
    main()
