"""Contact sheet of a PDF's pages (for visual review): python backend/tools/sheet.py in.pdf out.png [cols]"""
import sys

import pypdfium2 as pdfium
from PIL import Image


def main(pdf_path: str, out_path: str, cols: int = 3, scale: float = 0.9) -> None:
    doc = pdfium.PdfDocument(pdf_path)
    ims = [p.render(scale=scale).to_pil() for p in doc]
    w, h = ims[0].size
    rows = (len(ims) + cols - 1) // cols
    sheet = Image.new("RGB", (w * cols + 8 * (cols - 1), h * rows + 8 * (rows - 1)), "#888")
    for i, im in enumerate(ims):
        sheet.paste(im, ((i % cols) * (w + 8), (i // cols) * (h + 8)))
    sheet.save(out_path)
    print(f"{len(ims)} pages -> {out_path}")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2], int(sys.argv[3]) if len(sys.argv) > 3 else 3)
