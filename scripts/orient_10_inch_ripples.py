"""Turn Kyle Eckrich's original 10-inch ripple presets upright for both frame orientations.

Usage: python scripts/orient_10_inch_ripples.py ORIGINAL.zip OUTPUT.zip

A 10-inch preset holds one byte per pixel, in rows of 1600 pixels across the long side of the
screen. Each byte is the start time of that pixel, combined with a repeating XOR pattern.
"""

from io import BytesIO
import sys
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from PIL import Image

SIZE = (1600, 1200)
# These presets have a clear top and bottom, so a landscape frame needs its own version.
LANDSCAPE = ("Heart.bin", "Rain_Curtain.bin")
# Derived from the presets. Any constant offset cancels out when a map is decoded and encoded again.
PATTERN = int.from_bytes(
    bytes(
        (31 + 109 * x - 104 * (x // 4) + 64 * (x // 32) + 64 * y) % 256
        for y in range(SIZE[1]) for x in range(SIZE[0])
    )
)


def _apply_pattern(data: bytes) -> bytes:
    """Decode a preset, or encode a decoded one."""
    return (int.from_bytes(data) ^ PATTERN).to_bytes(len(data))


def main(source: str, target: str) -> None:
    presets = {}
    with ZipFile(source) as archive:
        for name in archive.namelist():
            times = Image.frombytes("L", SIZE, _apply_pattern(archive.read(name)))
            presets[name] = times.transpose(Image.Transpose.ROTATE_180)
            if name in LANDSCAPE:
                # Keep the full width of the portrait design and the middle 900 of its 1600 rows.
                design = times.transpose(Image.Transpose.ROTATE_90).crop((0, 350, 1200, 1250))
                presets[name.replace(".bin", "_L.bin")] = design.resize(SIZE, Image.Resampling.BILINEAR)
    output = BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED, compresslevel=9) as archive:
        for name, times in sorted(presets.items()):
            archive.writestr(ZipInfo(name), _apply_pattern(times.tobytes()), ZIP_DEFLATED, 9)
    with open(target, "wb") as file:
        file.write(output.getvalue())


if __name__ == "__main__":
    main(*sys.argv[1:])
