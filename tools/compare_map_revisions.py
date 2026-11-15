"""Compare battleplan revisions by matchup and retained map layers, not PDF xrefs."""

import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path

import numpy as np
import pymupdf
from scipy.optimize import linear_sum_assignment

from extract_matchups import parse_page
from render_clean_map import (
    clean_content_stream,
    find_board,
    find_terrain_forms,
    find_terrain_images,
    objective_token_count,
    render_content,
    render_drawings,
    select_battleplan_drawings,
)
from render_clean_maps import DEFAULT_MANIFEST, DEFAULT_PDF, ROOT, load_manifest


MATCHUP_FIELDS = (
    "left_force_disposition",
    "left_mission",
    "right_force_disposition",
    "right_mission",
    "layout",
)
LAYERS = ("grid", "terrain", "deployment", "territory", "objectives")
COMPARISON_SIZE = (880, 1200)


def placements_match(left, right, tolerance=0.001):
    """Ignore PDF coordinate rounding below 0.001 point, not actual layout moves."""
    groups = []
    for placements in (left, right):
        by_image = defaultdict(list)
        for image, transform in placements:
            by_image[image].append(transform)
        groups.append(by_image)
    if groups[0].keys() != groups[1].keys():
        return False
    for image, before in groups[0].items():
        after = groups[1][image]
        if len(before) != len(after):
            return False
        costs = np.max(
            np.abs(np.asarray(before)[:, None, :] - np.asarray(after)[None, :, :]),
            axis=2,
        )
        rows, columns = linear_sum_assignment(costs)
        if np.any(costs[rows, columns] > tolerance):
            return False
    return True


def matchup_key(row):
    return tuple(row[field] for field in MATCHUP_FIELDS)


def index_layout_pages(doc):
    pages = {}
    for page in doc:
        layout, cards = parse_page(page)
        if layout is None:
            continue
        if layout not in ("A", "B", "C"):
            raise ValueError(
                f"Unsupported layout {layout!r} on page {page.number + 1}; "
                "update the matchup manifest and app mapping explicitly"
            )
        key = (
            cards["left"]["force_disposition"],
            cards["left"]["mission"],
            cards["right"]["force_disposition"],
            cards["right"]["mission"],
            layout,
        )
        if not all(key) or key in pages:
            raise ValueError(f"Invalid or duplicate matchup on page {page.number + 1}")
        pages[key] = page.number + 1
    return pages


def image_digest(image):
    return hashlib.sha256(image.tobytes()).hexdigest()


def snapshot_page(doc, page):
    images = page.get_image_info(xrefs=True)
    _, board, board_rect = find_board(images, page.rect)
    drawings = select_battleplan_drawings(page.get_drawings(), board_rect)
    text = " ".join(word[4] for word in page.get_text("words", clip=board_rect))
    reference = page.get_pixmap(
        matrix=pymupdf.Matrix(
            COMPARISON_SIZE[0] / board_rect.width,
            COMPARISON_SIZE[1] / board_rect.height,
        ),
        clip=board_rect,
        alpha=False,
        annots=False,
    )
    reference_pixels = np.frombuffer(reference.samples, dtype=np.uint8).reshape(
        reference.height, reference.width, reference.n
    ).copy()
    content_xrefs = page.get_contents()
    content = b"\n".join(doc.xref_stream(xref) for xref in content_xrefs)
    forms = find_terrain_forms(doc, page)
    masks = {
        image[0]: image[1] for image in page.get_images(full=True)
    }
    mask_digests = {}
    placements = []
    for info in images:
        rect = pymupdf.Rect(info["bbox"])
        if (
            info["xref"] == board["xref"]
            or rect.get_area() >= board_rect.get_area()
            or not rect.intersects(board_rect)
        ):
            continue
        mask = masks[info["xref"]]
        if mask and mask not in mask_digests:
            mask_digests[mask] = pymupdf.Pixmap(doc, mask).digest.hex()
        image = (info["digest"].hex(), mask_digests.get(mask))
        placements.append((image, info["transform"]))
    form_bounds = [
        ("form", tuple(bbox))
        for _, name, parent, bbox in page.get_xobjects()
        if not parent and name in forms
    ]
    if not placements or not form_bounds:
        raise ValueError(f"Page {page.number + 1}: no terrain layers found")
    terrain, _ = clean_content_stream(
        content, forms, terrain_images=find_terrain_images(page), include_board=False
    )
    grid, _ = clean_content_stream(content, forms, include_terrain=False)
    fingerprints = {
        "grid": image_digest(
            render_content(
                doc, page, content_xrefs, grid, board_rect, COMPARISON_SIZE, False
            )
        ),
        "terrain": image_digest(
            render_content(
                doc, page, content_xrefs, terrain, board_rect, COMPARISON_SIZE, True
            )
        ),
    }
    for name, paths in zip(LAYERS[2:], drawings):
        fingerprints[name] = image_digest(
            render_drawings(paths, page.rect, board_rect, COMPARISON_SIZE)
        )
    return {
        "layers": fingerprints,
        "text": text,
        "reference": reference_pixels,
        "terrain_placements": placements,
        "terrain_form_bounds": form_bounds,
        "terrain_images": len(placements),
        "terrain_forms": len(forms),
        "objective_tokens": objective_token_count(drawings[2]),
        "deployment_boundaries": len(drawings[0]),
    }


def compare_revisions(old_pdf, new_pdf, manifest_path=DEFAULT_MANIFEST):
    rows = load_manifest(manifest_path)
    keys = {matchup_key(row) for row in rows}
    if len(keys) != len(rows):
        raise ValueError("The manifest contains duplicate matchup/layout entries")
    results = []
    with pymupdf.open(old_pdf) as old, pymupdf.open(new_pdf) as new:
        indexes = [index_layout_pages(doc) for doc in (old, new)]
        for label, index in zip(("old", "new"), indexes):
            if set(index) != keys:
                raise ValueError(
                    f"{label} PDF matchup set differs from the manifest: "
                    f"missing={keys - index.keys()}, added={index.keys() - keys}"
                )
        for row in rows:
            key = matchup_key(row)
            old_page, new_page = (index[key] for index in indexes)
            if old_page != int(row["page"]):
                raise ValueError(f"{row['map']}: old PDF page does not match manifest")
            before = snapshot_page(old, old[old_page - 1])
            after = snapshot_page(new, new[new_page - 1])
            if before["reference"].shape != after["reference"].shape:
                raise ValueError(f"{row['map']}: board crop changed; check map scale")
            delta = np.abs(
                before["reference"].astype(np.int16)
                - after["reference"].astype(np.int16)
            )
            changed = {
                layer: before["layers"][layer] != after["layers"][layer]
                for layer in LAYERS
            }
            changed["terrain"] = not (
                placements_match(before["terrain_placements"], after["terrain_placements"])
                and placements_match(
                    before["terrain_form_bounds"], after["terrain_form_bounds"]
                )
            )
            if (
                before["layers"]["terrain"] != after["layers"]["terrain"]
                and placements_match(
                    before["terrain_placements"], after["terrain_placements"], tolerance=0
                )
                and placements_match(
                    before["terrain_form_bounds"], after["terrain_form_bounds"], tolerance=0
                )
            ):
                changed["terrain"] = True
            changes = [layer for layer in LAYERS if changed[layer]]
            annotations_changed = before["text"] != after["text"]
            reference_pixels = int(np.any(delta, axis=2).sum())
            count_fields = (
                "terrain_images", "terrain_forms",
                "objective_tokens", "deployment_boundaries",
            )
            results.append({
                **row,
                "old_page": old_page,
                "new_page": new_page,
                "changed_layers": changes,
                "annotations_changed": annotations_changed,
                "reference_changed_pixels": reference_pixels,
                "reference_max_channel_delta": int(delta.max()),
                "reference_render_only": bool(
                    reference_pixels and not changes and not annotations_changed
                ),
                "before": {field: before[field] for field in count_fields},
                "after": {field: after[field] for field in count_fields},
            })
    return {
        "sources": {
            label: {
                "path": str(Path(path).resolve()),
                "sha256": hashlib.sha256(Path(path).read_bytes()).hexdigest(),
            }
            for label, path in (("old", old_pdf), ("new", new_pdf))
        },
        "reference_comparison_size": list(COMPARISON_SIZE),
        "terrain_coordinate_tolerance_pt": 0.001,
        "changed_maps": [
            Path(row["map"]).stem for row in results if row["changed_layers"]
        ],
        "reference_maps_to_update": [
            Path(row["map"]).stem for row in results
            if row["changed_layers"] or row["annotations_changed"]
        ],
        "reference_render_only_maps": [
            Path(row["map"]).stem for row in results if row["reference_render_only"]
        ],
        "maps": results,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--old", type=Path, default=ROOT / "warhammer_40,000_event_companion.pdf"
    )
    parser.add_argument("--new", type=Path, default=DEFAULT_PDF)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    report = compare_revisions(args.old, args.new, args.manifest)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(f"{len(report['changed_maps'])}/{len(report['maps'])} layouts changed")
    for row in report["maps"]:
        if row["changed_layers"]:
            print(
                f"{Path(row['map']).stem}: {row['left_force_disposition']} vs "
                f"{row['right_force_disposition']} / {row['layout']}: "
                f"{', '.join(row['changed_layers'])}"
            )
    print("Reference-render-only differences:", report["reference_render_only_maps"])
    print(f"Report: {args.out.resolve()}")


if __name__ == "__main__":
    main()
