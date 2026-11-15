"""Render a PDF page (or a region of it) to a PNG.

Usage examples:
  # full page 9 preview with a coordinate grid, to pick a region
  python tools/pdf_crop.py "warhammer_40,000_event_companion.pdf" -p 9 --grid -o page9_grid.png

  # crop by fractions of the page (left, top, right, bottom in 0..1)
  python tools/pdf_crop.py "warhammer_40,000_event_companion.pdf" -p 9 -r 0.05,0.10,0.50,0.45 --frac

  # crop by PDF points (72 pt = 1 inch; A4 = 595 x 842 pt)
  python tools/pdf_crop.py "warhammer_40,000_event_companion.pdf" -p 9 -r 30,85,300,380 --dpi 300

  # dump the text of a page
  python tools/pdf_crop.py "warhammer_40,000_event_companion.pdf" -p 9 --text
"""

import argparse
from pathlib import Path

import pymupdf


def parse_rect(value):
    parts = [float(v) for v in value.replace(" ", "").split(",")]
    if len(parts) != 4:
        raise argparse.ArgumentTypeError("rect must be 'x0,y0,x1,y1'")
    return parts


def draw_grid(pix, page_rect, zoom, step=50):
    """Overlay a labelled grid (in PDF points) so regions are easy to eyeball."""
    from PIL import Image, ImageDraw

    img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    draw = ImageDraw.Draw(img)
    for x in range(0, int(page_rect.width) + step, step):
        px = x * zoom
        draw.line([(px, 0), (px, img.height)], fill=(255, 0, 0), width=1)
        draw.text((px + 2, 2), str(x), fill=(255, 0, 0))
    for y in range(0, int(page_rect.height) + step, step):
        py = y * zoom
        draw.line([(0, py), (img.width, py)], fill=(0, 0, 255), width=1)
        draw.text((2, py + 2), str(y), fill=(0, 0, 255))
    return img


def main():
    ap = argparse.ArgumentParser(description="Crop/render a PDF page region to PNG")
    ap.add_argument("pdf")
    ap.add_argument("-p", "--page", type=int, required=True, help="1-based page number")
    ap.add_argument("-r", "--rect", type=parse_rect, help="x0,y0,x1,y1 region")
    ap.add_argument("--frac", action="store_true", help="treat --rect as 0..1 fractions of the page")
    ap.add_argument("--dpi", type=int, default=200)
    ap.add_argument("-o", "--out", help="output PNG path")
    ap.add_argument("--grid", action="store_true", help="overlay a point-coordinate grid")
    ap.add_argument("--text", action="store_true", help="print the page text instead of rendering")
    args = ap.parse_args()

    doc = pymupdf.open(args.pdf)
    page = doc[args.page - 1]

    if args.text:
        print(page.get_text())
        return

    page_rect = page.rect
    clip = None
    if args.rect:
        x0, y0, x1, y1 = args.rect
        if args.frac:
            x0, x1 = x0 * page_rect.width, x1 * page_rect.width
            y0, y1 = y0 * page_rect.height, y1 * page_rect.height
        clip = pymupdf.Rect(x0, y0, x1, y1)

    zoom = args.dpi / 72
    pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), clip=clip)

    out = Path(args.out) if args.out else Path(f"{Path(args.pdf).stem}_p{args.page}.png")
    out.parent.mkdir(parents=True, exist_ok=True)

    if args.grid and clip is None:
        draw_grid(pix, page_rect, zoom).save(out)
    else:
        pix.save(out)

    print(f"page size (pt): {page_rect.width:.0f} x {page_rect.height:.0f}")
    print(f"saved {out.resolve()}  ({pix.width}x{pix.height}px)")


if __name__ == "__main__":
    main()
