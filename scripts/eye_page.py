"""S15-P2: a printable A4 page with a drawn eye in true size (iris 11.7 mm) and a ruler.

    python scripts/eye_page.py                      # writes docs/targets/eye-page.pdf

Print it at 100 % ("actual size", never "fit to page") on a **laser** printer, on matt white
paper, in black and white. Then measure the long line with a real ruler: it must be 100 mm.
Much ink of inkjet printers is nearly invisible in infrared; ``scripts/ir_position.py`` measures
whether the print is dark in the light that is used (``toner_dark``).

The eye is drawn by ``iriskey.bench.printed_eye``. It is nobody's eye.
"""

from __future__ import annotations

import argparse
import zlib
from pathlib import Path

import numpy as np

from iriskey.bench.printed_eye import IRIS_MM, PUPIL_MM, draw, figure_size_mm

DEFAULT_OUT = Path(__file__).resolve().parents[1] / "docs" / "targets" / "eye-page.pdf"
A4_MM = (210.0, 297.0)
EYE_AT_MM = (105.0, 205.0)  # the eye on the page, from the bottom left corner
CHECK_MM = 100.0
CHECK_Y_MM = 140.0
PT = 72.0 / 25.4  # points per mm

LINES = (  # (mm from the bottom, size in points, text)
    (277.0, 14, "IrisKey test eye (a drawing, nobody's eye)"),
    (269.0, 10, "Print at 100 % (actual size), laser printer, matt white paper, black and white."),
    (263.0, 10, "Fix it flat on stiff card. The mark with the white hole is at the top left."),
    (133.0, 10, "This line must be exactly 100 mm long. If it is not, print again at 100 %."),
    (
        127.0,
        10,
        f"Iris {IRIS_MM:g} mm, pupil {PUPIL_MM:g} mm. The ruler under the eye shows millimetres.",
    ),
)


def _text(value: str) -> str:
    return value.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")


def page_content(size_mm: tuple[float, float]) -> bytes:
    """The drawing commands of the page (points, from the bottom left corner)."""
    width, height = size_mm
    left, bottom = EYE_AT_MM[0] - width / 2, EYE_AT_MM[1] - height / 2
    out = [
        f"q {width * PT:.4f} 0 0 {height * PT:.4f} {left * PT:.4f} {bottom * PT:.4f} cm /Eye Do Q"
    ]
    x0 = (A4_MM[0] - CHECK_MM) / 2
    x1, y = x0 + CHECK_MM, CHECK_Y_MM
    out.append("0.7 w 0 G")
    for ax, ay, bx, by in ((x0, y, x1, y), (x0, y - 2, x0, y + 2), (x1, y - 2, x1, y + 2)):
        out.append(f"{ax * PT:.4f} {ay * PT:.4f} m {bx * PT:.4f} {by * PT:.4f} l S")
    for line_y, points, text in LINES:
        out.append(f"BT /F1 {points} Tf {20 * PT:.2f} {line_y * PT:.2f} Td ({_text(text)}) Tj ET")
    return "\n".join(out).encode("ascii")


def make_pdf(white: np.ndarray) -> bytes:
    """A one-page PDF. It asks the viewer not to scale the page when it prints."""
    rows, cols = white.shape
    image = zlib.compress(np.packbits(white, axis=1).tobytes(), 9)
    content = page_content(figure_size_mm(white))
    box = f"[0 0 {A4_MM[0] * PT:.4f} {A4_MM[1] * PT:.4f}]"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R /ViewerPreferences << /PrintScaling /None >> >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            f"<< /Type /Page /Parent 2 0 R /MediaBox {box} /Contents 5 0 R /Resources "
            "<< /XObject << /Eye 4 0 R >> /Font << /F1 6 0 R >> >> >>"
        ).encode("ascii"),
        (
            f"<< /Type /XObject /Subtype /Image /Width {cols} /Height {rows} "
            "/ColorSpace /DeviceGray /BitsPerComponent 1 /Interpolate false "
            f"/Filter /FlateDecode /Length {len(image)} >>\nstream\n"
        ).encode("ascii")
        + image
        + b"\nendstream",
        f"<< /Length {len(content)} >>\nstream\n".encode("ascii") + content + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.6\n%\xe2\xe3\xcf\xd3\n")
    places = []
    for number, body in enumerate(objects, start=1):
        places.append(len(out))
        out += f"{number} 0 obj\n".encode("ascii") + body + b"\nendobj\n"
    table = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode("ascii")
    for place in places:
        out += f"{place:010d} 00000 n \n".encode("ascii")
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{table}\n%%EOF\n"
    ).encode("ascii")
    return bytes(out)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args(argv)
    if args.out.suffix.lower() != ".pdf":
        parser.error("--out must end with .pdf")
    args.out.write_bytes(make_pdf(draw()))
    print(f"wrote {args.out.name}: print it at 100 %, then check the 100 mm line with a ruler")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
