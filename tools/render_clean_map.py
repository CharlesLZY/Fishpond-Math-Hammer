"""Rebuild a battleplan map from selected image and vector layers.

The official PDF keeps the board background and terrain as raster image objects,
while deployment zones, measurements, labels, and mission markers are separate
vector/text content. The optional battleplan overlay restores only deployment
boundaries, the territory dividing line, and objective tokens.

Example:
  python tools/render_clean_map.py warhammer_40,000_event_companion.pdf \
      --page 9 --reference WH40k-11e-terrain-layout/map_01.png \
      --include-battleplan --out WH40k-11e-terrain-layout/map_01_clean.png
"""

import argparse
from collections import Counter
import re
from pathlib import Path

import numpy as np
import pymupdf
from PIL import Image
from scipy.optimize import Bounds, LinearConstraint, milp

from extract_matchups import parse_page


RED = (0.6179598569869995, 0.03996337950229645, 0.05568017065525055)
BLUE = (0.0, 0.2406042516231537, 0.40836194157600403)
TEAL = (0.0, 0.45178911089897156, 0.3776302635669708)
LIGHT_TEAL = (0.1283436268568039, 0.5709162950515747, 0.5179675221443176)
LIGHT_RED = (0.686854362487793, 0.2533150315284729, 0.17112992703914642)
LIGHT_BLUE = (0.15043869614601135, 0.3946440815925598, 0.5536278486251831)
WHITE = (1.0, 1.0, 1.0)
SYMBOL_COLORS = (RED, BLUE, TEAL, LIGHT_TEAL, LIGHT_RED, LIGHT_BLUE, WHITE)


def find_board(images, page_rect):
    candidates = []
    for index, info in enumerate(images):
        rect = pymupdf.Rect(info["bbox"])
        if not page_rect.contains(rect):
            continue
        candidates.append((rect.get_area(), index, info))
    if not candidates:
        raise RuntimeError("No battlefield board image found on the page")
    _, index, info = max(candidates)
    return index, info, pymupdf.Rect(info["bbox"])


def graphics_groups(content):
    groups = []
    current = []
    depth = 0
    for line in content.splitlines(keepends=True):
        stripped = line.strip()
        operator = stripped.split(maxsplit=1)[0] if stripped else b""
        if operator == b"q":
            if depth == 0:
                current = []
            depth += 1
        if depth:
            current.append(line)
        if operator == b"Q" and depth:
            depth -= 1
            if depth == 0:
                groups.append(b"".join(current))
                current = []
    return groups


def find_terrain_forms(doc, page):
    terrain_forms = set()
    for xref, name, parent, bbox in page.get_xobjects():
        if parent or pymupdf.Rect(bbox).get_area() >= page.rect.get_area() * 0.25:
            continue
        if re.search(rb"/Im\d*\s+Do\b", doc.xref_stream(xref)):
            terrain_forms.add(name)
    return terrain_forms


def find_terrain_images(page):
    """Select masked page images placed inside the board, excluding header artwork."""
    placements = page.get_image_info(xrefs=True)
    _, _, board_rect = find_board(placements, page.rect)
    board_xrefs = {
        info["xref"] for info in placements if board_rect.contains(info["bbox"])
    }
    return {
        image[7]
        for image in page.get_images(full=True)
        if image[9] == 0 and image[1] and image[0] in board_xrefs
    }


def clean_content_stream(
    content, terrain_forms, *, terrain_images=(), include_board=True, include_terrain=True
):
    kept_groups = []
    terrain_calls = 0
    for group in graphics_groups(content):
        names = re.findall(rb"/(Fm\d+|Im\d+)\s+Do\b", group)
        keep = False
        for raw_name in names:
            name = raw_name.decode("ascii")
            if include_board and name == "Im0":
                keep = True
            elif include_terrain and (name in terrain_forms or name in terrain_images):
                keep = True
                terrain_calls += 1
        if keep:
            kept_groups.append(group)
    return b"\n".join(kept_groups), terrain_calls


def rotate_content_180(content, page, board_rect):
    center = pymupdf.Point(
        (board_rect.x0 + board_rect.x1) / 2,
        (board_rect.y0 + board_rect.y1) / 2,
    ) * ~page.transformation_matrix
    transform = f"q\n-1 0 0 -1 {2 * center.x:.9f} {2 * center.y:.9f} cm\n"
    return transform.encode("ascii") + content + b"\nQ"


def repair_missing_terrain(page, content, board_rect):
    """Repair only the known missing component, independent of page/resource numbering."""
    if len(graphics_groups(content)) % 2 == 0:
        return content, 0
    layout, cards = parse_page(page)
    if layout != "A" or any(
        cards[side] != {
            "force_disposition": "Take And Hold",
            "mission": "Battlefield Dominance",
        }
        for side in ("left", "right")
    ):
        return content, 0
    component_xrefs = {
        info["xref"] for info in page.get_image_info(xrefs=True)
        if info["digest"].hex() == "a3271c8dd8484ad8ded5e4c010da08df"
    }
    names = {
        image[7] for image in page.get_images(full=True)
        if image[9] == 0 and image[0] in component_xrefs
    }
    component, count = clean_content_stream(
        content, set(), terrain_images=names, include_board=False
    )
    if count == 2:
        return content, 0
    if count != 1:
        raise RuntimeError("Unrecognized missing map 01 component; inspect the source PDF")
    return content + b"\n" + rotate_content_180(component, page, board_rect), 1


def set_content(doc, content_xrefs, content):
    if not content_xrefs:
        raise RuntimeError("The map page has no content stream")
    doc.update_stream(content_xrefs[0], content)
    for xref in content_xrefs[1:]:
        doc.update_stream(xref, b"")


def render_content(doc, page, content_xrefs, content, board_rect, output_size, alpha):
    set_content(doc, content_xrefs, content)
    scale_x = output_size[0] / board_rect.width
    scale_y = output_size[1] / board_rect.height
    pixmap = page.get_pixmap(
        matrix=pymupdf.Matrix(scale_x, scale_y),
        clip=board_rect,
        alpha=alpha,
        annots=False,
    )
    mode = "RGBA" if alpha else "RGB"
    image = Image.frombytes(mode, (pixmap.width, pixmap.height), pixmap.samples)
    if image.size != output_size:
        image = image.resize(output_size, Image.Resampling.LANCZOS)
    return image


def symmetrize_terrain(doc, page, content_xrefs, content, board_rect):
    """Pair whole terrain layers by visible bounds measured at 10 pixels per inch."""
    probe_size = (440, 600)
    image_xrefs = {
        image[7]: image[0]
        for image in page.get_images(full=True)
        if image[9] == 0
    }
    layers = []
    for group in graphics_groups(content):
        names = re.findall(rb"/(Fm\d+|Im\d+)\s+Do\b", group)
        if len(names) != 1:
            raise RuntimeError("Expected one PDF object per terrain layer")
        name = names[0].decode("ascii")
        image = render_content(
            doc, page, content_xrefs, group, board_rect, probe_size, True
        )
        bounds = image.getchannel("A").getbbox()
        if bounds is None:
            raise RuntimeError(f"Terrain layer {name} is not visible on the board")
        layers.append((group, name.startswith("Fm"), image_xrefs.get(name), bounds))

    edges = []
    costs = []
    for left_index, left in enumerate(layers):
        left_bounds = left[3]
        rotated = (
            probe_size[0] - left_bounds[2],
            probe_size[1] - left_bounds[3],
            probe_size[0] - left_bounds[0],
            probe_size[1] - left_bounds[1],
        )
        for right_index in range(left_index + 1, len(layers)):
            right = layers[right_index]
            if left[1] != right[1]:
                continue
            gap = max(abs(actual - target) for actual, target in zip(right[3], rotated)) / 10
            if gap > 2:
                continue
            edges.append((left_index, right_index))
            costs.append(gap + (2 if left[2] != right[2] else 0))

    if not edges or len(layers) % 2:
        raise RuntimeError("Terrain layers cannot be paired around the board center")
    incidence = np.zeros((len(layers), len(edges)))
    for edge_index, (left_index, right_index) in enumerate(edges):
        incidence[left_index, edge_index] = 1
        incidence[right_index, edge_index] = 1
    result = milp(
        np.asarray(costs),
        integrality=np.ones(len(edges)),
        bounds=Bounds(0, 1),
        constraints=LinearConstraint(incidence, 1, 1),
        options={"time_limit": 5},
    )
    if not result.success:
        raise RuntimeError(f"Cannot find complete terrain pairs: {result.message}")

    pairs = [pair for pair, selected in zip(edges, result.x) if selected > 0.5]
    pairs.sort(key=lambda pair: (not layers[pair[0]][1], pair[0]))
    groups = []
    for pair in pairs:
        chosen = max(
            pair,
            key=lambda index: (
                layers[index][3][1] + layers[index][3][3],
                layers[index][3][0] + layers[index][3][2],
            ),
        )
        group = layers[chosen][0]
        groups.extend((group, rotate_content_180(group, page, board_rect)))
    return b"\n".join(groups)


def replay_path(page, path):
    shape = page.new_shape()
    for item in path["items"]:
        operator = item[0]
        if operator == "l":
            shape.draw_line(item[1], item[2])
        elif operator == "c":
            shape.draw_bezier(item[1], item[2], item[3], item[4])
        elif operator == "re":
            shape.draw_rect(item[1])
        elif operator == "qu":
            shape.draw_quad(item[1])
        else:
            raise RuntimeError(f"Unsupported PDF drawing operator: {operator}")

    line_caps = path.get("lineCap") or (0,)
    if isinstance(line_caps, int):
        line_caps = (line_caps,)
    shape.finish(
        width=path.get("width") or 1,
        color=path.get("color"),
        fill=path.get("fill"),
        lineCap=max(line_caps),
        lineJoin=path.get("lineJoin") or 0,
        dashes=path.get("dashes"),
        even_odd=path.get("even_odd", False),
        closePath=path.get("closePath", False),
        stroke_opacity=path.get("stroke_opacity") or 1,
        fill_opacity=path.get("fill_opacity") or 1,
    )
    shape.commit()


def render_drawings(drawings, page_rect, board_rect, output_size):
    overlay_doc = pymupdf.open()
    overlay_page = overlay_doc.new_page(width=page_rect.width, height=page_rect.height)
    for path in drawings:
        replay_path(overlay_page, path)

    scale_x = output_size[0] / board_rect.width
    scale_y = output_size[1] / board_rect.height
    pixmap = overlay_page.get_pixmap(
        matrix=pymupdf.Matrix(scale_x, scale_y), clip=board_rect, alpha=True
    )
    image = Image.frombytes("RGBA", (pixmap.width, pixmap.height), pixmap.samples)
    if image.size != output_size:
        image = image.resize(output_size, Image.Resampling.LANCZOS)
    return image


def color_matches(color, expected, tolerance=0.025):
    return color is not None and all(
        abs(actual - target) <= tolerance
        for actual, target in zip(color, expected)
    )


def path_color(path):
    return path.get("fill") or path.get("color")


def deployment_boundary(zone, board_rect, edge_tolerance=3):
    def on_board_edge(points):
        return any(
            all(abs(getattr(point, axis) - edge) <= edge_tolerance for point in points)
            for axis, edge in (
                ("x", board_rect.x0),
                ("x", board_rect.x1),
                ("y", board_rect.y0),
                ("y", board_rect.y1),
            )
        )

    items = []
    for item in zone["items"]:
        operator = item[0]
        if operator == "re":
            rect = item[1]
            corners = (
                pymupdf.Point(rect.x0, rect.y0),
                pymupdf.Point(rect.x1, rect.y0),
                pymupdf.Point(rect.x1, rect.y1),
                pymupdf.Point(rect.x0, rect.y1),
            )
            segments = zip(corners, corners[1:] + corners[:1])
            items.extend(
                ("l", start, end)
                for start, end in segments
                if not on_board_edge((start, end))
            )
        elif operator in ("l", "c"):
            if not on_board_edge(item[1:]):
                items.append(item)
        elif operator == "qu":
            items.append(item)

    return {
        "items": items,
        "width": 1.2,
        "color": zone["fill"],
        "fill": None,
        "lineCap": (0, 0, 0),
        "lineJoin": 0,
        "dashes": "[] 0",
        "closePath": False,
        "stroke_opacity": 1,
    }


def select_battleplan_drawings(drawings, board_rect):
    zone_candidates = [
        path
        for path in drawings
        if (color_matches(path.get("fill"), RED) or color_matches(path.get("fill"), BLUE))
        and path["rect"].get_area() > board_rect.get_area() * 0.03
    ]
    zones = []
    for color in (RED, BLUE):
        matches = [
            path for path in zone_candidates if color_matches(path.get("fill"), color)
        ]
        if matches:
            zones.append(max(matches, key=lambda path: path["rect"].get_area()))

    def relative_span(path):
        rect = path["rect"]
        return max(rect.width / board_rect.width, rect.height / board_rect.height)

    dashed = [
        path
        for path in drawings
        if path.get("color") is not None
        and path.get("dashes") not in (None, "[] 0")
        and relative_span(path) > 0.8
        and (path["rect"] & board_rect).get_area()
    ]
    territory_boundary = []
    if dashed:
        boundary = max(dashed, key=relative_span)
        territory_boundary.append(boundary)
        endpoint_seq = boundary["seqno"] + 1
        territory_boundary.extend(
            path
            for path in drawings
            if path["seqno"] == endpoint_seq
            and relative_span(path) > 0.8
        )

    candidates = []
    for path in drawings:
        rect = path["rect"]
        color = path_color(path)
        if not any(color_matches(color, expected) for expected in SYMBOL_COLORS):
            continue
        if max(rect.width, rect.height) > 45:
            continue
        if (rect & board_rect).get_area() < rect.get_area() * 0.98:
            continue
        candidates.append(path)

    anchor_paths = [
        path
        for path in candidates
        if color_matches(path.get("fill"), WHITE)
        and min(path["rect"].width, path["rect"].height) >= 15
        and max(path["rect"].width, path["rect"].height)
        / min(path["rect"].width, path["rect"].height)
        <= 1.1
    ]
    objective_anchors = []
    for anchor_path in anchor_paths:
        anchor = pymupdf.Rect(anchor_path["rect"])
        expanded = pymupdf.Rect(
            anchor.x0 - 1, anchor.y0 - 1, anchor.x1 + 1, anchor.y1 + 1
        )
        has_objective_glyph = any(
            anchor_path["seqno"] < path["seqno"] <= anchor_path["seqno"] + 3
            and color_matches(path.get("fill"), WHITE)
            and len(path["items"]) >= 25
            and expanded.contains(path["rect"])
            for path in candidates
        )
        if has_objective_glyph:
            objective_anchors.append(anchor)

    objectives = []
    for path in candidates:
        rect = pymupdf.Rect(path["rect"])
        if any(
            pymupdf.Rect(
                anchor.x0 - 1,
                anchor.y0 - 1,
                anchor.x1 + 1,
                anchor.y1 + 1,
            ).contains(rect)
            for anchor in objective_anchors
        ):
            objectives.append(path)

    boundaries = [deployment_boundary(zone, board_rect) for zone in zones]
    return boundaries, territory_boundary, objectives


def objective_token_count(objectives):
    return sum(
        color_matches(path.get("fill"), WHITE)
        and min(path["rect"].width, path["rect"].height) >= 15
        and len(path["items"]) < 25
        for path in objectives
    )


def prepare_map_layers(doc, page):
    """Select, repair and validate every terrain instance before rendering any output."""
    images = page.get_image_info(xrefs=True)
    _, board_image, board_rect = find_board(images, page.rect)
    drawings = select_battleplan_drawings(page.get_drawings(), board_rect)
    content_xrefs = page.get_contents()
    original_content = b"\n".join(doc.xref_stream(xref) for xref in content_xrefs)
    terrain_forms = find_terrain_forms(doc, page)
    terrain_images = find_terrain_images(page)
    board_content, _ = clean_content_stream(
        original_content, terrain_forms, include_terrain=False
    )
    terrain_content, terrain_calls = clean_content_stream(
        original_content,
        terrain_forms,
        terrain_images=terrain_images,
        include_board=False,
    )
    repaired_terrain, added_terrain = repair_missing_terrain(
        page, terrain_content, board_rect
    )

    def placement_key(info):
        return info["xref"], tuple(round(value, 4) for value in info["transform"])

    expected = Counter(
        placement_key(info) for info in images
        if pymupdf.Rect(info["bbox"]).intersects(board_rect)
        and pymupdf.Rect(info["bbox"]).get_area() < board_rect.get_area()
        and info["xref"] != board_image["xref"]
    )
    set_content(doc, content_xrefs, board_content)
    actual_board = doc[page.number].get_image_info(xrefs=True)
    if [placement_key(info) for info in actual_board] != [placement_key(board_image)]:
        raise RuntimeError(f"Page {page.number + 1}: selected board layer is incorrect")
    set_content(doc, content_xrefs, terrain_content)
    actual = Counter(
        placement_key(info) for info in doc[page.number].get_image_info(xrefs=True)
    )
    if not expected or actual != expected:
        raise RuntimeError(
            f"Page {page.number + 1}: missing terrain {expected - actual}; "
            f"unexpected terrain {actual - expected}"
        )
    terrain_content = symmetrize_terrain(
        doc, page, content_xrefs, repaired_terrain, board_rect
    )
    set_content(doc, content_xrefs, terrain_content)
    placements = doc[page.number].get_image_info(xrefs=True)
    if len(placements) != sum(expected.values()) + added_terrain or len(placements) % 2:
        raise RuntimeError(f"Page {page.number + 1}: terrain count changed during pairing")
    rotation = pymupdf.Matrix(
        -1, 0, 0, -1, board_rect.x0 + board_rect.x1, board_rect.y0 + board_rect.y1
    )
    for original, counterpart in zip(placements[::2], placements[1::2]):
        target = pymupdf.Matrix(*original["transform"]) * rotation
        if original["xref"] != counterpart["xref"] or any(
            abs(actual - expected) > 0.001
            for actual, expected in zip(counterpart["transform"], target)
        ):
            raise RuntimeError(f"Page {page.number + 1}: terrain is not centrally symmetric")
    validation = {
        "source_terrain_images": sum(expected.values()),
        "terrain_images": len(placements),
        "terrain_forms": len(terrain_forms),
        "added_components": added_terrain,
        "symmetric_pairs": len(placements) // 2,
        "deployment_boundaries": len(drawings[0]),
        "objective_tokens": objective_token_count(drawings[2]),
    }
    if validation["deployment_boundaries"] != 2 or not validation["objective_tokens"]:
        raise RuntimeError(f"Page {page.number + 1}: incomplete battleplan overlays")
    return (
        board_rect, content_xrefs, board_content, terrain_content,
        drawings, terrain_calls + added_terrain, validation,
    )


def rebuild_map(
    pdf_path, page_number, output_path, output_size, include_battleplan=False,
    *, validation=None,
):
    with pymupdf.open(pdf_path) as doc:
        page = doc[page_number - 1]
        (
            board_rect, content_xrefs, board_content, terrain_content,
            drawings, terrain_calls, checks,
        ) = prepare_map_layers(doc, page)
        if validation is not None:
            validation.update(checks)
        canvas = render_content(
            doc, page, content_xrefs, board_content, board_rect, output_size, False
        ).convert("RGBA")
        deployment_boundaries, territory_boundary, objectives = drawings
        if include_battleplan:
            canvas.alpha_composite(
                render_drawings(
                    deployment_boundaries + territory_boundary,
                    page.rect, board_rect, output_size,
                )
            )

        terrain = render_content(
            doc, page, content_xrefs, terrain_content, board_rect, output_size, True
        )
        canvas.alpha_composite(terrain)
        if include_battleplan:
            canvas.alpha_composite(
                render_drawings(objectives, page.rect, board_rect, output_size)
            )

        output_path.parent.mkdir(parents=True, exist_ok=True)
        canvas.convert("RGB").save(output_path, optimize=True)
    return terrain_calls, board_rect


def main():
    parser = argparse.ArgumentParser(
        description="Render only the coordinate grid and terrain from a battleplan page"
    )
    parser.add_argument("pdf", type=Path)
    parser.add_argument("--page", type=int, required=True, help="1-based PDF page")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument(
        "--reference",
        type=Path,
        help="match the pixel dimensions of an existing map image",
    )
    parser.add_argument("--width", type=int, default=1420)
    parser.add_argument("--height", type=int, default=1938)
    parser.add_argument(
        "--include-battleplan",
        action="store_true",
        help="include deployment boundaries, territory line, and objective tokens",
    )
    args = parser.parse_args()

    if args.reference:
        with Image.open(args.reference) as reference:
            output_size = reference.size
    else:
        output_size = (args.width, args.height)

    terrain_count, board_rect = rebuild_map(
        args.pdf,
        args.page,
        args.out,
        output_size,
        include_battleplan=args.include_battleplan,
    )
    print(
        f"saved {args.out.resolve()} ({output_size[0]}x{output_size[1]}); "
        f"grid + {terrain_count} terrain layers; board={tuple(board_rect)}"
    )


if __name__ == "__main__":
    main()