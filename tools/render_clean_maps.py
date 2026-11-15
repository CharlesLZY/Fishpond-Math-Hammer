"""Batch-render clean versions of all official 11e battleplan maps.

The page mapping comes from WH40k-11e-terrain-layout/matchups.json. Each output
matches its source PNG dimensions and is named map_XX_clean.png.

Examples:
  python tools/render_clean_maps.py
  python tools/render_clean_maps.py --maps map_01 map_16 map_45
  python tools/render_clean_maps.py --skip-existing
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from PIL import Image

from render_clean_map import rebuild_map


ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PDF = ROOT / "warhammer_40,000_event_companion-latest.pdf"
DEFAULT_SOURCE_DIR = ROOT / "WH40k-11e-terrain-layout"
DEFAULT_MANIFEST = DEFAULT_SOURCE_DIR / "matchups.json"
DEFAULT_OUTPUT_DIR = DEFAULT_SOURCE_DIR / "clean"


def normalized_map_id(value: str) -> str:
    stem = Path(value).stem
    if stem.endswith("_clean"):
        stem = stem.removesuffix("_clean")
    return stem


def load_manifest(path: Path) -> list[dict]:
    rows = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(rows, list) or not rows:
        raise ValueError(f"Manifest must contain a non-empty list: {path}")
    for row in rows:
        if not isinstance(row, dict) or "map" not in row or "page" not in row:
            raise ValueError(f"Manifest row is missing map/page: {row!r}")
    return rows


def render_batch(
    pdf_path: Path,
    manifest_path: Path,
    source_dir: Path,
    output_dir: Path,
    requested_maps: set[str] | None = None,
    skip_existing: bool = False,
    include_battleplan: bool = True,
) -> list[Path]:
    if not pdf_path.is_file():
        raise FileNotFoundError(f"PDF not found: {pdf_path}")
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Manifest not found: {manifest_path}")

    rows = load_manifest(manifest_path)
    available = {normalized_map_id(row["map"]) for row in rows}
    if requested_maps:
        unknown = requested_maps - available
        if unknown:
            raise ValueError(f"Unknown map id(s): {', '.join(sorted(unknown))}")
        rows = [
            row for row in rows if normalized_map_id(row["map"]) in requested_maps
        ]

    output_dir.mkdir(parents=True, exist_ok=True)
    outputs = []
    for index, row in enumerate(rows, start=1):
        source_name = row["map"]
        map_id = normalized_map_id(source_name)
        reference_path = source_dir / source_name
        output_path = output_dir / f"{map_id}_clean.png"
        if not reference_path.is_file():
            raise FileNotFoundError(f"Reference map not found: {reference_path}")

        with Image.open(reference_path) as reference:
            output_size = reference.size

        if skip_existing and output_path.is_file():
            with Image.open(output_path) as existing:
                if existing.size == output_size:
                    print(
                        f"[{index:02d}/{len(rows):02d}] {map_id}: skipped "
                        f"({output_size[0]}x{output_size[1]})"
                    )
                    outputs.append(output_path)
                    continue

        terrain_count, _ = rebuild_map(
            pdf_path,
            int(row["page"]),
            output_path,
            output_size,
            include_battleplan=include_battleplan,
        )
        with Image.open(output_path) as rendered:
            if rendered.size != output_size or rendered.mode != "RGB":
                raise RuntimeError(
                    f"Invalid output {output_path}: {rendered.size} {rendered.mode}"
                )
        print(
            f"[{index:02d}/{len(rows):02d}] {map_id}: page {row['page']}, "
            f"{terrain_count} terrain layers, {output_size[0]}x{output_size[1]}"
        )
        outputs.append(output_path)

    total_bytes = sum(path.stat().st_size for path in outputs)
    print(
        f"\nRendered {len(outputs)} map(s) to {output_dir.resolve()} "
        f"({total_bytes / 1024 / 1024:.1f} MB)"
    )
    return outputs


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Batch-render clean 11e maps from selected PDF layers"
    )
    parser.add_argument("--pdf", type=Path, default=DEFAULT_PDF)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--source-dir", type=Path, default=DEFAULT_SOURCE_DIR)
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument(
        "--maps",
        nargs="+",
        help="optional map ids or filenames, e.g. map_01 map_16.png",
    )
    parser.add_argument(
        "--skip-existing",
        action="store_true",
        help="reuse outputs whose dimensions already match the source",
    )
    parser.add_argument(
        "--terrain-only",
        action="store_true",
        help="omit deployment boundaries, territory divider, and objectives",
    )
    args = parser.parse_args()

    requested_maps = (
        {normalized_map_id(value) for value in args.maps} if args.maps else None
    )
    render_batch(
        args.pdf,
        args.manifest,
        args.source_dir,
        args.out_dir,
        requested_maps=requested_maps,
        skip_existing=args.skip_existing,
        include_battleplan=not args.terrain_only,
    )


if __name__ == "__main__":
    main()