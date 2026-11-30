"""Image checks with Pillow. No model calls.

`check_input` runs before a job exists, so a bad photo never becomes a billable job.
"""

from __future__ import annotations

import io
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps, ImageStat, UnidentifiedImageError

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


# ---- output: 4:5 post-process, optional text band, auto-check -------------

TARGET_SIZE = (1080, 1350)  # 4:5 portrait
MAX_OUTPUT_BYTES = 1_200_000  # preview size cap


class OutputCheckError(Exception):
    pass


def postprocess(data: bytes, fields: dict[str, str] | None = None, font_path: Path | None = None) -> bytes:
    """Fit to 4:5 at TARGET_SIZE, optionally draw a text band from confirmed fields, encode JPEG."""
    with Image.open(io.BytesIO(data)) as src:
        im = ImageOps.exif_transpose(src).convert("RGB")
    im = ImageOps.fit(im, TARGET_SIZE, method=Image.Resampling.LANCZOS, centering=(0.5, 0.45))
    if fields:
        im = draw_text_band(im, fields, font_path)
    return encode_jpeg(im)


def draw_text_band(im: Image.Image, fields: dict[str, str], font_path: Path | None = None) -> Image.Image:
    """Bottom band with the shop's own words: shop name, then menu · price. Nothing else."""
    title = fields.get("shop_name") or fields.get("menu_name") or ""
    rest = [v for k, v in fields.items() if k != "shop_name" and v and v != title]
    subtitle = " · ".join(rest)
    w, h = im.size
    band_h = 230 if subtitle and title else 150
    im = im.convert("RGBA")
    overlay = Image.new("RGBA", im.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(overlay)
    d.rectangle((0, h - band_h, w, h), fill=(20, 16, 12, 190))
    big, small = _font(font_path, 64), _font(font_path, 44)
    y = h - band_h + 36
    if title:
        d.text((48, y), _fit(d, title, big, w - 96), font=big, fill=(255, 255, 255, 255))
        y += 86
    if subtitle:
        d.text((48, y), _fit(d, subtitle, small, w - 96), font=small, fill=(255, 220, 170, 255))
    return Image.alpha_composite(im, overlay).convert("RGB")


def _font(path: Path | None, size: int) -> ImageFont.ImageFont | ImageFont.FreeTypeFont:
    if path:
        try:
            return ImageFont.truetype(str(path), size)
        except OSError:
            pass
    return ImageFont.load_default(size)


def _fit(d: ImageDraw.ImageDraw, text: str, font, max_w: int) -> str:
    if d.textlength(text, font=font) <= max_w:
        return text
    while text and d.textlength(text + "…", font=font) > max_w:
        text = text[:-1]
    return text + "…"


def encode_jpeg(im: Image.Image) -> bytes:
    for quality in (90, 85, 80, 72, 64, 56):
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=quality, optimize=True, progressive=True)
        if buf.tell() <= MAX_OUTPUT_BYTES:
            break
    return buf.getvalue()


def auto_check(data: bytes) -> None:
    """Raise OutputCheckError unless the output is deliverable."""
    if len(data) > MAX_OUTPUT_BYTES:
        raise OutputCheckError(f"output too large: {len(data)} bytes")
    try:
        with Image.open(io.BytesIO(data)) as im:
            im.load()
            size = im.size
    except (UnidentifiedImageError, OSError) as exc:
        raise OutputCheckError("output does not open") from exc
    if size != TARGET_SIZE:
        raise OutputCheckError(f"output size {size}, expected {TARGET_SIZE}")
    if is_blank(data):
        raise OutputCheckError("output looks blank")
