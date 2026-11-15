"""Rebuild an official 11e battleplan map as a "clean" version.

Keeps only the background coordinate grid and the terrain pieces; strips the
deployment-zone tints + watermarks, measurement lines / dimension text, dotted
guide lines and every marker icon (objectives, primary letters, visibility eyes,
attacker/defender arrows).

Usage:
    python clean_map.py map_01.png [--debug]
"""

from __future__ import annotations

import argparse
from pathlib import Path

import cv2
import numpy as np
from PIL import Image
from scipy import ndimage as ndi

ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = ROOT / "WH40k-11e-terrain-layout"
OUT_DIR = SRC_DIR / "clean"
DEBUG_DIR = ROOT / "tools" / "_debug"

FRAME = (10, 6, 1926, 1413)  # y0, x0, y1, x1 inclusive interior of the black frame
INK = np.array([35, 31, 32])  # measurement lines / dimension text are exactly this


def disk(r: int) -> np.ndarray:
    return cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r + 1, 2 * r + 1))


def morph(mask: np.ndarray, kind: int, r: int) -> np.ndarray:
    return cv2.morphologyEx(mask.astype(np.uint8), kind, disk(r)).astype(bool)


def dilate(mask: np.ndarray, r: int) -> np.ndarray:
    return cv2.dilate(mask.astype(np.uint8), disk(r)).astype(bool)


def erode(mask: np.ndarray, r: int) -> np.ndarray:
    return cv2.erode(mask.astype(np.uint8), disk(r)).astype(bool)


def keep_large(mask: np.ndarray, min_area: int) -> np.ndarray:
    n, lab, stats, _ = cv2.connectedComponentsWithStats(mask.astype(np.uint8), 8)
    out = np.zeros(mask.shape, bool)
    for i in range(1, n):
        if stats[i, cv2.CC_STAT_AREA] >= min_area:
            out |= lab == i
    return out


# --------------------------------------------------------------------------- masks
def colour_masks(a: np.ndarray):
    r, g, b = a[..., 0], a[..., 1], a[..., 2]
    lum = a.mean(axis=2)
    warm = r - b
    spread = a.max(axis=2) - a.min(axis=2)
    red = (r - np.maximum(g, b) > 45) & (r > 55)
    blue = (b - np.maximum(r, g) > 12) & (b > 45) & (b > g)
    base = (lum > 145) & (lum < 242) & (warm <= 24) & (spread <= 30)
    # the board tint is a warm beige; terrain rubble is neutral grey (warm <= 5)
    return red, blue, base & (warm >= 1), base & (warm >= 6)


RING_RADII = range(24, 76)


def ring_candidates(white: np.ndarray) -> list[tuple[float, int, int, int]]:
    """Score every position/radius for "solid white ring with a clean outside"."""
    wf = white.astype(np.float32)
    found: list[tuple[float, int, int, int]] = []
    for r in RING_RADII:
        R = r + 11
        size = 2 * R + 1
        yy, xx = np.mgrid[0:size, 0:size]
        d = np.hypot(yy - R, xx - R)
        band = ((d <= r + 1) & (d >= r - 1)).astype(np.float32)
        halo = ((d <= r + 11) & (d >= r + 6)).astype(np.float32)
        s_in = cv2.matchTemplate(wf, band, cv2.TM_CCORR) / band.sum()
        s_out = cv2.matchTemplate(wf, halo, cv2.TM_CCORR) / halo.sum()
        score = s_in - s_out
        hit = (s_in >= 0.88) & (s_out <= 0.35)
        hit &= score >= cv2.dilate(score, np.ones((15, 15), np.float32))
        for cy, cx in zip(*np.nonzero(hit)):
            found.append((float(score[cy, cx]), r, int(cy) + R, int(cx) + R))
    return sorted(found, reverse=True)


def flat_fill(a: np.ndarray, white: np.ndarray, cy: int, cx: int, r: int) -> bool:
    """Icons are flat colour inside; circular terrain artwork is textured."""
    rr = max(6, r - 12)
    H, W = white.shape
    if not (rr <= cy < H - rr and rr <= cx < W - rr):
        return False
    yy, xx = np.mgrid[-rr:rr + 1, -rr:rr + 1]
    sel = (np.hypot(yy, xx) <= rr) & ~white[cy - rr:cy + rr + 1, cx - rr:cx + rr + 1]
    if sel.sum() < 50:
        return True
    px = a[cy - rr:cy + rr + 1, cx - rr:cx + rr + 1][sel].astype(np.float32)
    med = np.median(px, axis=0)
    return bool((np.abs(px - med).max(axis=1) <= 34).mean() >= 0.70)


def icon_discs(a: np.ndarray, inner: np.ndarray, verbose: bool = False) -> np.ndarray:
    """Marker icons are the only shapes drawn with a thick pure-white ring."""
    white = morph((a.min(axis=2) >= 244) & inner, cv2.MORPH_CLOSE, 2)
    discs = np.zeros(a.shape[:2], bool)

    # diamonds (and any ring whose component is cleanly isolated)
    n, lab, stats, _ = cv2.connectedComponentsWithStats(white.astype(np.uint8), 8)
    for i in range(1, n):
        x, y, w, h, area = stats[i]
        if not (60 <= w <= 260 and 60 <= h <= 260 and 0.75 <= w / h <= 1.33):
            continue
        filled = ndi.binary_fill_holes(lab[y:y + h, x:x + w] == i)
        fa = int(filled.sum())
        if not (2_500 <= fa <= 60_000) or fa < area * 1.8 or fa < 0.45 * w * h:
            continue
        hull = cv2.convexHull(np.column_stack(np.nonzero(filled))[:, ::-1])
        if fa < 0.88 * cv2.contourArea(hull):
            continue
        discs[y:y + h, x:x + w] |= filled

    taken: list[tuple[int, int, int]] = []
    for _score, r, cy, cx in ring_candidates(white):
        if any(np.hypot(cy - py, cx - px) < 0.8 * max(r, pr) for pr, py, px in taken):
            continue
        if not flat_fill(a, white, cy, cx, r):
            continue
        taken.append((r, cy, cx))
        yy, xx = np.mgrid[-r:r + 1, -r:r + 1]
        discs[cy - r:cy + r + 1, cx - r:cx + r + 1] |= np.hypot(yy, xx) <= r
    if verbose:
        print("  rings:", sorted(r for r, _, _ in taken))
    discs |= find_twins(white, discs)
    return dilate(discs, 4)


def find_twins(white: np.ndarray, discs: np.ndarray, thr: float = 0.72) -> np.ndarray:
    """Every marker appears twice; match each found one to catch its missed twin."""
    wf = white.astype(np.float32)
    out = np.zeros(discs.shape, bool)
    n, lab, stats, _ = cv2.connectedComponentsWithStats(discs.astype(np.uint8), 8)
    for i in range(1, n):
        x, y, w, h, _ = stats[i]
        if not (40 <= w <= 220 and 40 <= h <= 220):
            continue
        shape = lab[y:y + h, x:x + w] == i
        tmpl = np.where(shape, wf[y:y + h, x:x + w], 0.0)
        if tmpl.sum() < 200:
            continue
        res = cv2.matchTemplate(wf, tmpl, cv2.TM_CCOEFF_NORMED)
        peaks = (res >= thr) & (res >= cv2.dilate(res, np.ones((25, 25), np.float32)))
        for py, px in zip(*np.nonzero(peaks)):
            out[py:py + h, px:px + w] |= shape
    return out


def terrain_mask(bgish: np.ndarray, inner: np.ndarray) -> np.ndarray:
    """Terrain = the only large blobs of non-background artwork.

    Growth is capped to a short distance from the seed so the mask cannot creep
    along a measurement line and swallow the empty board between two pieces.
    """
    notbg = inner & ~bgish
    seed = keep_large(morph(notbg, cv2.MORPH_OPEN, 5), 3_000)
    grown = ndi.binary_propagation(seed, mask=morph(notbg, cv2.MORPH_CLOSE, 7))
    grown = ndi.binary_fill_holes(grown & dilate(seed, 10))
    grown = keep_large(grown, 4_000)
    grown &= dilate(morph(grown, cv2.MORPH_OPEN, 5), 6)   # drop stray line/text stubs
    return dilate(grown, 2) & inner


# ----------------------------------------------------------------- background model
def fill_line_colours(px: np.ndarray):
    lum = px.mean(axis=1)
    fill = np.median(px[lum >= np.percentile(lum, 60)], axis=0)
    line = np.median(px[lum <= np.percentile(lum, 1.5)], axis=0)
    return fill, line


def family_t(a: np.ndarray, mask: np.ndarray):
    """Project one background family onto its own fill->gridline axis, 0..1."""
    px = a[mask].astype(np.float32)
    if len(px) < 5_000:
        return None
    fill, line = fill_line_colours(px)
    axis = line - fill
    denom = float(axis @ axis)
    if denom < 1.0:
        return None
    t = np.full(a.shape[:2], np.nan, np.float32)
    t[mask] = np.clip((px - fill) @ axis / denom, 0.0, 1.0)
    return t


def rebuild_background(a: np.ndarray, families: list[np.ndarray]) -> np.ndarray:
    t = np.full(a.shape[:2], np.nan, np.float32)
    for m in families:
        ft = family_t(a, m)
        if ft is not None:
            t = np.where(np.isnan(t), ft, t)

    with np.errstate(all="ignore"):
        col = np.nan_to_num(np.nanmedian(t, axis=0))
        row = np.nan_to_num(np.nanmedian(t, axis=1))
    grid = np.maximum(col[None, :], row[:, None])[..., None]

    fill, line = fill_line_colours(a[families[0]].astype(np.float32))
    return np.clip(fill + grid * (line - fill), 0, 255).astype(np.uint8)


# ------------------------------------------------------------------------ inpainting
def texture_inpaint(img: np.ndarray, holes: np.ndarray, valid: np.ndarray) -> np.ndarray:
    """Fill each hole with the best-matching patch found elsewhere in `valid`."""
    out = img.copy()
    H, W = holes.shape
    n, lab, stats, _ = cv2.connectedComponentsWithStats(holes.astype(np.uint8), 8)
    for i in range(1, n):
        x, y, w, h, _ = stats[i]
        pad = 16
        x0, y0 = max(0, x - pad), max(0, y - pad)
        x1, y1 = min(W, x + w + pad), min(H, y + h + pad)
        th, tw = y1 - y0, x1 - x0
        hole = dilate(lab[y0:y1, x0:x1] == i, 2)
        ring = dilate(hole, pad) & ~hole
        if ring.sum() < 300:
            continue

        tmpl = out[y0:y1, x0:x1]
        mask8 = (ring.astype(np.uint8) * 255)[..., None].repeat(3, 2)
        res = np.nan_to_num(cv2.matchTemplate(out, tmpl, cv2.TM_SQDIFF, mask=mask8),
                            nan=np.inf, posinf=np.inf)
        ok = cv2.boxFilter(valid.astype(np.float32), -1, (tw, th), normalize=True,
                           anchor=(0, 0), borderType=cv2.BORDER_CONSTANT)
        ok = ok[:res.shape[0], :res.shape[1]]
        yy, xx = np.mgrid[0:res.shape[0], 0:res.shape[1]]
        near = (np.abs(yy - y0) < th * 0.6) & (np.abs(xx - x0) < tw * 0.6)

        best = None
        for need in (0.999, 0.97, 0.9):
            cand = np.where((ok >= need) & ~near, res, np.inf)
            if np.isfinite(cand).any():
                best = np.unravel_index(int(np.argmin(cand)), cand.shape)
                break
        if best is None:
            continue

        patch = out[best[0]:best[0] + th, best[1]:best[1] + tw].astype(np.float32)
        dist = cv2.distanceTransform((~hole).astype(np.uint8), cv2.DIST_L2, 3)
        alpha = np.clip(1.0 - dist / 6.0, 0, 1)[..., None]
        dest = out[y0:y1, x0:x1].astype(np.float32)
        out[y0:y1, x0:x1] = np.clip(dest * (1 - alpha) + patch * alpha, 0, 255).astype(np.uint8)
    return out


def split_icons(icons: np.ndarray, terrain: np.ndarray) -> np.ndarray:
    """Icons sitting on terrain must be re-textured; the rest just become grid."""
    holes = np.zeros(icons.shape, bool)
    n, lab, _, _ = cv2.connectedComponentsWithStats(icons.astype(np.uint8), 8)
    for i in range(1, n):
        comp = lab == i
        ring = dilate(comp, 12) & ~comp
        if ring.any() and terrain[ring].mean() >= 0.5:
            holes |= comp
    return holes


# ------------------------------------------------------------------------------ main
def clean(path: Path, debug: bool = False) -> Path:
    a8 = np.asarray(Image.open(path).convert("RGB"))
    a = a8.astype(np.int16)
    H, W, _ = a.shape

    inner = np.zeros((H, W), bool)
    y0, x0, y1, x1 = FRAME
    inner[y0:y1 + 1, x0:x1 + 1] = True

    red, blue, neutral, neutral_strict = colour_masks(a)
    zr = keep_large(morph(red & inner, cv2.MORPH_CLOSE, 3), 150_000)
    zb = keep_large(morph(blue & inner, cv2.MORPH_CLOSE, 3), 150_000)
    zones = zr | zb

    icons = keep_large(icon_discs(a, inner, verbose=debug), 800)
    flags = morph(((red & ~zr) | (blue & ~zb)) & inner, cv2.MORPH_CLOSE, 4)
    icons |= dilate(keep_large(flags, 400), 5) & inner

    bgish = (neutral_strict | zones) & inner
    # icons must not be able to seed the terrain mask, so hide them first
    terrain = terrain_mask((bgish | icons) & inner, inner) & ~dilate(zones, 2)

    holes = split_icons(icons & inner, terrain)
    terrain = (terrain | holes) & inner

    covered = dilate(terrain | icons, 5)
    bg = rebuild_background(a, [neutral & inner & ~zones & ~covered,
                                zr & ~covered, zb & ~covered])

    core = erode(terrain, 2)
    alpha = cv2.GaussianBlur(core.astype(np.float32), (5, 5), 1.2)[..., None]
    out = np.clip(bg * (1 - alpha) + a * alpha, 0, 255).astype(np.uint8)
    if holes.any():
        out = texture_inpaint(out, holes, core & ~icons)

    ink = dilate(np.abs(a - INK).max(axis=2) <= 8, 2) & core
    if ink.any():
        out = cv2.inpaint(out, ink.astype(np.uint8), 4, cv2.INPAINT_TELEA)
    out[~inner] = a8[~inner]

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    dst = OUT_DIR / f"{path.stem}_clean.png"
    Image.fromarray(out).save(dst)

    if debug:
        DEBUG_DIR.mkdir(parents=True, exist_ok=True)
        for name, m in [("zones", zones), ("terrain", terrain), ("icons", icons),
                        ("holes", holes)]:
            Image.fromarray((m * 255).astype(np.uint8)).save(DEBUG_DIR / f"{path.stem}_{name}.png")
        Image.fromarray(bg).save(DEBUG_DIR / f"{path.stem}_bg.png")
    return dst


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("maps", nargs="*", default=["map_01.png"])
    ap.add_argument("--debug", action="store_true")
    args = ap.parse_args()
    for name in args.maps:
        print(clean(SRC_DIR / name, args.debug))


if __name__ == "__main__":
    main()
