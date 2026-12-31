"""Run PDFium and Tesseract out of the scheduler process, with page and pixel caps."""

import io
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import pypdfium2 as pdf
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]


def readable(text):
    if (
        text.count("\ufffd") > 3
        or len(re.findall(r"[a-zA-Z\u0980-\u09ff]", text)) < 130
    ):
        return False
    return bool(
        re.search(
            r"university|applicants?|qualification|degree|recruitment|candidates?|experience|job title|education|নিয়োগ|নিয়োগ|প্রার্থী|স্নাতক|বেতন|যোগ্যতা",
            text,
            re.IGNORECASE,
        )
    )


def read(data):
    pages = []
    scans = {}
    with tempfile.TemporaryDirectory() as folder:
        if data.startswith(b"%PDF-"):
            truncated = read_pages(data, folder, pages, scans)
        else:
            truncated = False
            with Image.open(io.BytesIO(data), formats=["PNG", "JPEG", "WEBP"]) as img:
                if img.width * img.height > 18000000:
                    raise ValueError("Image too large")
                img.thumbnail((2180, 2180))
                scans[0] = Path(folder) / "0.png"
                img.convert("L").save(scans[0])
                pages.append(None)
        if scans:
            run = subprocess.run(
                ["node", str(ROOT / "ocr/read.cjs"), *map(str, scans.values())],
                capture_output=True,
                check=True,
                timeout=220,
            )
            for pos, line in zip(scans, run.stdout.decode().splitlines(), strict=True):
                obj = json.loads(line)
                pages[pos] = {
                    "text": obj["text"][:18000],
                    "method": "OCR",
                    "confidence": obj["confidence"],
                }
        return {"pages": pages, "truncated": truncated}


def read_pages(data, folder, pages, scans):
    with pdf.PdfDocument(data) as document:
        for i in range(min(len(document), 12)):
            page = document[i]
            text = page.get_textpage().get_text_range()
            if readable(text):
                pages.append({"text": text[:18000], "method": "PDF"})
            else:
                path = Path(folder) / f"{i}.png"
                scale = min(3, 2180 / max(page.get_size()))
                page.render(scale=scale, grayscale=True).to_pil().save(path)
                scans[i] = path
                pages.append(None)
            page.close()
        return len(document) > len(pages)


if __name__ == "__main__":
    print(json.dumps(read(sys.stdin.buffer.read())))
