"""Build the 11e battleplan map assets for the web app.

Two variants per matchup, both cropped to the exact play area (the source
PNGs are 1420x1938 with a 6px side / 9px top-bottom black frame, so the
inside is 1408x1920 px = 44" x 60" at 32 px/inch):

  map_XX.webp      clean board (no deployment shading / measurements),
                   880x1200 = 20 px/inch, matching PX_PER_INCH in the app.
  map_XX_ref.webp  the original annotated page map, kept at native crop
                   resolution so the printed measurements stay readable in
                   the reference pop-up.
"""

import argparse
import json
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "WH40k-11e-terrain-layout"
CLEAN_SRC = SRC / "clean"
DST = ROOT / "fishpond-mathhammer" / "public" / "battleplans-11e"

SRC_SIZE = (1420, 1938)
CROP = (6, 9, 1414, 1929)  # left, top, right, bottom -> 1408 x 1920
BOARD_SIZE = (880, 1200)
BOARD_QUALITY = 82
REF_QUALITY = 78


def convert(src, dst, size, quality):
    with Image.open(src) as source:
        img = source.convert("RGB")
    if img.size != SRC_SIZE:
        raise ValueError(f"{src.name}: unexpected size {img.size}")
    out = img.crop(CROP)
    if size:
        out = out.resize(size, Image.LANCZOS)
    out.save(dst, "WEBP", quality=quality, method=6)
    return dst.stat().st_size


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--maps", nargs="+", help="optional map ids, e.g. map_02 map_03")
    args = parser.parse_args()
    rows = json.loads((SRC / "matchups.json").read_text(encoding="utf-8"))
    if args.maps:
        requested = set(args.maps)
        available = {Path(row["map"]).stem for row in rows}
        if unknown := requested - available:
            raise ValueError(f"Unknown map id(s): {', '.join(sorted(unknown))}")
        rows = [row for row in rows if Path(row["map"]).stem in requested]
    DST.mkdir(parents=True, exist_ok=True)
    board_bytes = ref_bytes = 0
    for row in rows:
        stem = Path(row["map"]).stem
        board_bytes += convert(
            CLEAN_SRC / f"{stem}_clean.png", DST / f"{stem}.webp", BOARD_SIZE, BOARD_QUALITY
        )
        ref_bytes += convert(SRC / row["map"], DST / f"{stem}_ref.webp", None, REF_QUALITY)
    print(f"{len(rows)} maps")
    print(f"board: {board_bytes / 1024 / 1024:.1f} MB ({board_bytes // len(rows) // 1024} KB each)")
    print(f"ref:   {ref_bytes / 1024 / 1024:.1f} MB ({ref_bytes // len(rows) // 1024} KB each)")


if __name__ == "__main__":
    main()
