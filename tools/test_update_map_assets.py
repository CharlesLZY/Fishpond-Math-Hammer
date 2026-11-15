from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

import pymupdf
from PIL import Image

import update_map_assets as pipeline


class UpdatePipelineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixtures = tempfile.TemporaryDirectory(prefix="map-pipeline-fixtures-")
        cls.images = {}
        for size, suffix in (
            ((1420, 1938), ".png"), ((2481, 3508), ".png"),
            ((880, 1200), ".webp"), ((1408, 1920), ".webp"),
        ):
            path = Path(cls.fixtures.name) / f"{size[0]}{suffix}"
            Image.new("RGB", size, "#ded9ce").save(path)
            cls.images[(size, suffix)] = path

    @classmethod
    def tearDownClass(cls):
        cls.fixtures.cleanup()

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="map-pipeline-test-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.run = self.root / "candidate"
        self.rows = [
            {
                "map": f"map_{number:02d}.png",
                "page": number,
                "layout": layout,
                "left_force_disposition": "Take And Hold",
                "left_mission": "Battlefield Dominance",
                "right_force_disposition": "Take And Hold",
                "right_mission": "Battlefield Dominance",
            }
            for number, layout in ((1, "A"), (2, "B"))
        ]
        for row in self.rows:
            for relative, size in pipeline.map_files(Path(row["map"]).stem).items():
                path = self.root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(self.images[(size, path.suffix)], path)
        pipeline.write_json(self.root / pipeline.MANIFEST, self.rows)
        pipeline.atomic_write(self.root / pipeline.CSV_MANIFEST, pipeline.csv_bytes(self.rows))
        pipeline.atomic_write(
            self.root / pipeline.CONFIG,
            b"const MAP_11E_ASSET_REVISION = '20261018'\n",
        )
        self.old = self.root / "old.pdf"
        self.new = self.root / "incoming.pdf"
        for path, title in ((self.old, "old"), (self.new, "new")):
            with pymupdf.open() as doc:
                doc.new_page()
                doc.new_page()
                doc.set_metadata({"title": title})
                doc.save(path)
        self.new_pages = {pipeline.matchup_key(row): row["page"] for row in self.rows}
        self.index_patch = patch(
            "update_map_assets.index_layout_pages",
            side_effect=lambda doc: (
                self.new_pages if Path(doc.name).stem == pipeline.sha256(self.new)
                else {pipeline.matchup_key(row): row["page"] for row in self.rows}
            ),
        )
        self.index_patch.start()
        self.addCleanup(self.index_patch.stop)
        self.checks = {
            "source_terrain_images": 46, "terrain_images": 46,
            "terrain_forms": 16, "added_components": 0, "symmetric_pairs": 23,
            "deployment_boundaries": 2, "objective_tokens": 5,
        }
        layers = patch("update_map_assets.prepare_map_layers", return_value=(self.checks,))
        layers.start()
        self.addCleanup(layers.stop)
        self.quiet = redirect_stdout(io.StringIO())
        self.quiet.__enter__()
        self.addCleanup(self.quiet.__exit__, None, None, None)
        pipeline.initialize(self.root, self.old, accept_existing=True)
        self.initial = pipeline.read_json(self.root / pipeline.CURRENT)
        self.initial_state_hash = pipeline.sha256(self.root / pipeline.CURRENT)

    def make_plan(self, clean=True, references=True, reordered=False):
        report = {
            "changed_maps": ["map_02"] if clean else [],
            "reference_maps_to_update": ["map_02"] if references else [],
            "reference_render_only_maps": [],
            "maps": [
                {
                    **row, "old_page": row["page"],
                    "new_page": 3 - row["page"] if reordered else row["page"],
                    "changed_layers": ["terrain"] if clean and row["map"] == "map_02.png" else [],
                    "annotations_changed": references and not clean,
                }
                for row in self.rows
            ],
        }
        if reordered:
            self.new_pages = {
                pipeline.matchup_key(row): 3 - row["page"] for row in self.rows
            }

        def reference_images(page, board_path, full_path):
            for path, size in ((board_path, (1420, 1938)), (full_path, (2481, 3508))):
                path.parent.mkdir(parents=True, exist_ok=True)
                Image.new("RGB", size, "#ccddbb").save(path)

        def render(pdf, number, output, size, include, *, validation):
            output.parent.mkdir(parents=True, exist_ok=True)
            Image.new("RGB", size, "#bbccee").save(output)
            validation.update(self.checks)
            return 46, None

        with (
            patch("update_map_assets.compare_revisions", return_value=report),
            patch("update_map_assets.render_references", side_effect=reference_images),
            patch("update_map_assets.rebuild_map", side_effect=render),
        ):
            pipeline.prepare(self.root, self.new, self.run)
        return pipeline.read_json(self.run / "plan.json")

    def assert_live_unchanged(self):
        pipeline.check_hashes(self.root, self.initial["files"])
        self.assertEqual(pipeline.sha256(self.root / pipeline.CURRENT), self.initial_state_hash)
        self.assertFalse((self.root / pipeline.STATE_DIR / "update.lock").exists())

    def test_init_requires_explicit_adoption_and_never_overwrites_a_baseline(self):
        with self.assertRaisesRegex(ValueError, "accept-existing"):
            pipeline.initialize(self.root, self.new)
        with self.assertRaisesRegex(RuntimeError, "baseline already exists"):
            pipeline.initialize(self.root, self.new, accept_existing=True)
        pipeline.initialize(self.root, self.old, accept_existing=True)
        self.assert_live_unchanged()

    def test_exact_same_pdf_is_a_noop(self):
        self.assertIsNone(pipeline.prepare(self.root, self.old, self.run))
        self.assertFalse(self.run.exists())
        self.assert_live_unchanged()

    def test_prepare_is_read_only_and_stages_only_the_changed_layout(self):
        plan = self.make_plan()
        expected = {str(path) for path in pipeline.map_files("map_02")}
        expected.add(str(pipeline.CONFIG))
        self.assertEqual(set(plan["updates"]), expected)
        self.assertEqual(len(plan["previews"]), 1)
        self.assertEqual(set(plan["checks"]), {"map_01", "map_02"})
        self.assert_live_unchanged()

    def test_apply_requires_visual_review(self):
        self.make_plan()
        with self.assertRaisesRegex(ValueError, "reviewed"):
            pipeline.apply(self.root, self.run)
        self.assert_live_unchanged()

    def test_apply_updates_both_variants_and_is_idempotent(self):
        plan = self.make_plan()
        state = pipeline.apply(self.root, self.run, reviewed=True)
        self.assertEqual(state["source"]["sha256"], pipeline.sha256(self.new))
        self.assertEqual(state["cache_revision"], pipeline.sha256(self.new)[:12])
        self.assertEqual(
            pipeline.cache_revision((self.root / pipeline.CONFIG).read_text()),
            state["cache_revision"],
        )
        for relative, digest in self.initial["files"].items():
            expected = plan["updates"].get(relative, digest)
            self.assertEqual(pipeline.sha256(self.root / relative), expected)
        applied_hash = pipeline.sha256(self.root / pipeline.CURRENT)
        pipeline.apply(self.root, self.run, reviewed=True)
        self.assertEqual(pipeline.sha256(self.root / pipeline.CURRENT), applied_hash)

    def test_annotations_only_update_does_not_rewrite_clean_maps(self):
        plan = self.make_plan(clean=False)
        self.assertEqual(len(plan["updates"]), 4)
        self.assertNotIn(str(pipeline.WEB / "map_02.webp"), plan["updates"])
        self.assertNotIn(str(pipeline.ASSETS / "clean" / "map_02_clean.png"), plan["updates"])
        pipeline.apply(self.root, self.run, reviewed=True)

    def test_page_reordering_updates_manifests_without_rewriting_images(self):
        plan = self.make_plan(clean=False, references=False, reordered=True)
        self.assertEqual(set(plan["updates"]), {str(pipeline.MANIFEST), str(pipeline.CSV_MANIFEST)})
        pipeline.apply(self.root, self.run)
        self.assertEqual(
            [row["page"] for row in pipeline.read_rows(self.root)], [2, 1]
        )
        for relative, digest in self.initial["files"].items():
            if relative not in plan["updates"]:
                self.assertEqual(pipeline.sha256(self.root / relative), digest)

    def test_render_only_pdf_change_advances_baseline_without_rewriting_assets(self):
        plan = self.make_plan(clean=False, references=False)
        self.assertEqual(plan["updates"], {})
        state = pipeline.apply(self.root, self.run)
        self.assertEqual(state["files"], self.initial["files"])
        self.assertEqual(state["source"]["sha256"], pipeline.sha256(self.new))
        self.assertIsNone(pipeline.prepare(self.root, self.new))

    def test_live_edits_after_prepare_are_not_overwritten(self):
        self.make_plan()
        path = self.root / pipeline.CONFIG
        path.write_text("user edited config", encoding="utf-8")
        with self.assertRaisesRegex(RuntimeError, "Assets differ"):
            pipeline.apply(self.root, self.run, reviewed=True)
        self.assertEqual(path.read_text(), "user edited config")
        self.assertEqual(pipeline.sha256(self.root / pipeline.CURRENT), self.initial_state_hash)

    def test_tampered_staging_is_rejected(self):
        plan = self.make_plan()
        first = next(iter(plan["updates"]))
        (self.run / "staged" / first).write_bytes(b"corrupted")
        with self.assertRaisesRegex(RuntimeError, "File changed"):
            pipeline.apply(self.root, self.run, reviewed=True)
        self.assert_live_unchanged()

    def test_changed_generator_requires_a_fresh_run(self):
        self.make_plan()
        with patch("update_map_assets.generator_fingerprint", return_value={}):
            with self.assertRaisesRegex(RuntimeError, "Generator or dependencies changed"):
                pipeline.apply(self.root, self.run, reviewed=True)
        self.assert_live_unchanged()

    def test_failed_write_rolls_back_prior_writes(self):
        plan = self.make_plan()
        failing = self.root / list(plan["updates"])[1]
        original_write = pipeline.atomic_write
        failed = False

        def fail_once(path, data):
            nonlocal failed
            if path == failing and not failed:
                failed = True
                raise PermissionError("simulated file lock")
            original_write(path, data)

        with patch("update_map_assets.atomic_write", side_effect=fail_once):
            with self.assertRaisesRegex(RuntimeError, "All writes rolled back"):
                pipeline.apply(self.root, self.run, reviewed=True)
        self.assertTrue(failed)
        self.assert_live_unchanged()
        pipeline.apply(self.root, self.run, reviewed=True)

    def test_archive_survives_incoming_file_overwrite(self):
        self.make_plan()
        self.new.write_bytes(b"later download replaced the input filename")
        with patch(
            "update_map_assets.index_layout_pages",
            return_value={pipeline.matchup_key(row): row["page"] for row in self.rows},
        ):
            pipeline.apply(self.root, self.run, reviewed=True)
            pipeline.verify_current(self.root)

    def test_missing_staged_variant_is_rejected(self):
        plan = self.make_plan()
        del plan["updates"][str(pipeline.WEB / "map_02_ref.webp")]
        pipeline.write_json(self.run / "plan.json", plan)
        with self.assertRaisesRegex(ValueError, "file set"):
            pipeline.apply(self.root, self.run, reviewed=True)
        self.assert_live_unchanged()

    def test_stale_baseline_is_rejected(self):
        self.make_plan()
        modified = {**self.initial, "last_run": "different-release"}
        pipeline.write_json(self.root / pipeline.CURRENT, modified)
        with self.assertRaisesRegex(RuntimeError, "Baseline advanced"):
            pipeline.apply(self.root, self.run, reviewed=True)
        pipeline.check_hashes(self.root, self.initial["files"])

    def test_path_escape_is_rejected(self):
        for relative in (Path("..") / "outside.png", self.root.parent, Path(".")):
            with self.subTest(relative=relative):
                with self.assertRaisesRegex(ValueError, "escapes"):
                    pipeline.safe_path(self.root, relative)
        self.assert_live_unchanged()

    def test_unknown_matchup_aborts_without_publishing(self):
        with patch("update_map_assets.compare_revisions", side_effect=ValueError("unknown matchup")):
            with self.assertRaisesRegex(ValueError, "unknown matchup"):
                pipeline.prepare(self.root, self.new, self.run)
        self.assertFalse((self.run / "plan.json").exists())
        self.assert_live_unchanged()

    def test_config_revision_replacement_is_strict(self):
        config = "const MAP_11E_ASSET_REVISION = '20261018'\n"
        updated = pipeline.version_config(config, "abcdef123456")
        self.assertEqual(pipeline.cache_revision(updated), "abcdef123456")
        with self.assertRaises(ValueError):
            pipeline.version_config(config * 2, "abcdef123456")
        with self.assertRaises(ValueError):
            pipeline.version_config(config, "bad'revision")


if __name__ == "__main__":
    unittest.main()
