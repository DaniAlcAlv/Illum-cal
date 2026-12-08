"""Gray-card detection.

The card is a large, bright quadrilateral on a dark background; tubes or lick
spouts sometimes cross it. Approach: smooth -> Otsu threshold -> morphological
opening (drops thin tubes) -> largest connected component -> fill holes ->
4-corner polygon -> shrink toward the centroid by a margin. The polygon is
only a starting point: the user can edit it.
"""

from __future__ import annotations

import numpy as np
from scipy import ndimage as ndi
from PIL import Image, ImageDraw

Polygon = list[tuple[float, float]]  # [(x, y), ...] in pixel coordinates


def otsu_threshold(img: np.ndarray) -> float:
    hist = np.bincount(img.ravel().astype(np.uint8), minlength=256).astype(float)
    p = hist / hist.sum()
    omega = np.cumsum(p)
    mu = np.cumsum(p * np.arange(256))
    mu_t = mu[-1]
    with np.errstate(divide="ignore", invalid="ignore"):
        sigma_b = (mu_t * omega - mu) ** 2 / (omega * (1 - omega))
    if np.all(np.isnan(sigma_b)):   # flat image (one gray level): no threshold to find
        return float(np.argmax(hist))
    return float(np.nanargmax(sigma_b))


def _quad_corners(mask: np.ndarray) -> Polygon:
    """Four extreme corners of a mask: TL, TR, BR, BL."""
    ys, xs = np.nonzero(mask)
    s, d = xs + ys, xs - ys
    tl = (xs[s.argmin()], ys[s.argmin()])
    br = (xs[s.argmax()], ys[s.argmax()])
    tr = (xs[d.argmax()], ys[d.argmax()])
    bl = (xs[d.argmin()], ys[d.argmin()])
    return [(float(x), float(y)) for x, y in (tl, tr, br, bl)]


def shrink_polygon(poly: Polygon, margin_fraction: float) -> Polygon:
    """Move each vertex toward the centroid by margin_fraction of its distance."""
    pts = np.asarray(poly, dtype=float)
    c = pts.mean(axis=0)
    return [tuple(map(float, c + (p - c) * (1 - margin_fraction))) for p in pts]


def detect_gray_card(img: np.ndarray, margin_fraction: float = 0.08) -> Polygon:
    """Return a polygon around the gray card (a quadrilateral)."""
    if img.ndim != 2:
        raise ValueError("expected a single-channel (Mono8) image")
    h, w = img.shape
    smooth = ndi.gaussian_filter(img.astype(float), 3)
    # Otsu in log space: separates the dark background from the card without
    # splitting cards that have a strong brightness gradient or hotspot.
    log = np.log1p(smooth) * (255 / np.log1p(255))
    mask = log > otsu_threshold(np.clip(log, 0, 255))

    # Wide opening (via distance transforms) removes bright structures narrower
    # than ~2r: tubes, spouts and the card's mounting post.
    r = max(3, min(h, w) // 12)
    core = ndi.distance_transform_edt(mask) > r
    mask = ndi.distance_transform_edt(~core) <= r

    labels, n = ndi.label(mask)
    if n == 0:
        poly = [(0.0, 0.0), (w - 1.0, 0.0), (w - 1.0, h - 1.0), (0.0, h - 1.0)]
        return shrink_polygon(poly, margin_fraction)
    sizes = ndi.sum(mask, labels, index=np.arange(1, n + 1))
    card = ndi.binary_fill_holes(labels == (1 + int(np.argmax(sizes))))
    return shrink_polygon(_quad_corners(card), margin_fraction)


def polygon_mask(shape: tuple[int, int], poly: Polygon) -> np.ndarray:
    h, w = shape
    canvas = Image.new("1", (w, h), 0)
    ImageDraw.Draw(canvas).polygon([tuple(p) for p in poly], fill=1)
    return np.array(canvas, dtype=bool)
