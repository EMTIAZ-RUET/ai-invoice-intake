"""Build-time guard: fail if this environment cannot render Japanese text in PDFs.

The sample PDFs use a non-embedded CJK font (HeiseiKakuGo-W5). Without a Japanese system font,
pdfium renders those glyphs as blank: the page image the AI sees has numbers but no Japanese,
and the text layer loses characters too. That happened in the first Docker run; this check makes
it impossible to ship such an image again.
"""

import sys
from pathlib import Path

import pypdfium2 as pdfium

ROOT = Path(__file__).resolve().parents[1]


def dark_pixels_in_title(pdf_path: Path) -> int:
    page = pdfium.PdfDocument(str(pdf_path))[0]
    image = page.render(scale=2.0).to_pil().convert("L")
    w, h = image.size
    # the addressee line "株式会社サンプル商事 経理部 御中" sits top-left, above any digits
    box = image.crop((int(w * 0.07), int(h * 0.105), int(w * 0.42), int(h * 0.135)))
    return sum(1 for px in box.getdata() if px < 128)


if __name__ == "__main__":
    pdf = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "invoices" / "invoice_01.pdf"
    count = dark_pixels_in_title(pdf)
    if count < 300:
        print(f"FAIL: Japanese glyphs not rendered ({count} dark pixels). Install a CJK font (fonts-ipafont-gothic).")
        sys.exit(1)
    print(f"ok: Japanese glyphs render ({count} dark pixels)")
