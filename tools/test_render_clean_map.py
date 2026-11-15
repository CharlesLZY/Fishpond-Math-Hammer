from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import pymupdf

from render_clean_map import (
    clean_content_stream,
    find_board,
    find_terrain_forms,
    find_terrain_images,
    prepare_map_layers,
    repair_missing_terrain,
    select_battleplan_drawings,
    symmetrize_terrain,
    WHITE,
    color_matches,
)


ROOT = Path(__file__).resolve().parent.parent
ORIGINAL_SHA = "97ae5591be2e58bdb636e97127eac0877f9bf28b29fc607ed4ead4d377fb8f20"
OCTOBER_SHA = "187253a9b6ea377f5e44d1148454bd042b165b03bb5c45c51a5880762bf56dc2"


def frozen_pdf(filename, digest):
    archived = ROOT / "out" / "map-pipeline" / "sources" / f"{digest}.pdf"
    return archived if archived.is_file() else ROOT / filename


PDF_PATH = frozen_pdf("warhammer_40,000_event_companion.pdf", ORIGINAL_SHA)


class TerrainLayerTests(unittest.TestCase):
    pdf_path = PDF_PATH
    pdf_sha256 = ORIGINAL_SHA
    expected_reconnaissance_objectives = 5

    @classmethod
    def setUpClass(cls):
        if not cls.pdf_path.is_file():
            raise unittest.SkipTest(f"The source battleplan PDF is required: {cls.pdf_path}")
        if hashlib.sha256(cls.pdf_path.read_bytes()).hexdigest() != cls.pdf_sha256:
            raise unittest.SkipTest("This historical regression requires its archived PDF revision")

    def test_all_maps_have_symmetric_terrain_layouts(self):
        from compare_map_revisions import index_layout_pages, matchup_key

        manifest = ROOT / "WH40k-11e-terrain-layout" / "matchups.json"
        rows = json.loads(manifest.read_text(encoding="utf-8"))
        with pymupdf.open(self.pdf_path) as doc:
            pages = index_layout_pages(doc)
            for row in rows:
                with self.subTest(map=row["map"]):
                    page = doc[pages[matchup_key(row)] - 1]
                    _, _, board_rect = find_board(
                        page.get_image_info(xrefs=True), page.rect
                    )
                    content_xrefs = page.get_contents()
                    content = b"\n".join(
                        doc.xref_stream(xref) for xref in content_xrefs
                    )
                    terrain, _ = clean_content_stream(
                        content,
                        find_terrain_forms(doc, page),
                        terrain_images=find_terrain_images(page),
                        include_board=False,
                    )
                    terrain, _ = repair_missing_terrain(page, terrain, board_rect)
                    terrain = symmetrize_terrain(
                        doc, page, content_xrefs, terrain, board_rect
                    )
                    doc.update_stream(content_xrefs[0], terrain)
                    page = doc.reload_page(page)
                    placements = page.get_image_info(xrefs=True)
                    self.assertEqual(len(placements), 46)
                    rotation = pymupdf.Matrix(
                        -1, 0, 0, -1,
                        board_rect.x0 + board_rect.x1,
                        board_rect.y0 + board_rect.y1,
                    )
                    for original, counterpart in zip(placements[::2], placements[1::2]):
                        self.assertEqual(original["xref"], counterpart["xref"])
                        expected = pymupdf.Matrix(*original["transform"]) * rotation
                        for actual, target in zip(counterpart["transform"], expected):
                            self.assertAlmostEqual(actual, target, delta=0.001)

    def test_map_01_repairs_missing_component_with_half_turn(self):
        with pymupdf.open(self.pdf_path) as doc:
            page = doc[8]
            source_images = page.get_image_info(xrefs=True)
            _, _, board_rect = find_board(source_images, page.rect)
            component_xref = next(
                image[0]
                for image in page.get_images(full=True)
                if image[7] == "Im10" and image[9] == 0
            )
            original = next(
                info for info in source_images if info["xref"] == component_xref
            )
            content_xrefs = page.get_contents()
            content = b"\n".join(doc.xref_stream(xref) for xref in content_xrefs)
            terrain, _ = clean_content_stream(
                content,
                find_terrain_forms(doc, page),
                terrain_images=find_terrain_images(page),
                include_board=False,
            )
            corrected, added = repair_missing_terrain(page, terrain, board_rect)
            self.assertEqual(added, 1)
            self.assertEqual(
                repair_missing_terrain(page, corrected, board_rect), (corrected, 0)
            )
            doc.update_stream(content_xrefs[0], corrected)
            for xref in content_xrefs[1:]:
                doc.update_stream(xref, b"")
            page = doc.reload_page(page)
            components = [
                info
                for info in page.get_image_info(xrefs=True)
                if info["xref"] == component_xref
            ]
            self.assertEqual(len(components), 2)
            rotation = pymupdf.Matrix(
                -1, 0, 0, -1, board_rect.x0 + board_rect.x1, board_rect.y0 + board_rect.y1
            )
            expected = pymupdf.Matrix(*original["transform"]) * rotation
            for actual, target in zip(components[1]["transform"], expected):
                self.assertAlmostEqual(actual, target, delta=0.001)

    def test_map_01_keeps_unique_building_and_excludes_header_images(self):
        with pymupdf.open(self.pdf_path) as doc:
            names = find_terrain_images(doc[8])
            self.assertIn("Im10", names)
            self.assertNotIn("Im0", names)
            self.assertNotIn("Im30", names)
            self.assertNotIn("Im31", names)

    def test_map_08_keeps_both_matching_buildings(self):
        with pymupdf.open(self.pdf_path) as doc:
            page = doc[15]
            content = b"\n".join(
                doc.xref_stream(xref) for xref in page.get_contents()
            )
            terrain, _ = clean_content_stream(
                content,
                find_terrain_forms(doc, page),
                terrain_images=find_terrain_images(page),
                include_board=False,
            )
            images = {
                image[7]: image[0]
                for image in page.get_images(full=True)
                if image[9] == 0
            }
            self.assertEqual(images["Im28"], images["Im30"])
            names = set(re.findall(rb"/(Im\d+)\s+Do\b", terrain))
            self.assertIn(b"Im28", names)
            self.assertIn(b"Im30", names)
            self.assertNotIn(b"Im0", names)
            self.assertNotIn(b"Im31", names)
            self.assertNotIn(b"Im32", names)

    def test_all_maps_preserve_in_board_image_placements(self):
        from compare_map_revisions import index_layout_pages, matchup_key

        manifest = ROOT / "WH40k-11e-terrain-layout" / "matchups.json"
        rows = json.loads(manifest.read_text(encoding="utf-8"))

        def placement_key(info):
            return info["xref"], tuple(round(value, 4) for value in info["transform"])

        with pymupdf.open(self.pdf_path) as doc:
            pages = index_layout_pages(doc)
            for row in rows:
                with self.subTest(map=row["map"]):
                    page = doc[pages[matchup_key(row)] - 1]
                    source_images = page.get_image_info(xrefs=True)
                    _, board_image, board_rect = find_board(source_images, page.rect)
                    expected = Counter(
                        placement_key(info)
                        for info in source_images
                        if pymupdf.Rect(info["bbox"]).intersects(board_rect)
                        and pymupdf.Rect(info["bbox"]).get_area() < board_rect.get_area()
                        and info["xref"] != board_image["xref"]
                    )
                    content_xrefs = page.get_contents()
                    content = b"\n".join(
                        doc.xref_stream(xref) for xref in content_xrefs
                    )
                    terrain, _ = clean_content_stream(
                        content,
                        find_terrain_forms(doc, page),
                        terrain_images=find_terrain_images(page),
                        include_board=False,
                    )
                    doc.update_stream(content_xrefs[0], terrain)
                    for xref in content_xrefs[1:]:
                        doc.update_stream(xref, b"")
                    page = doc.reload_page(page)
                    actual = Counter(
                        placement_key(info)
                        for info in page.get_image_info(xrefs=True)
                    )
                    self.assertTrue(expected)
                    self.assertFalse(expected - actual, f"Missing: {expected - actual}")
                    self.assertFalse(actual - expected, f"Unexpected: {actual - expected}")

    def test_reconnaissance_mirror_objectives(self):
        expected = self.expected_reconnaissance_objectives
        with pymupdf.open(self.pdf_path) as doc:
            for page_number in (45, 46, 47):
                with self.subTest(page=page_number):
                    page = doc[page_number - 1]
                    _, _, board_rect = find_board(page.get_image_info(), page.rect)
                    boundaries, _, objectives = select_battleplan_drawings(
                        page.get_drawings(), board_rect
                    )
                    anchors = [
                        path for path in objectives
                        if color_matches(path.get("fill"), WHITE)
                        and min(path["rect"].width, path["rect"].height) >= 15
                        and len(path["items"]) < 25
                    ]
                    self.assertEqual(len(boundaries), 2)
                    self.assertEqual(len(anchors), expected)

    def test_known_missing_component_repair_survives_page_reordering(self):
        with pymupdf.open(self.pdf_path) as source, pymupdf.open() as doc:
            doc.new_page()
            doc.insert_pdf(source, from_page=8, to_page=8)
            validation = prepare_map_layers(doc, doc[1])[-1]
            self.assertEqual(validation["added_components"], 1)
            self.assertEqual(validation["terrain_images"], 46)
            self.assertEqual(validation["symmetric_pairs"], 23)

    def test_known_component_is_identified_by_artwork_not_resource_number(self):
        with pymupdf.open(self.pdf_path) as doc:
            page = doc[8]
            _, _, board_rect = find_board(page.get_image_info(), page.rect)
            content = b"\n".join(doc.xref_stream(xref) for xref in page.get_contents())
            terrain, _ = clean_content_stream(
                content, find_terrain_forms(doc, page),
                terrain_images=find_terrain_images(page), include_board=False,
            )
            renamed = [
                image[:7] + ("Im500",) + image[8:] if image[7] == "Im10" else image
                for image in page.get_images(full=True)
            ]
            terrain = re.sub(rb"/Im10\b", b"/Im500", terrain)
            with patch.object(page, "get_images", return_value=renamed):
                repaired, added = repair_missing_terrain(page, terrain, board_rect)
            self.assertEqual(added, 1)
            self.assertEqual(len(re.findall(rb"/Im500\s+Do\b", repaired)), 2)


class LatestTerrainLayerTests(TerrainLayerTests):
    pdf_path = frozen_pdf("warhammer_40,000_event_companion-latest.pdf", OCTOBER_SHA)
    pdf_sha256 = OCTOBER_SHA
    expected_reconnaissance_objectives = 6


class RevisionComparisonTests(unittest.TestCase):
    def test_unknown_layout_letters_are_not_silently_skipped(self):
        from compare_map_revisions import index_layout_pages

        with patch("compare_map_revisions.parse_page", return_value=("D", {})):
            with self.assertRaisesRegex(ValueError, "Unsupported layout"):
                index_layout_pages([SimpleNamespace(number=0)])

    def test_placement_matching_preserves_images_counts_and_real_movement(self):
        from compare_map_revisions import placements_match

        original = [("image-with-mask", (1, 0, 0, 1, 100, 200))]
        rounded = [("image-with-mask", (1, 0, 0, 1, 100.00009, 200))]
        moved = [("image-with-mask", (1, 0, 0, 1, 100.01, 200))]
        replaced = [("different-image-or-mask", (1, 0, 0, 1, 100, 200))]
        self.assertTrue(placements_match(original, rounded))
        self.assertFalse(placements_match(original, moved))
        self.assertFalse(placements_match(original, replaced))
        self.assertFalse(placements_match(original, original * 2))

    def test_detects_changed_layouts_and_ignores_reference_rendering_noise(self):
        from compare_map_revisions import compare_revisions, index_layout_pages, matchup_key

        latest = LatestTerrainLayerTests.pdf_path
        if not PDF_PATH.is_file() or not latest.is_file():
            self.skipTest("Both battleplan PDF revisions are required")
        if (
            hashlib.sha256(PDF_PATH.read_bytes()).hexdigest() != ORIGINAL_SHA
            or hashlib.sha256(latest.read_bytes()).hexdigest() != OCTOBER_SHA
        ):
            self.skipTest("This change-list regression requires the two historical PDFs")
        rows = json.loads(
            (ROOT / "WH40k-11e-terrain-layout" / "matchups.json").read_text(encoding="utf-8")
        )
        with pymupdf.open(PDF_PATH) as doc:
            pages = index_layout_pages(doc)
        rows = [{**row, "page": pages[matchup_key(row)]} for row in rows]
        with tempfile.TemporaryDirectory(prefix="map-revision-test-") as folder:
            manifest = Path(folder) / "matchups.json"
            manifest.write_text(json.dumps(rows), encoding="utf-8")
            report = compare_revisions(PDF_PATH, latest, manifest)
        expected = {
            2, 3, 7, 8, 9, 10, 12, 14, 16, 17, 18, 19, 20, 22, 24, 26,
            31, 32, 34, 35, 36, 37, 38, 39, 41, 44, 45,
        }
        self.assertEqual(len(report["maps"]), 45)
        self.assertEqual(
            set(report["changed_maps"]), {f"map_{number:02d}" for number in expected}
        )
        self.assertEqual(report["changed_maps"], report["reference_maps_to_update"])
        self.assertEqual(report["reference_render_only_maps"], ["map_28", "map_30"])
        self.assertEqual(
            [row["map"] for row in report["maps"] if "deployment" in row["changed_layers"]],
            ["map_45.png"],
        )
        for row in report["maps"]:
            self.assertEqual(row["old_page"], row["new_page"])
            self.assertEqual(row["after"]["terrain_forms"], 16)
            self.assertEqual(row["after"]["deployment_boundaries"], 2)
            self.assertEqual(
                row["after"]["terrain_images"], 45 if row["map"] == "map_01.png" else 46
            )


if __name__ == "__main__":
    unittest.main()