"""S8-T6: from optical power meter readings to a safe distance (numbers only).

Measure with **both boards on**, at the highest supply voltage, with no eye near the light.
The meter must be set to 850 nm. Give one ``--reading CM=MILLIWATT`` per distance:

    python scripts/ir_exposure.py --opening-mm 9.5 --reading 10=1.9 --reading 12.5=1.2

The script never calculates a value for a distance that was not measured: a lens in front
of the LED breaks the "twice as far, a quarter of the light" rule. It approves nothing.
Exit code: 0 a measured distance passes, 1 none passes, 2 wrong input.
"""

from __future__ import annotations

import argparse
import json
import math

from iriskey.safety.exposure import (
    MARGIN,
    TARGET_IRRADIANCE,
    irradiance_from_meter,
    longest_time,
)


def _reading(text: str) -> tuple[float, float]:
    try:
        distance, power = (float(part) for part in text.split("="))
    except ValueError:
        raise argparse.ArgumentTypeError("use CM=MILLIWATT, for example 12.5=1.2") from None
    if not all(math.isfinite(v) and v > 0 for v in (distance, power)):
        raise argparse.ArgumentTypeError("distance and power must be > 0")
    return distance, power


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--opening-mm", type=float, required=True, help="meter opening, diameter")
    parser.add_argument("--reading", type=_reading, action="append", required=True)
    args = parser.parse_args(argv)
    if not math.isfinite(args.opening_mm) or args.opening_mm <= 0:
        parser.error("--opening-mm must be > 0")

    rows, smallest = [], None
    for distance, power in sorted(args.reading, reverse=True):  # far to near
        irradiance = irradiance_from_meter(power, args.opening_mm)
        passes = irradiance <= TARGET_IRRADIANCE
        seconds = longest_time(irradiance)
        rows.append(
            {
                "distance_cm": distance,
                "irradiance_w_m2": round(irradiance, 2),
                "passes_always_on": passes,
                "longest_on_s": None if math.isinf(seconds) else round(seconds, 1),
            }
        )
        if passes and all(row["passes_always_on"] for row in rows):
            smallest = distance
    report = {
        "target_w_m2": TARGET_IRRADIANCE,
        "margin": MARGIN,
        "readings": rows[::-1],
        "smallest_distance_cm": smallest,
        "approved": False,  # only the user and the supervisor approve (S8-T8)
    }
    print(json.dumps(report, indent=1))
    return 0 if smallest is not None else 1


if __name__ == "__main__":
    raise SystemExit(main())
