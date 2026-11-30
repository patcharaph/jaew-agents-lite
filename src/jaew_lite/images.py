"""Image checks with Pillow. No model calls.

`check_input` runs before a job exists, so a bad photo never becomes a billable job.
"""

from __future__ import annotations

import io
from dataclasses import dataclass

from PIL import Image, ImageStat, UnidentifiedImageError

MIN_SHORT_SIDE = 480  # px
MAX_PIXELS = 40_000_000  # refuse decompression bombs before decoding
BLANK_STDDEV = 4.0  # grayscale std-dev below this is treated as a blank/flat image
ALLOWED_FORMATS = {"JPEG", "PNG", "WEBP"}


@dataclass(frozen=True)
class CheckResult:
    ok: bool
    reason: str = ""
    width: int = 0
    height: int = 0


def check_input(data: bytes) -> CheckResult:
    try:
        with Image.open(io.BytesIO(data)) as probe:
            fmt = probe.format
            width, height = probe.size
            probe.verify()
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError, Image.DecompressionBombError):
        return CheckResult(False, "We couldn't open that file as a photo. Please send a JPG or PNG.")

    if fmt not in ALLOWED_FORMATS:
        return CheckResult(False, "Please send the photo as JPG, PNG or WEBP.", width, height)
    if width * height > MAX_PIXELS:
        return CheckResult(False, "That photo is too large. Please send a smaller one.", width, height)
    if min(width, height) < MIN_SHORT_SIDE:
        return CheckResult(
            False,
            f"That photo is too small ({width}×{height}). Please send one at least {MIN_SHORT_SIDE}px on the short side.",
            width,
            height,
        )
    if is_blank(data):
        return CheckResult(False, "That photo looks blank. Please send a photo of the dish.", width, height)
    return CheckResult(True, "", width, height)


def is_blank(data: bytes) -> bool:
    with Image.open(io.BytesIO(data)) as im:
        im.draft("L", (256, 256))  # fast, low-res decode for JPEG
        gray = im.convert("L")
        gray.thumbnail((256, 256))
        return ImageStat.Stat(gray).stddev[0] < BLANK_STDDEV
