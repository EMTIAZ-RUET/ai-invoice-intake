"""An invoice file as the rest of the system sees it: page images + an optional text layer.

Plain data, no file reading (that is adapters/ingest.py), so the core logic can be tested with any bytes.
"""

from __future__ import annotations

import base64
import io
from dataclasses import dataclass, field

from PIL import Image


@dataclass
class Document:
    filename: str
    sha256: str
    pages_jpeg: list[bytes]
    text_layer: str | None = None
    source_kind: str = "image"  # "pdf_text", "pdf_scan", "image"
    pages_b64: list[str] = field(init=False)

    def __post_init__(self):
        self.pages_b64 = [base64.b64encode(p).decode() for p in self.pages_jpeg]


A4_SHORT_EDGE_INCHES = 8.27  # Japanese business invoices are A4


def estimated_dpi(doc: Document) -> float | None:
    """Resolution of a scanned document, assuming A4 paper. None for text-layer PDFs (vector, no scan)."""
    if doc.source_kind == "pdf_text":
        return None
    shortest = min(min(Image.open(io.BytesIO(p)).size) for p in doc.pages_jpeg)
    return shortest / A4_SHORT_EDGE_INCHES
