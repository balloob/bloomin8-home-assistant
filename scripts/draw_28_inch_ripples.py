"""Draw Aircoookie's 10-inch ripple presets at the resolution of the 28.5-inch frame.

Usage: uv run --no-project --with pillow --with scipy python scripts/draw_28_inch_ripples.py EL100UF1.zip EL285TW2.zip

These effects spread from an outline at a constant speed, so a distance map of the scaled outline
reproduces them. A 28.5-inch preset holds one start time from 10 to 49 for each pixel. Each stored
row of 4320 bytes interleaves two screen rows. After a 16-byte header, the header, pixels and
padding follow in packets of 512 bytes with a CRC-16/XMODEM.
"""

import binascii
import gzip
import sys
from zipfile import ZIP_STORED, ZipFile, ZipInfo

import numpy as np
from orient_10_inch_ripples import SIZE, _apply_pattern
from PIL import Image
from scipy.ndimage import distance_transform_edt

WIDTH, HEIGHT = 2160, 3060
# The same 16 bytes start the vendor's Logo_Ripple.
HEADER = bytes.fromhex("55559ca21002000000000000196b8a79")
PACKET, PADDING = 512, 304


def _start_times(data: bytes, landscape: bool) -> np.ndarray:
    design = Image.frombytes("L", SIZE, _apply_pattern(data)).transpose(
        Image.Transpose.ROTATE_180 if landscape else Image.Transpose.ROTATE_90
    )
    width, height = (HEIGHT, WIDTH) if landscape else (WIDTH, HEIGHT)
    outline = design.point([0] * 255 + [255])
    scale = min(width / design.width, height / design.height)
    outline = outline.resize((round(design.width * scale), round(design.height * scale)), Image.Resampling.LANCZOS)
    canvas = Image.new("L", (width, height))
    canvas.paste(outline, ((width - outline.width) // 2, (height - outline.height) // 2))
    distance = distance_transform_edt(np.asarray(canvas) < 128)
    times = (10 + np.ceil(39 * distance / distance.max())).astype(np.uint8)
    # Landscape photos are also stored with a clockwise quarter turn.
    return np.rot90(times, -1) if landscape else times


def encode(times: np.ndarray) -> bytes:
    rows = times.reshape(HEIGHT // 2, 2, WIDTH).transpose(0, 2, 1)
    payload = HEADER + rows.tobytes() + bytes(PADDING)
    packets = (payload[start : start + PACKET] for start in range(0, len(payload), PACKET))
    return HEADER + b"".join(packet + binascii.crc_hqx(packet, 0).to_bytes(2) for packet in packets)


def main(source: str, target: str) -> None:
    with ZipFile(source) as archive, ZipFile(target) as existing:
        presets = {name: existing.read(name) for name in existing.namelist()}
        for name in ("Akemi", "Akemi_L", "Home_Assistant", "Home_Assistant_L"):
            times = _start_times(archive.read(f"{name}.bin"), name.endswith("_L"))
            presets[f"{name}.gz"] = gzip.compress(encode(times), mtime=0)
    with ZipFile(target, "w", ZIP_STORED) as archive:
        for name, data in sorted(presets.items()):
            archive.writestr(ZipInfo(name), data)


if __name__ == "__main__":
    main(*sys.argv[1:])
