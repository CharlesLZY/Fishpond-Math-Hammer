"""Prepare, review, apply and verify repeatable Event Companion map updates."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import csv
from datetime import datetime, timezone
import hashlib
from importlib import metadata
import io
import json
import os
from pathlib import Path
import re
import tempfile
import urllib.request

import pymupdf
from PIL import Image, ImageDraw

from build_11e_map_assets import (
    BOARD_QUALITY, BOARD_SIZE, CROP, REF_QUALITY, SRC_SIZE, convert,
)
from compare_map_revisions import compare_revisions, index_layout_pages, matchup_key
from render_clean_map import find_board, prepare_map_layers, rebuild_map
from render_clean_maps import ROOT, load_manifest


ASSETS = Path("WH40k-11e-terrain-layout")
APP = Path("fishpond-mathhammer")
WEB = APP / "public" / "battleplans-11e"
MANIFEST = ASSETS / "matchups.json"
CSV_MANIFEST = ASSETS / "matchups.csv"
CONFIG = APP / "src" / "macro-battleplan" / "config" / "battleplans11e.js"
STATE_DIR = Path("out") / "map-pipeline"
CURRENT = STATE_DIR / "current.json"
REVISION_PATTERN = r"(const MAP_11E_ASSET_REVISION = ')[a-z0-9-]+(')"
SCHEMA = 1


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def safe_path(root, relative):
    path = (root / relative).resolve()
    if path == root.resolve() or not path.is_relative_to(root.resolve()):
        raise ValueError(f"Path escapes its workspace: {relative}")
    return path


def atomic_write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        dir=path.parent, prefix=".map-update-", suffix=".tmp", delete=False
    ) as handle:
        temporary = Path(handle.name)
        try:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        except OSError:
            handle.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def json_bytes(value):
    return (json.dumps(value, indent=2) + "\n").encode("utf-8")


def write_json(path, value):
    atomic_write(path, json_bytes(value))


@contextmanager
def update_lock(root):
    path = root / STATE_DIR / "update.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        handle = path.open("x", encoding="ascii")
    except FileExistsError as error:
        raise RuntimeError(
            f"Another update may be running: {path}. "
            "Check the recorded PID before removing a stale lock."
        ) from error
    try:
        with handle:
            handle.write(str(os.getpid()))
        yield
    finally:
        path.unlink()


def read_rows(root):
    rows = load_manifest(root / MANIFEST)
    names = [row["map"] for row in rows]
    if (
        len(set(names)) != len(names)
        or any(not re.fullmatch(r"map_\d{2}\.png", name) for name in names)
        or len({matchup_key(row) for row in rows}) != len(rows)
    ):
        raise ValueError("Map IDs and matchup/layout identities must be unique")
    return rows


def map_files(stem):
    return {
        ASSETS / "clean" / f"{stem}_clean.png": SRC_SIZE,
        ASSETS / f"{stem}.png": SRC_SIZE,
        ASSETS / f"terrain_layout_{stem[-2:]}.png": (2481, 3508),
        WEB / f"{stem}.webp": BOARD_SIZE,
        WEB / f"{stem}_ref.webp": (CROP[2] - CROP[0], CROP[3] - CROP[1]),
    }


def validate_image(path, size):
    with Image.open(path) as image:
        image.load()
        if image.mode != "RGB" or image.size != tuple(size):
            raise RuntimeError(f"Invalid map image: {path}: {image.mode} {image.size}")
        expected_format = "WEBP" if path.suffix == ".webp" else "PNG"
        if image.format != expected_format:
            raise RuntimeError(f"Unexpected image format: {path}: {image.format}")


def asset_inventory(root, rows):
    files = {}
    for row in rows:
        for relative, size in map_files(Path(row["map"]).stem).items():
            path = safe_path(root, relative)
            validate_image(path, size)
            files[str(relative)] = sha256(path)
    for relative in (MANIFEST, CSV_MANIFEST, CONFIG):
        files[str(relative)] = sha256(root / relative)
    return files


def check_hashes(root, files):
    for relative, digest in files.items():
        path = safe_path(root, relative)
        if not path.is_file() or sha256(path) != digest:
            raise RuntimeError(f"File changed or is missing: {path}")


def cache_revision(config):
    matches = re.findall(REVISION_PATTERN, config)
    if len(matches) != 1:
        raise ValueError("Expected exactly one MAP_11E_ASSET_REVISION constant")
    return re.search(r"MAP_11E_ASSET_REVISION = '([^']+)'", config).group(1)


def version_config(config, revision):
    cache_revision(config)
    if not re.fullmatch(r"[a-z0-9-]+", revision):
        raise ValueError("Invalid map asset revision")
    return re.sub(REVISION_PATTERN, lambda match: match[1] + revision + match[2], config)


def generator_fingerprint():
    tools = Path(__file__).resolve().parent
    names = (
        "update_map_assets.py", "render_clean_map.py", "render_clean_maps.py",
        "compare_map_revisions.py", "build_11e_map_assets.py", "extract_matchups.py",
        "map_pipeline_requirements.txt",
    )
    return {
        "files": {name: sha256(tools / name) for name in names},
        "packages": {
            name: metadata.version(name) for name in ("pymupdf", "Pillow", "numpy", "scipy")
        },
    }


def archive_pdf(root, pdf):
    data = pdf.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    relative = STATE_DIR / "sources" / f"{digest}.pdf"
    path = root / relative
    if path.exists():
        if sha256(path) != digest:
            raise RuntimeError(f"Archived PDF was modified: {path}")
    else:
        atomic_write(path, data)
    return {"path": str(relative), "name": pdf.name, "sha256": digest}


def check_source(root, source):
    check_hashes(root, {source["path"]: source["sha256"]})
    return safe_path(root, source["path"])


def verify_current(root):
    state = read_json(root / CURRENT)
    if state.get("schema") != SCHEMA:
        raise ValueError("Unsupported map release state; do not overwrite it")
    source = check_source(root, state["source"])
    rows = read_rows(root)
    actual = asset_inventory(root, rows)
    if actual != state["files"]:
        changed = sorted(
            path for path in actual.keys() | state["files"].keys()
            if actual.get(path) != state["files"].get(path)
        )
        raise RuntimeError(f"Assets differ from the recorded release: {changed}")
    with pymupdf.open(source) as doc:
        pages = index_layout_pages(doc)
    if pages != {matchup_key(row): int(row["page"]) for row in rows}:
        raise RuntimeError("Current PDF and manifest matchup/page mapping disagree")
    if cache_revision((root / CONFIG).read_text(encoding="utf-8")) != state["cache_revision"]:
        raise RuntimeError("Map URL revision differs from the release state")
    return state


def initialize(root, pdf, accept_existing=False):
    if not accept_existing:
        raise ValueError("init requires --accept-existing for an already verified release")
    with update_lock(root):
        if (root / CURRENT).exists():
            state = verify_current(root)
            if state["source"]["sha256"] != sha256(pdf):
                raise RuntimeError("A baseline already exists; use prepare, not init")
            print("Current release is already initialized and verified.", flush=True)
            return state
        rows = read_rows(root)
        files = asset_inventory(root, rows)
        source = archive_pdf(root, pdf)
        checks = {}
        with pymupdf.open(root / source["path"]) as doc:
            if index_layout_pages(doc) != {
                matchup_key(row): int(row["page"]) for row in rows
            }:
                raise ValueError("Baseline PDF does not match the existing manifest")
            for row in rows:
                checks[Path(row["map"]).stem] = prepare_map_layers(
                    doc, doc[int(row["page"]) - 1]
                )[-1]
        check_hashes(root, files)
        state = {
            "schema": SCHEMA,
            "source": source,
            "files": files,
            "cache_revision": cache_revision((root / CONFIG).read_text(encoding="utf-8")),
            "checks": checks,
            "last_run": None,
        }
        write_json(root / CURRENT, state)
        print(f"Initialized {len(rows)} maps; archived source {source['sha256']}.", flush=True)
        return state


def csv_bytes(rows):
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
    return output.getvalue().encode("utf-8-sig")


def render_references(page, board_path, full_page_path):
    _, _, board = find_board(page.get_image_info(), page.rect)
    for output, clip in ((board_path, board), (full_page_path, None)):
        output.parent.mkdir(parents=True, exist_ok=True)
        page.get_pixmap(
            matrix=pymupdf.Matrix(300 / 72, 300 / 72),
            clip=clip, alpha=False, annots=False,
        ).save(output)


def write_previews(root, run, stems):
    previews = {}
    for start in range(0, len(stems), 6):
        sheet = Image.new("RGB", (1230, 890), "white")
        draw = ImageDraw.Draw(sheet)
        for offset, stem in enumerate(stems[start:start + 6]):
            row, column = divmod(offset, 2)
            paths = (
                root / ASSETS / "clean" / f"{stem}_clean.png",
                run / "staged" / ASSETS / f"{stem}.png",
                run / "staged" / ASSETS / "clean" / f"{stem}_clean.png",
            )
            if not paths[2].is_file():
                paths = (*paths[:2], paths[0])
            for index, (path, label) in enumerate(
                zip(paths, ("CURRENT", "NEW SOURCE", "NEW CLEAN"))
            ):
                with Image.open(path) as original:
                    image = original.copy()
                image.thumbnail((195, 266))
                x, y = column * 615 + index * 205 + 5, row * 295 + 25
                sheet.paste(image, (x, y))
                draw.text((x, y - 20), f"{stem} {label}", fill="black")
        relative = f"review_{start // 6 + 1:02d}.png"
        sheet.save(run / relative)
        previews[relative] = sha256(run / relative)
    return previews


def prepare(root, pdf, run=None):
    with update_lock(root):
        state = verify_current(root)
        base_state_hash = sha256(root / CURRENT)
        fingerprint = generator_fingerprint()
        source = archive_pdf(root, pdf)
        if source["sha256"] == state["source"]["sha256"]:
            print("No update: this exact PDF is already the verified baseline.", flush=True)
            return None
        if run is None:
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
            run = root / STATE_DIR / "runs" / f"{stamp}-{source['sha256'][:12]}"
        run = run.resolve()
        if run == root or root.is_relative_to(run) or run.is_relative_to(root / ASSETS):
            raise ValueError("The run directory must not contain the workspace or live assets")
        if run.is_relative_to(root / APP):
            raise ValueError("Keep staged maps outside the application repository")
        run.mkdir(parents=True, exist_ok=False)
        print("Comparing every matchup/layout and retained PDF layer...", flush=True)
        report = compare_revisions(
            root / state["source"]["path"], root / source["path"], root / MANIFEST
        )
        write_json(run / "comparison.json", report)
        clean_maps = set(report["changed_maps"])
        reference_maps = set(report["reference_maps_to_update"])
        print(
            f"{len(clean_maps)} clean maps and {len(reference_maps)} reference sets changed.",
            flush=True,
        )
        rows = read_rows(root)
        new_rows = [
            {**row, "page": change["new_page"]}
            for row, change in zip(rows, report["maps"], strict=True)
        ]
        staged = run / "staged"
        updates = {}
        checks = {}
        sizes = {
            str(path): size for row in rows
            for path, size in map_files(Path(row["map"]).stem).items()
        }

        def register(relative):
            path = safe_path(staged, relative)
            if str(relative) in sizes:
                validate_image(path, sizes[str(relative)])
            updates[str(relative)] = sha256(path)

        new_pdf = root / source["path"]
        with pymupdf.open(new_pdf) as doc:
            for row in new_rows:
                stem = Path(row["map"]).stem
                page = doc[int(row["page"]) - 1]
                if stem in reference_maps:
                    references = (
                        ASSETS / row["map"],
                        ASSETS / f"terrain_layout_{stem[-2:]}.png",
                    )
                    render_references(page, *(staged / relative for relative in references))
                    for relative in references:
                        register(relative)
                    relative = WEB / f"{stem}_ref.webp"
                    (staged / WEB).mkdir(parents=True, exist_ok=True)
                    convert(staged / ASSETS / row["map"], staged / relative, None, REF_QUALITY)
                    register(relative)
                if stem in clean_maps:
                    validation = {}
                    relative = ASSETS / "clean" / f"{stem}_clean.png"
                    rebuild_map(
                        new_pdf, int(row["page"]), staged / relative, SRC_SIZE, True,
                        validation=validation,
                    )
                    register(relative)
                    web = WEB / f"{stem}.webp"
                    convert(staged / relative, staged / web, BOARD_SIZE, BOARD_QUALITY)
                    register(web)
                else:
                    validation = prepare_map_layers(doc, page)[-1]
                checks[stem] = validation
                print(
                    f"{stem}: {'staged' if stem in reference_maps else 'unchanged'}, "
                    f"{validation['terrain_images']} terrain images, "
                    f"{validation['objective_tokens']} objectives; symmetry verified",
                    flush=True,
                )
        if new_rows != rows:
            atomic_write(staged / MANIFEST, json_bytes(new_rows))
            atomic_write(staged / CSV_MANIFEST, csv_bytes(new_rows))
            register(MANIFEST)
            register(CSV_MANIFEST)
        revision = state["cache_revision"]
        if reference_maps:
            revision = source["sha256"][:12]
            config = version_config((root / CONFIG).read_text(encoding="utf-8"), revision)
            atomic_write(staged / CONFIG, config.encode("utf-8"))
            register(CONFIG)
        previews = write_previews(root, run, sorted(reference_maps))
        check_hashes(root, state["files"])
        if sha256(root / CURRENT) != base_state_hash or generator_fingerprint() != fingerprint:
            raise RuntimeError("Baseline or generator changed while preparing; create a new run")
        plan = {
            "schema": SCHEMA,
            "status": "prepared",
            "root": str(root),
            "base_state_sha256": base_state_hash,
            "source": source,
            "generator": fingerprint,
            "comparison_sha256": sha256(run / "comparison.json"),
            "updates": updates,
            "previews": previews,
            "cache_revision": revision,
            "checks": checks,
        }
        write_json(run / "plan.json", plan)
        print(f"Prepared: {run}\nReview the comparison and every review_*.png before apply.", flush=True)
        return run


def apply(root, run, reviewed=False):
    with update_lock(root):
        plan = read_json(run / "plan.json")
        state = verify_current(root)
        if plan.get("schema") != SCHEMA or plan["root"] != str(root):
            raise ValueError("This plan belongs to a different workspace or schema")
        if state["last_run"] == str(run):
            print("This run is already applied; all release hashes verified.", flush=True)
            return state
        if plan["status"] != "prepared":
            raise ValueError("This is not a prepared update")
        if plan["previews"] and not reviewed:
            raise ValueError("Review all contact sheets, then pass --reviewed")
        if sha256(root / CURRENT) != plan["base_state_sha256"]:
            raise RuntimeError("Baseline advanced after prepare; prepare a fresh comparison")
        if generator_fingerprint() != plan["generator"]:
            raise RuntimeError("Generator or dependencies changed; prepare a fresh run")
        check_source(root, plan["source"])
        check_hashes(run, {
            "comparison.json": plan["comparison_sha256"], **plan["previews"],
        })
        report = read_json(run / "comparison.json")
        rows = read_rows(root)
        allowed = {str(path) for row in rows for path in map_files(Path(row["map"]).stem)}
        allowed.update(str(path) for path in (MANIFEST, CSV_MANIFEST, CONFIG))
        if not plan["updates"].keys() <= allowed:
            raise ValueError("The plan contains destinations outside the map pipeline")
        required = set()
        for stem in report["reference_maps_to_update"]:
            required.update(str(path) for path in (
                ASSETS / f"{stem}.png", ASSETS / f"terrain_layout_{stem[-2:]}.png",
                WEB / f"{stem}_ref.webp",
            ))
        for stem in report["changed_maps"]:
            required.update(str(path) for path in (
                ASSETS / "clean" / f"{stem}_clean.png", WEB / f"{stem}.webp",
            ))
        if report["reference_maps_to_update"]:
            required.add(str(CONFIG))
        if any(change["new_page"] != change["old_page"] for change in report["maps"]):
            required.update((str(MANIFEST), str(CSV_MANIFEST)))
        if set(plan["updates"]) != required:
            raise ValueError("The staged file set does not match the changed layouts")
        if set(plan["checks"]) != {Path(row["map"]).stem for row in rows}:
            raise ValueError("Not all new PDF maps were validated")
        staged = run / "staged"
        check_hashes(staged, plan["updates"])
        for row in rows:
            for relative, size in map_files(Path(row["map"]).stem).items():
                if str(relative) in plan["updates"]:
                    validate_image(staged / relative, size)
        next_state = {
            **state,
            "source": plan["source"],
            "files": {**state["files"], **plan["updates"]},
            "cache_revision": plan["cache_revision"],
            "checks": plan["checks"],
            "last_run": str(run),
        }
        backup = run / "backup"
        for relative, old_hash in {**state["files"], str(CURRENT): sha256(root / CURRENT)}.items():
            if relative not in plan["updates"] and relative != str(CURRENT):
                continue
            path = safe_path(backup, relative)
            if path.exists() and sha256(path) != old_hash:
                raise RuntimeError(f"Conflicting backup: {path}")
            if not path.exists():
                atomic_write(path, safe_path(root, relative).read_bytes())
        written = []
        try:
            for relative in plan["updates"]:
                check_hashes(root, {relative: state["files"][relative]})
                atomic_write(safe_path(root, relative), safe_path(staged, relative).read_bytes())
                written.append(relative)
            check_hashes(root, next_state["files"])
            atomic_write(root / CURRENT, json_bytes(next_state))
            written.append(str(CURRENT))
            verify_current(root)
        except (OSError, RuntimeError, ValueError) as error:
            failures = []
            for relative in reversed(written):
                path = safe_path(root, relative)
                expected = (
                    hashlib.sha256(json_bytes(next_state)).hexdigest()
                    if relative == str(CURRENT) else plan["updates"][relative]
                )
                if not path.is_file() or sha256(path) != expected:
                    failures.append(f"{relative}: concurrent edit; not overwritten")
                    continue
                try:
                    atomic_write(path, safe_path(backup, relative).read_bytes())
                except OSError as rollback_error:
                    failures.append(f"{relative}: {rollback_error}")
            detail = f"Rollback incomplete: {failures}" if failures else "All writes rolled back"
            raise RuntimeError(f"Apply failed: {error}. {detail}. Backups: {backup}") from error
        plan["status"] = "applied"
        write_json(run / "plan.json", plan)
        print(
            f"Applied {len(plan['updates'])} files; untouched files verified byte-for-byte. "
            "No git commit, push or deployment was performed.",
            flush=True,
        )
        return next_state


def verify_live(root, state, base_url):
    if not base_url.startswith("https://"):
        raise ValueError("Use the deployed HTTPS website URL")
    files = [
        relative for relative in state["files"]
        if Path(relative).parent == WEB and Path(relative).suffix == ".webp"
    ]

    def verify_one(relative):
        url = (
            f"{base_url.rstrip('/')}/battleplans-11e/{Path(relative).name}"
            f"?v={state['cache_revision']}"
        )
        request = urllib.request.Request(url, headers={"Accept-Encoding": "identity"})
        with urllib.request.urlopen(request, timeout=45) as response:
            if response.status != 200 or response.headers.get_content_type() != "image/webp":
                raise RuntimeError(f"Invalid deployed map response: {url}")
            digest = hashlib.sha256(response.read()).hexdigest()
        if digest != state["files"][relative]:
            raise RuntimeError(f"Deployed image differs from the local release: {url}")
        return relative

    with ThreadPoolExecutor(max_workers=4) as executor:
        verified = list(executor.map(verify_one, files))
    print(f"{len(verified)} live WebPs match the recorded SHA-256 hashes.", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT, help="Warhammer workspace root")
    commands = parser.add_subparsers(dest="command", required=True)
    init = commands.add_parser("init", help="adopt the already verified current release once")
    init.add_argument("--pdf", type=Path, required=True)
    init.add_argument("--accept-existing", action="store_true", required=True)
    prep = commands.add_parser("prepare", help="compare, stage and validate without changing live files")
    prep.add_argument("--pdf", type=Path, required=True)
    prep.add_argument("--run-dir", type=Path)
    install = commands.add_parser("apply", help="apply a reviewed, validated plan with rollback")
    install.add_argument("--run", type=Path, required=True)
    install.add_argument("--reviewed", action="store_true")
    verify = commands.add_parser("verify", help="check every local release file and optional deployed images")
    verify.add_argument("--live-url")
    args = parser.parse_args()
    root = args.root.resolve()
    if args.command == "init":
        initialize(root, args.pdf.resolve(), args.accept_existing)
    elif args.command == "prepare":
        prepare(root, args.pdf.resolve(), args.run_dir)
    elif args.command == "apply":
        apply(root, args.run.resolve(), args.reviewed)
    else:
        state = verify_current(root)
        print(f"Verified {len(state['files'])} local files and the archived baseline PDF.", flush=True)
        if args.live_url:
            verify_live(root, state, args.live_url)


if __name__ == "__main__":
    main()
