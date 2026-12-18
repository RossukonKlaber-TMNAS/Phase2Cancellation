"""
msg_to_pdf.py - Convert Outlook .msg files into plain-text PDFs.

No colors, no sections, no tables, no images, no attachments.
Just: From / Sent / To / Cc / Subject, a blank line, then the email body.

Usage:
    python msg_to_pdf.py                      (converts every .msg in the current folder)
    python msg_to_pdf.py C:\\emails           (converts every .msg in that folder)
    python msg_to_pdf.py C:\\emails C:\\pdfs   (input folder, output folder)
    python msg_to_pdf.py one_email.msg        (converts a single file)

One-time install:
    pip install extract-msg reportlab
"""
import re
import sys
from pathlib import Path

import extract_msg
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas
from reportlab.lib.utils import simpleSplit

# ---- Layout settings (plain and boring on purpose) ----
FONT = "Helvetica"
FONT_SIZE = 10
LEADING = 12.5
MARGIN = 54  # 0.75 inch
PAGE_W, PAGE_H = letter

# Characters the built-in PDF font can't draw -> plain equivalents
CHAR_MAP = {
    "\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"',
    "\u2013": "-", "\u2014": "-", "\u2026": "...", "\u00a0": " ",
    "\u200b": "", "\ufeff": "", "\u2022": "*", "\u2192": "->",
}


def clean(text):
    for k, v in CHAR_MAP.items():
        text = text.replace(k, v)
    # anything still outside latin-1 becomes '?' instead of crashing
    return text.encode("latin-1", "replace").decode("latin-1")


def html_to_text(html):
    """Fallback only, for the rare email that has no plain-text body."""
    if isinstance(html, bytes):
        html = html.decode("utf-8", "replace")
    html = re.sub(r"(?is)<(script|style).*?>.*?</\1>", "", html)
    html = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</tr>", "\n", html)
    html = re.sub(r"<[^>]+>", "", html)
    for a, b in (("&nbsp;", " "), ("&amp;", "&"), ("&lt;", "<"), ("&gt;", ">"), ("&quot;", '"'), ("&#39;", "'")):
        html = html.replace(a, b)
    return html


def build_text(msg):
    sent = ""
    if msg.date:
        try:
            sent = msg.date.strftime("%A, %B %d, %Y %I:%M %p").replace(" 0", " ")
        except Exception:
            sent = str(msg.date)

    header = [
        f"From: {msg.sender or ''}",
        f"Sent: {sent}",
        f"To: {msg.to or ''}",
    ]
    if msg.cc:
        header.append(f"Cc: {msg.cc}")
    header.append(f"Subject: {msg.subject or ''}")

    body = msg.body
    if not body and msg.htmlBody:
        body = html_to_text(msg.htmlBody)
    if isinstance(body, bytes):
        body = body.decode("utf-8", "replace")
    body = (body or "").replace("\r\n", "\n").replace("\r", "\n")

    return "\n".join(header) + "\n\n" + body.strip() + "\n"


def write_pdf(text, out_path):
    c = canvas.Canvas(str(out_path), pagesize=letter)
    c.setFont(FONT, FONT_SIZE)
    max_w = PAGE_W - 2 * MARGIN
    y = PAGE_H - MARGIN

    for raw_line in clean(text).split("\n"):
        # wrap long lines to the page width; keep blank lines as blank lines
        lines = simpleSplit(raw_line, FONT, FONT_SIZE, max_w) if raw_line.strip() else [""]
        for line in lines:
            if y < MARGIN:
                c.showPage()
                c.setFont(FONT, FONT_SIZE)
                y = PAGE_H - MARGIN
            c.drawString(MARGIN, y, line)
            y -= LEADING
    c.save()


def convert(msg_path, out_dir):
    msg = extract_msg.Message(str(msg_path))  # attachments are never read or saved
    try:
        text = build_text(msg)
    finally:
        msg.close()
    out_path = out_dir / (msg_path.stem + ".pdf")
    write_pdf(text, out_path)
    return out_path


def main():
    args = sys.argv[1:]
    src = Path(args[0]) if args else Path.cwd()
    if src.is_file():
        files = [src]
        out_dir = Path(args[1]) if len(args) > 1 else src.parent
    else:
        files = sorted(src.glob("*.msg"))
        out_dir = Path(args[1]) if len(args) > 1 else src / "pdf_output"
    out_dir.mkdir(parents=True, exist_ok=True)

    if not files:
        print(f"No .msg files found in {src}")
        return

    ok, failed = 0, []
    for f in files:
        try:
            out = convert(f, out_dir)
            print(f"OK    {f.name} -> {out.name}")
            ok += 1
        except Exception as e:
            print(f"FAIL  {f.name}: {e}")
            failed.append(f.name)

    print(f"\nDone. {ok} converted, {len(failed)} failed. Output: {out_dir}")


if __name__ == "__main__":
    '''
    1. CD to folder xx\Phase2Cancellation\SampleDocuments> 
    2. Update the python arguments
    Example : python msg_to_pdf.py .\\EmailsMSG_set2 .\\EmailsPDF_set2
        - EmailsMSG_set2 is a source folder which contains the .msg files
        - EmailsPDF_set2 is a destination folder where the converted pdf files will be stored.
    '''
    #python msg_to_pdf.py .\\EmailsMSG_set2 .\\EmailsPDF_set2
    main()
