"""Compare places for the infrared lamps with the printed eye (S15-P3). Numbers only (A15).

``scripts/ir_position.py`` takes the pictures; this file decides about exposure and words, and
makes the table.

Every place is measured with **the same brightness of the paper** (``PAPER_LEVEL``). Then the
grey curve of the camera is the same for all, and the numbers can be compared. How much the
camera had to amplify for that (``light_ms``: exposure time x gain) says how much light arrives:
less is better, because less gain means less noise.

**Which place is best** (``recommend``), in this order:

1. usable: page found, nothing burnt out, light even enough, and the reflection of the lamp on a
   real eye (calculated, paper cannot show it) inside a pupil of 4 mm, so it hides no iris;
2. the highest contrast of the drawn iris;
3. places that are within 5 % of the best contrast count as equal: then the brighter one.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from statistics import median

from iriskey.bench.printed_eye import PageView, reflection_mm

PAPER_LEVEL = 200.0  # grey level of white paper that every place is set to
LEVEL_OK = (180.0, 220.0)
MAX_EXPOSURE_US, MIN_EXPOSURE_US = 4000, 100  # 4 ms: a real eye moves (profile eye-60)
MAX_GAIN = 16.0
LIGHT_MS = (MIN_EXPOSURE_US / 1000, MAX_EXPOSURE_US / 1000 * MAX_GAIN)

NEAR_MM, NEAR_DEG = 4.0, 12.0  # the page is straight and in the middle
MAX_OVEREXPOSED = 0.001
MIN_EVENNESS = 0.7
EQUAL_CONTRAST = 0.95
MAX_ANGLE_DEG = 30.0  # wider: ``reflection_mm`` is outside a pupil of ``PUPIL_MM``
MIN_LAMP_CM = 50.0  # docs/safety/ir-exposure.md, 5.5 and docs/PLAN.md S15-P3


def controls_for(light_ms: float) -> dict[str, float]:
    """Exposure time first (no noise), gain only for the rest."""
    exposure = min(MAX_EXPOSURE_US, max(MIN_EXPOSURE_US, round(light_ms * 1000)))
    gain = min(MAX_GAIN, max(1.0, light_ms * 1000 / exposure))
    return {"ExposureTime": exposure, "AnalogueGain": round(gain, 3)}


def taken_with(metadata: Mapping[str, object], wanted: Mapping[str, float]) -> bool:
    """Was the frame taken with this exposure and gain? The camera rounds the exposure to its lines
    and its lowest gain is 1.12."""
    for name, spare in (("ExposureTime", 40.0), ("AnalogueGain", 0.0)):
        if name not in wanted:
            continue
        value, want = metadata.get(name), wanted[name]
        if not isinstance(value, int | float):
            return False
        if abs(value - want) > max(spare, 0.03 * want) and not (
            name == "AnalogueGain" and want <= 1.13 and value <= 1.13
        ):
            return False
    return True


def next_light_ms(light_ms: float, level: float) -> float:
    """The next exposure x gain to try for ``PAPER_LEVEL``; the same value = nothing to change
    or the end of the range."""
    if LEVEL_OK[0] <= level <= LEVEL_OK[1]:
        return light_ms
    factor = 0.4 if level >= 245 else min(8.0, max(0.2, PAPER_LEVEL / max(level, 1.0)))
    return min(LIGHT_MS[1], max(LIGHT_MS[0], light_ms * factor))


def focus_steps(centre: float, reach: float, step: float, lens_max: float = 15.0) -> list[float]:
    count = round(reach / step)
    steps = [round(centre + i * step, 3) for i in range(-count, count + 1)]
    return [v for v in steps if 0.0 <= v <= lens_max]


def sharpest(edges: Mapping[float, float | None]) -> float | None:
    """The lens position with the smallest blur; None: the page was never seen."""
    seen = {lens: edge for lens, edge in edges.items() if edge is not None}
    return min(seen, key=lambda lens: seen[lens]) if seen else None


def move_words(view: PageView | None) -> list[str]:
    """How to move the page, **seen from the camera**; empty = it stands right."""
    if view is None:
        return ["I cannot see the page. All four black dots must be in the picture."]
    right, down = view.offset_mm
    words = []
    if abs(right) > NEAR_MM:
        words.append(
            f"Move the page {abs(right):.0f} mm to the {'right' if right > 0 else 'left'}."
        )
    if abs(down) > NEAR_MM:
        words.append(f"Move the page {abs(down):.0f} mm {'down' if down > 0 else 'up'}.")
    if view.tilt_deg > NEAR_DEG:
        words.append("Turn the page: it must face the camera straight.")
    return words


def middle_of(views: Sequence[PageView]) -> dict[str, float | None]:
    """The median of every number over some pictures."""
    out: dict[str, float | None] = {}
    for key in (
        "px_per_mm",
        "tilt_deg",
        "paper",
        "evenness",
        "side_ratio",
        "toner_dark",
        "iris_contrast",
        "edge_px",
        "edge_mm",
        "overexposed",
    ):
        values = [v for view in views if (v := getattr(view, key)) is not None]
        out[key] = round(float(median(values)), 4) if values else None
    return out


def _number(row: Mapping[str, object], key: str) -> float:
    value = row.get(key)
    ok = isinstance(value, int | float) and not isinstance(value, bool)
    return float(value) if ok else math.nan  # type: ignore[arg-type]


def problems(row: Mapping[str, object]) -> list[str]:
    """Why a place is not usable; empty = usable. A missing number is a problem too."""
    found = []
    if not _number(row, "overexposed") <= MAX_OVEREXPOSED:
        found.append("burnt out")
    if not _number(row, "evenness") >= MIN_EVENNESS:
        found.append("uneven light")
    if not _number(row, "paper") >= LEVEL_OK[0]:
        found.append("too dark")
    if not _number(row, "angle_deg") <= MAX_ANGLE_DEG:
        found.append("reflection on the iris")
    if not _number(row, "iris_contrast") > 0:
        found.append("no iris")
    return found


def recommend(rows: Sequence[Mapping[str, object]]) -> Mapping[str, object] | None:
    usable = [row for row in rows if not problems(row)]
    if not usable:
        return None
    best = max(_number(row, "iris_contrast") for row in usable)
    equal = [r for r in usable if _number(r, "iris_contrast") >= EQUAL_CONTRAST * best]
    return min(equal, key=lambda row: _number(row, "light_ms"))


HEAD = (
    ("place", "Place", ""),
    ("camera_cm", "Camera (cm)", ".1f"),
    ("lamp_cm", "Lamp (cm)", ".0f"),
    ("angle_deg", "Angle (°)", ".0f"),
    ("px_per_mm", "px/mm", ".2f"),
    ("lens", "Focus", ".1f"),
    ("edge_mm", "Blur (mm)", ".3f"),
    ("iris_contrast", "Iris contrast", ".3f"),
    ("evenness", "Even light", ".2f"),
    ("overexposed", "Burnt out (%)", ".2f"),
    ("light_ms", "Exposure x gain (ms)", ".1f"),
)


def table(rows: Iterable[Mapping[str, object]]) -> str:
    """Markdown, the best place marked."""
    rows = list(rows)
    best = recommend(rows)
    names = [title for _, title, _ in HEAD] + ["Reflection (mm, calculated)", "Result"]
    lines = ["| " + " | ".join(names) + " |", "|" + "---|" * len(names)]
    for row in rows:
        cells = []
        for key, _, form in HEAD:
            if not form:
                cells.append(str(row.get(key, "")).replace("|", "/"))
                continue
            value = _number(row, key) * (100 if key == "overexposed" else 1)
            cells.append("-" if math.isnan(value) else format(value, form))
        angle = _number(row, "angle_deg")
        cells.append("-" if math.isnan(angle) else f"{reflection_mm(angle):.1f}")
        cells.append("**best**" if row is best else ", ".join(problems(row)) or "usable")
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)
