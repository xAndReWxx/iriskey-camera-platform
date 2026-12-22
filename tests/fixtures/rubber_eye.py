"""An eye whose pupil and iris have **separate centres** (full audit, ISSUE-071).

``synth_eye`` draws the iris pattern around the pupil centre with a fixed iris radius:
the same model the normaliser undoes, and always concentric. Real pupils sit about
0.2-0.3 mm (up to about 0.6 mm) from the iris centre. Here every pixel gets its place
between the two real circles by solving

    |(x - pupil) - rho * (iris - pupil)| = r_pupil + rho * (r_iris - r_pupil)

for ``rho`` (0 at the pupil edge, 1 at the iris edge). ``stretch`` != 1 bends the pattern
along the radius, as a real iris does when the pupil changes size.
"""

from __future__ import annotations

import cv2
import numpy as np

from fixtures.synth_eye import polar_pattern

W, H = 1536, 864
PX_PER_MM = 14.19  # 1536 px mode at 12.5 cm (calculated, docs/reports/p2-t3.md)
IRIS_R = 83.0


def rubber_eye(
    pattern: int,
    *,
    pupil_mm: float,
    offset_mm: float = 0.0,
    angle_deg: float = 0.0,
    centre: tuple[float, float] = (768.0, 432.0),
    seed: int = 0,
    texture: float = 10.0,
    stretch: float = 1.0,
    glint: tuple[float, float, float] | None = None,  # (dx, dy, radius) px from ``centre``
) -> tuple[np.ndarray, tuple[float, float, float], tuple[float, float, float]]:
    """(image, pupil circle, iris circle); circles are (cx, cy, r) in pixels."""
    a = np.deg2rad(angle_deg)
    shift = offset_mm * PX_PER_MM
    pc = (centre[0] + shift * np.cos(a), centre[1] + shift * np.sin(a))
    rp, ri, ss = pupil_mm * PX_PER_MM / 2, IRIS_R, 2
    x0, x1 = int(centre[0] - 2.8 * ri), int(centre[0] + 2.8 * ri)
    y0, y1 = int(centre[1] - 1.6 * ri), int(centre[1] + 1.6 * ri)
    xs = x0 + (np.arange((x1 - x0) * ss) + 0.5) / ss - 0.5
    ys = y0 + (np.arange((y1 - y0) * ss) + 0.5) / ss - 0.5
    xx, yy = np.meshgrid(xs, ys)
    dx, dy = xx - pc[0], yy - pc[1]
    ex, ey, dr = centre[0] - pc[0], centre[1] - pc[1], ri - rp
    qa = ex * ex + ey * ey - dr * dr
    qb = -2 * (dx * ex + dy * ey + rp * dr)
    qc = dx * dx + dy * dy - rp * rp
    rho = (-qb - np.sqrt(np.maximum(qb * qb - 4 * qa * qc, 0))) / (2 * qa)
    theta = np.arctan2(dy - rho * ey, dx - rho * ex)
    img = np.full(xx.shape, 150.0)
    from_iris = np.hypot(xx - centre[0], yy - centre[1])
    lens = ((xx - centre[0]) / (2.6 * ri)) ** 2 + ((yy - centre[1]) / (1.25 * ri)) ** 2 <= 1
    img[lens] = 200.0  # sclera
    iris = from_iris <= ri
    img[iris] = (90 + texture * polar_pattern(pattern, np.clip(rho, 0, 1) ** stretch, theta))[iris]
    img[np.hypot(dx, dy) <= rp] = 20.0
    if glint is not None:
        img[np.hypot(xx - centre[0] - glint[0], yy - centre[1] - glint[1]) <= glint[2]] = 255.0
    full = np.full((H, W), 150.0, np.float32)
    size = (x1 - x0, y1 - y0)
    full[y0:y1, x0:x1] = cv2.resize(img.astype(np.float32), size, interpolation=cv2.INTER_AREA)
    full = cv2.GaussianBlur(full, (0, 0), 0.8)
    full = full + np.random.default_rng(seed).normal(0, 2.0, (H, W))
    out = np.clip(np.rint(full), 0, 255).astype(np.uint8)
    return out, (pc[0], pc[1], rp), (centre[0], centre[1], ri)
