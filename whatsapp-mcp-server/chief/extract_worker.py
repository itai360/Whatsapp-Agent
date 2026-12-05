"""Text extraction from untrusted documents, run in a separate process.

Invoked as `python -I -m chief.extract_worker <path> <kind>` by chief.media
with a timeout and memory limit. It only READS files: macros, scripts,
formulas and embedded objects are never executed (python-docx / openpyxl /
pypdf do not execute content; openpyxl is opened with data_only=True so
cached formula values are read, not evaluated). Output: JSON on stdout.
"""

from __future__ import annotations

import json
import sys

MAX_CHARS = 200_000
MAX_PAGES = 60


def _limit_resources() -> None:
    try:
        import resource

        resource.setrlimit(resource.RLIMIT_AS, (1024 * 1024 * 1024, 1024 * 1024 * 1024))
        resource.setrlimit(resource.RLIMIT_CPU, (60, 60))
    except Exception:
        pass


def extract(path: str, kind: str) -> dict:
    text = ""
    if kind == "pdf":
        from pypdf import PdfReader

        r = PdfReader(path)
        parts = []
        for i, page in enumerate(r.pages):
            if i >= MAX_PAGES:
                parts.append(f"[... {len(r.pages) - MAX_PAGES} more pages]")
                break
            parts.append(page.extract_text() or "")
        text = "\n".join(parts)
    elif kind == "docx":
        import docx

        d = docx.Document(path)
        parts = [p.text for p in d.paragraphs]
        for t in d.tables:
            for row in t.rows:
                parts.append(" | ".join(c.text for c in row.cells))
        text = "\n".join(parts)
    elif kind == "xlsx":
        import openpyxl

        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        parts = []
        for ws in wb.worksheets:
            parts.append(f"## {ws.title}")
            for n, row in enumerate(ws.iter_rows(values_only=True)):
                if n > 2000:
                    parts.append("[...]")
                    break
                vals = [str(v) for v in row if v is not None]
                if vals:
                    parts.append(" | ".join(vals))
        text = "\n".join(parts)
    elif kind == "txt":
        with open(path, "rb") as fh:
            raw = fh.read(MAX_CHARS * 4)
        for enc in ("utf-8", "utf-16", "cp1255", "latin-1"):
            try:
                text = raw.decode(enc)
                break
            except UnicodeDecodeError:
                continue
    elif kind == "ocr":
        import pytesseract
        from PIL import Image

        Image.MAX_IMAGE_PIXELS = 40_000_000
        with Image.open(path) as im:
            text = pytesseract.image_to_string(im, lang="heb+eng", timeout=50)
    else:
        return {"ok": False, "error": f"unsupported kind {kind}"}
    text = text.replace("\x00", "").strip()
    return {"ok": True, "text": text[:MAX_CHARS], "truncated": len(text) > MAX_CHARS}


def main() -> None:
    _limit_resources()
    try:
        res = extract(sys.argv[1], sys.argv[2])
    except Exception as e:  # report, never crash the caller
        res = {"ok": False, "error": f"{type(e).__name__}: {e}"[:300]}
    sys.stdout.write(json.dumps(res, ensure_ascii=False))


if __name__ == "__main__":
    main()
