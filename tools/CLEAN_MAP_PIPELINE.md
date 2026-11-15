# 11e Clean Map Pipeline

This pipeline rebuilds the official 11e battleplan maps from selected PDF
layers. It does not erase pixels from the rendered map or use image inpainting.

## Output

Each clean map keeps:

- the coordinate grid and center axes;
- all terrain bases and terrain artwork;
- attacker and defender deployment boundary lines, without area fills;
- the territory dividing line when it does not already coincide with a center
  axis in the grid;
- all objective tokens required by that mission.

It removes:

- deployment-zone area colors and large watermarks;
- territory logos and triangles;
- measurements, dimension labels, and guide lines;
- terrain labels, visibility icons, and other setup annotations.

Outputs are written to `WH40k-11e-terrain-layout/clean/` as
`map_XX_clean.png`. They retain the 1420x1938 RGB dimensions of the extracted
source maps.

## Requirements

- Python 3.12 or newer
- PyMuPDF (`pymupdf`)
- Pillow (`PIL`)
- NumPy and SciPy 1.9 or newer (terrain pairing)
- `warhammer_40,000_event_companion-latest.pdf` in the workspace root
- `WH40k-11e-terrain-layout/matchups.json`

Install the Python packages if needed:

```powershell
python -m pip install -r tools\map_pipeline_requirements.txt
```

The requirements file pins the versions used to verify this pipeline. Try the
existing environment before installing anything. Changing the generator or its
dependency versions after preparing a run invalidates that run.

## Recurring Updates (Recommended)

The entry point is `tools\update_map_assets.py`. The
[AI skill](../fishpond-mathhammer/.github/skills/update-11e-maps/SKILL.md)
contains the handoff procedure and the required visual checks.

All commands below run from the `Warhammer` workspace root. No command commits,
pushes, or deploys automatically.

### Establish the baseline once

For an already verified release:

```powershell
python tools\update_map_assets.py init `
  --pdf "warhammer_40,000_event_companion-latest.pdf" --accept-existing
```

This records all 225 current map-image hashes plus the two manifests and app
map configuration in `out\map-pipeline\current.json`. It also preserves an
immutable, SHA-256-addressed copy of the PDF under `out\map-pipeline\sources`.
`init` validates the existing dimensions and source geometry, but adoption is
an explicit assertion that the existing images belong to that known release.
It refuses to replace an existing baseline with a different PDF.

The current workspace is initialized from the verified 2026-10-18 release.
Do not re-run `init` after downloading a new PDF; use `prepare`.

### Prepare, review, apply, verify

```powershell
python tools\update_map_assets.py verify
python tools\update_map_assets.py prepare --pdf "next-event-companion.pdf"
```

The command prints a new run directory under `out\map-pipeline\runs`. An
optional `--run-dir` selects a new directory explicitly; an existing directory
is never overwritten. Preparation creates the comparison report, staged images,
checksums, runtime validation results, and `review_*.png` contact sheets.

Open every contact sheet before applying:

```powershell
python tools\update_map_assets.py apply --run "PRINTED-RUN-DIRECTORY" --reviewed
python tools\update_map_assets.py verify
```

- **Prepare is non-destructive:** live images, manifests, cache revision and
  baseline are unchanged. If the exact PDF is already current, it is a no-op.
- **Selective outputs:** terrain/grid/objective/boundary changes update clean
  and reference variants. Annotation-only changes update references only.
  Numeric PDF rendering noise does not rewrite unchanged layouts.
- **Page renumbering:** matchup identities retain stable map IDs; JSON and CSV
  manifests advance to the new PDF page numbers. New/removed matchup identities
  or unrecognized PDF structure fail explicitly and require a focused adaptation.
- **Runtime checks:** every candidate map must preserve the full raw terrain
  instance multiset, then pass complete 180-degree transform-pair checks.
  Board selection, two deployment boundaries, objective presence, dimensions,
  image modes and both WebP variants are checked. Counts are not hard-coded to
  the current 46 terrain instances or five/six objectives.
- **Safe apply:** baseline, archived source, generator, dependency, preview and
  staged-file hashes must still match. Backups are written first, individual
  replacements are atomic, and ordinary write failures roll back completed
  replacements. Unexpected concurrent edits are reported, not overwritten.
  Backups remain available in the run directory.
- **Persistence:** the new source snapshot, asset hashes and cache revision
  become the next baseline only after successful application. Reapplying the
  same run is idempotent. PDF filenames can be reused without losing the previous
  source snapshot.

Run the tests after generator changes:

```powershell
python -m unittest discover -s tools -p "test_*.py" -v
```

Then run the app's targeted map-asset test and production build from
`fishpond-mathhammer`. Commit/push only when explicitly requested. After a
successful deployment, this checks all 90 served WebPs against the local release:

```powershell
python tools\update_map_assets.py verify --live-url "https://DEPLOYED-SITE"
```

Keep `current.json`, `sources`, the tools and the image directories together
when moving the workspace. They are outside the app's Git repository. Old run
directories may be archived after verification, but never delete the current
PDF snapshot or release state to bypass a failed check.

## Compare PDF Revisions First

The following lower-level commands remain useful for diagnostics and historical
comparisons, but do not maintain release state or protect a transaction.
For recurring updates, use the entry point above instead.

The low-level default source is `warhammer_40,000_event_companion-latest.pdf`.
The older `warhammer_40,000_event_companion.pdf` remains an unchanged baseline.
Before updating assets, compare the PDFs by the two Force Dispositions, their
missions, and layout letter, rather than assuming page numbers or image resource
names identify the same layout:

```powershell
python tools\compare_map_revisions.py --out out\map_revision_comparison.json
```

The report compares the grid, complete unsymmetrized terrain, deployment
boundaries, territory divider, objective tokens, and printed annotations
separately. Terrain matching uses decoded artwork, alpha masks, Form bounds, and
placement transforms; coordinate differences below 0.001 PDF point are treated
as numeric rounding. Comparing terrain before symmetry repair also detects
changes made to only one side of the source. Tiny reference-render differences without a
retained-layer or text change are listed separately, not treated as new layouts.

For the current two PDFs, 27 layouts changed. Take And Hold vs Take And Hold
changes both B and C, not A. Reconnaissance vs Reconnaissance changes all three
layouts and increases the objective count from five to six. Priority Assets vs
Priority Assets C also changes a deployment boundary.

Regenerate only `changed_maps` from the report. Re-extract the corresponding
annotated board PNGs and full-page reference PNGs from the latest PDF, then
rebuild both WebP variants for those IDs:

```powershell
python tools\render_clean_maps.py --maps map_02 map_03
python tools\build_11e_map_assets.py --maps map_02 map_03
```

Stage and validate regenerated images before replacing live assets. Preserve
unchanged maps byte-for-byte, including map 01's repaired counterpart. Do not
overwrite either source PDF.

## Render All Maps

From the workspace root:

```powershell
python tools\render_clean_maps.py
```

The manifest maps `map_01` through `map_45` to PDF pages 9 through 53. Existing
files are replaced so a run is deterministic. To retain matching outputs:

```powershell
python tools\render_clean_maps.py --skip-existing
```

Render a subset:

```powershell
python tools\render_clean_maps.py --maps map_01 map_16 map_45
```

Render only the grid and terrain:

```powershell
python tools\render_clean_maps.py --terrain-only
```

Custom paths are supported through `--pdf`, `--manifest`, `--source-dir`, and
`--out-dir`.

Do not use `--skip-existing` for a PDF revision update: it checks dimensions,
not whether the image was generated from the current source.

## Render One PDF Page

The lower-level renderer can be called directly:

```powershell
python tools\render_clean_map.py `
  "warhammer_40,000_event_companion-latest.pdf" `
  --page 9 `
  --reference "WH40k-11e-terrain-layout\map_01.png" `
  --include-battleplan `
  --out "WH40k-11e-terrain-layout\clean\map_01_clean.png"
```

## Layer Selection

1. The largest in-page raster image is the coordinate-grid board.
2. Raster-backed PDF Form XObjects are replayed as terrain bases. Their child
   image layers provide the wall and obstacle artwork.
3. The largest red and blue vector regions identify deployment zones. Only
   their interior edges are replayed, including rectangular, stepped, diagonal,
   and Bezier boundaries.
4. A long dashed vector path identifies a non-axis-aligned territory divider.
   Axis-aligned dividers already exist in the grid base.
5. Objective tokens are identified by a white circular or diamond outer shape
   containing the complex castle or skull glyph. This excludes the simpler eye,
   sword, shield, and triangle symbols.
6. Map 01's missing side component is restored from its rotated counterpart.
   Its matchup identity and decoded artwork identify the known repair, so
   renumbered pages and image resource names do not trigger an incorrect patch.
7. Whole terrain layers are paired by visible bounds, type, and image resource.
   Minimum-cost matching keeps every layer in exactly one pair. Each pair uses
   its lower (or, on a tie, rightmost) member and its 180-degree rotation about
   the board center. This also corrects small placement differences in the PDF.
   Original PDFs, reference images, deployment boundaries, and objectives are
   not symmetrized.
8. Layers are composited in this order: board, boundaries, terrain, objectives.

## Validation

The batch command verifies every output is RGB and exactly matches its source
dimensions. The selectors were checked across all 45 pages: each page contains
16 terrain Forms, two deployment boundaries, zero or one additional territory
divider, and the mission-specific objective count.

Run regression checks against both PDF revisions:

```powershell
python -m unittest discover -s tools -p test_render_clean_map.py -v
```

The historical tests use the archived PDF revisions (with matching SHA-256
hashes), not arbitrary future contents of a `latest.pdf` filename. These verify
full source-layer coverage (including clipped terrain and image
names above `Im29`), map 01's missing-component repair, exact 180-degree
transform pairs on every map, the revised objectives, and the complete
matchup/layout change list.

`tools/clean_map.py` is an older image-processing experiment. Use
`render_clean_maps.py` for the reproducible PDF-layer pipeline.