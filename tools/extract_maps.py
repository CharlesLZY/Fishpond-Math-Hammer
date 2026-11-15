"""Detect the battlefield board on each layout page and export it as map_XX.png.

The board is the only large image that stays fully inside the page, so the full-bleed
page background and the small terrain sprites are both ruled out by area/bounds.

  python tools/extract_maps.py "warhammer_40,000_event_companion.pdf" 9 53 WH40k-11e-terrain-layout
"""

import sys
from pathlib import Path

import pymupdf

DPI = 300


def find_board(page):
    """Largest image that stays inside the page (the full-bleed background is excluded)."""
    candidates = []
    for info in page.get_image_info():
        r = pymupdf.Rect(info["bbox"])
        if r.x0 < 0 or r.y0 < 0 or r.x1 > page.rect.x1 or r.y1 > page.rect.y1:
            continue
        candidates.append(r)
    if not candidates:
        return None
    return max(candidates, key=lambda r: r.get_area())


def main():
    pdf, first, last, outdir = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), Path(sys.argv[4])
    outdir.mkdir(parents=True, exist_ok=True)
    doc = pymupdf.open(pdf)
    zoom = pymupdf.Matrix(DPI / 72, DPI / 72)

    pages = list(range(first, last + 1))
    rects = {p: find_board(doc[p - 1]) for p in pages}

    # one crop box for the whole series so every map lines up
    box = pymupdf.Rect()
    for r in rects.values():
        if r is not None:
            box |= r
    print(f"uniform clip: ({box.x0:.1f},{box.y0:.1f},{box.x1:.1f},{box.y1:.1f})")

    for n, pno in enumerate(pages, start=1):
        if rects[pno] is None:
            print(f"p{pno}: no board found, skipped")
            continue
        pix = doc[pno - 1].get_pixmap(matrix=zoom, clip=box)
        out = outdir / f"map_{n:02d}.png"
        pix.save(out)
        print(f"p{pno} -> {out.name}  {pix.width}x{pix.height}")


if __name__ == "__main__":
    main()
