"""Turn an uploaded file (PDF or image) into a core Document: page images + an optional text layer."""

from __future__ import annotations

import hashlib
import io
from pathlib import Path

import pypdfium2 as pdfium
from PIL import Image, ImageOps

from ..core.document import Document

MAX_EDGE = 1800          # px: enough for 8pt Japanese text on A4, keeps image tokens bounded
JPEG_QUALITY = 85
MIN_TEXT_CHARS = 40      # below this a PDF is treated as a scan (no usable text layer)
SUPPORTED = {".pdf", ".jpg", ".jpeg", ".png", ".tif", ".tiff", ".webp"}


def _to_jpeg(image: Image.Image) -> bytes:
    image = ImageOps.exif_transpose(image).convert("RGB")
    image.thumbnail((MAX_EDGE, MAX_EDGE))
    buf = io.BytesIO()
    image.save(buf, format="JPEG", quality=JPEG_QUALITY, optimize=True)
    return buf.getvalue()


def load_bytes(filename: str, data: bytes) -> Document:
    suffix = Path(filename).suffix.lower()
    if suffix not in SUPPORTED:
        raise ValueError(f"unsupported file type: {suffix}")
    digest = hashlib.sha256(data).hexdigest()
    if suffix == ".pdf":
        pdf = pdfium.PdfDocument(data)
        pages, texts = [], []
        for page in pdf:
            pages.append(_to_jpeg(page.render(scale=2.0).to_pil()))
            texts.append(page.get_textpage().get_text_bounded())
        text = "\n\n--- page break ---\n\n".join(t.strip() for t in texts).strip()
        has_text = len(text.replace("--- page break ---", "").strip()) >= MIN_TEXT_CHARS
        return Document(filename, digest, pages, text if has_text else None, "pdf_text" if has_text else "pdf_scan")
    image = Image.open(io.BytesIO(data))
    frames = []
    for index in range(getattr(image, "n_frames", 1)):  # multi-page TIFF
        image.seek(index)
        frames.append(_to_jpeg(image.copy()))
    return Document(filename, digest, frames, None, "image")


def load_path(path: str | Path) -> Document:
    path = Path(path)
    return load_bytes(path.name, path.read_bytes())
