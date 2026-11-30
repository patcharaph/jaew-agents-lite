"""AI provider interface: `ImageEditor` and `TextModel`.

There is exactly one abstraction here (SPEC.md §7: no second provider layer).

- Default: **mock** providers. Deterministic Pillow transforms and template captions,
  with no network and no key.
- Optional: **OpenRouter**, used only when `JAEW_AI_PROVIDER=openrouter` *and*
  `OPENROUTER_API_KEY` is set. Without a key the app falls back to mock.

Failures fall into two kinds, and the pipeline treats them differently:

- `ProviderError`: a *known* failure (could not connect, 429, 5xx, bad response).
  We know nothing was produced. `retryable=True` allows at most one retry.
- `UncertainOutcome`: the request was sent but we don't know what happened (for
  example, a read timeout). Retrying blindly could double-generate, so the job is
  failed and flagged for a human instead.
"""

from __future__ import annotations

import base64
import io
import json
import logging
import re
from dataclasses import dataclass
from typing import Protocol

import httpx
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageOps

from jaew_lite.config import Settings
from jaew_lite.pricing import Style

log = logging.getLogger("jaew_lite.providers")


class ProviderError(Exception):
    def __init__(self, message: str, *, retryable: bool = True) -> None:
        super().__init__(message)
        self.retryable = retryable


class UncertainOutcome(Exception):
    """The request may or may not have been processed. Never retry automatically."""


class ImageEditor(Protocol):
    name: str

    def edit(self, image: bytes, style: Style) -> bytes: ...


class TextModel(Protocol):
    name: str

    def caption(self, fields: dict[str, str], style: Style) -> str: ...


@dataclass
class Providers:
    image: ImageEditor
    text: TextModel

    @property
    def name(self) -> str:
        return self.image.name


# ---------------------------------------------------------------- mock


class MockImageEditor:
    """Deterministic stand-in: re-lights the real photo, or stages it on a drawn backdrop."""

    name = "mock"

    def __init__(self, failure: str = "none") -> None:
        self.failure = failure
        self.calls = 0

    def edit(self, image: bytes, style: Style) -> bytes:
        self.calls += 1
        if self.failure == "uncertain":
            raise UncertainOutcome("mock: request sent, no response (simulated timeout)")
        if self.failure == "known" or (self.failure == "known_once" and self.calls == 1):
            raise ProviderError("mock: provider unavailable (simulated 503)")

        with Image.open(io.BytesIO(image)) as src:
            im = ImageOps.exif_transpose(src).convert("RGB")
        im = ImageEnhance.Brightness(im).enhance(1.12)
        im = ImageEnhance.Contrast(im).enhance(1.08)
        im = ImageEnhance.Color(im).enhance(1.18)
        if style.kind == "new":
            im = _stage(im, style.key)
        out = io.BytesIO()
        im.save(out, "PNG")
        return out.getvalue()


def _stage(dish: Image.Image, key: str) -> Image.Image:
    w, h = 1200, 1500
    bg = Image.new("RGB", (w, h))
    d = ImageDraw.Draw(bg)
    if key == "wood":
        for y in range(h):
            shade = 120 + int(25 * ((y // 18) % 2)) + (y * 30) // h
            d.line([(0, y), (w, y)], fill=(shade + 30, shade - 10, shade - 55))
    else:  # street stall: striped awning over a warm counter
        for x in range(0, w, 100):
            d.rectangle((x, 0, x + 50, 260), fill=(200, 40, 40))
            d.rectangle((x + 50, 0, x + 100, 260), fill=(245, 240, 230))
        d.rectangle((0, 260, w, h), fill=(230, 170, 70))
    dish = ImageOps.contain(dish, (int(w * 0.86), int(h * 0.7)))
    shadow = Image.new("L", (dish.width + 60, dish.height + 60), 0)
    ImageDraw.Draw(shadow).rounded_rectangle((30, 30, dish.width + 30, dish.height + 30), 40, fill=150)
    shadow = shadow.filter(ImageFilter.GaussianBlur(18))
    x, y = (w - dish.width) // 2, (h - dish.height) // 2 + 80
    bg.paste((40, 25, 15), (x - 30 + 12, y - 30 + 16), shadow)
    mask = Image.new("L", dish.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, *dish.size), 36, fill=255)
    bg.paste(dish, (x, y), mask)
    return bg


class MockTextModel:
    """Caption from confirmed fields only. Returns '' when there are none."""

    name = "mock"

    def __init__(self, failure: bool = False) -> None:
        self.failure = failure

    def caption(self, fields: dict[str, str], style: Style) -> str:
        if self.failure:
            raise ProviderError("mock: caption failed")
        menu, shop, price = fields.get("menu_name"), fields.get("shop_name"), fields.get("price_text")
        if not (menu or shop):
            return ""
        parts = [menu or "Fresh today"]
        if shop:
            parts.append(f"at {shop}")
        line = " ".join(parts)
        return f"{line} · {price}" if price else line


# ---------------------------------------------------------------- OpenRouter (optional)

# Generic demo instructions written for this repo. Not production prompts.
IMAGE_INSTRUCTION = (
    "Edit this real food photo for a small restaurant's social media post. "
    "Keep the exact same dish: do not add, remove or change any food. "
    "{style} Do not add any text, logos or watermarks."
)
CAPTION_INSTRUCTION = (
    "Write one short, friendly social media caption (max 20 words) using ONLY these facts: {facts}. "
    "Do not add prices, health claims, discounts or any detail that is not listed. Reply with the caption only."
)


class OpenRouterClient:
    def __init__(self, settings: Settings, transport: httpx.BaseTransport | None = None) -> None:
        assert settings.openrouter_api_key is not None
        self._key = settings.openrouter_api_key
        self._http = httpx.Client(
            base_url=settings.openrouter_base_url,
            timeout=httpx.Timeout(settings.openrouter_timeout_seconds, connect=10.0),
            transport=transport,
        )

    def chat(self, payload: dict) -> dict:
        headers = {"Authorization": f"Bearer {self._key.get_secret_value()}", "X-Title": "jaew-agents-lite demo"}
        try:
            resp = self._http.post("/chat/completions", json=payload, headers=headers)
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            raise ProviderError(f"could not connect: {type(exc).__name__}") from exc
        except httpx.HTTPError as exc:
            # The request may have reached the provider (read timeout, dropped connection).
            raise UncertainOutcome(f"no complete response: {type(exc).__name__}") from exc
        if resp.status_code == 429 or resp.status_code >= 500:
            raise ProviderError(f"provider returned HTTP {resp.status_code}")
        if resp.status_code >= 400:
            raise ProviderError(f"provider rejected request: HTTP {resp.status_code}", retryable=False)
        try:
            return resp.json()
        except json.JSONDecodeError as exc:
            raise ProviderError("provider returned invalid JSON", retryable=False) from exc


class OpenRouterImageEditor:
    name = "openrouter"

    def __init__(self, client: OpenRouterClient, model: str) -> None:
        self.client, self.model = client, model

    def edit(self, image: bytes, style: Style) -> bytes:
        data_url = "data:image/jpeg;base64," + base64.b64encode(_to_jpeg(image)).decode()
        body = self.client.chat(
            {
                "model": self.model,
                "modalities": ["image", "text"],
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": IMAGE_INSTRUCTION.format(style=style.description)},
                            {"type": "image_url", "image_url": {"url": data_url}},
                        ],
                    }
                ],
            }
        )
        try:
            url = body["choices"][0]["message"]["images"][0]["image_url"]["url"]
            b64 = url.split(",", 1)[1]
            return base64.b64decode(b64)
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise ProviderError("no image in provider response", retryable=False) from exc


class OpenRouterTextModel:
    name = "openrouter"

    def __init__(self, client: OpenRouterClient, model: str) -> None:
        self.client, self.model = client, model

    def caption(self, fields: dict[str, str], style: Style) -> str:
        if not fields:
            return ""
        facts = json.dumps(fields, ensure_ascii=False)
        body = self.client.chat(
            {
                "model": self.model,
                "max_tokens": 80,
                "messages": [{"role": "user", "content": CAPTION_INSTRUCTION.format(facts=facts)}],
            }
        )
        try:
            return str(body["choices"][0]["message"]["content"]).strip()
        except (KeyError, IndexError, TypeError) as exc:
            raise ProviderError("no caption in provider response", retryable=False) from exc


def _to_jpeg(data: bytes) -> bytes:
    with Image.open(io.BytesIO(data)) as im:
        im = ImageOps.exif_transpose(im).convert("RGB")
        im.thumbnail((1600, 1600))
        out = io.BytesIO()
        im.save(out, "JPEG", quality=90)
        return out.getvalue()


# ---------------------------------------------------------------- factory + guard


def build_providers(settings: Settings) -> Providers:
    if settings.ai_provider == "openrouter":
        if settings.openrouter_api_key and settings.openrouter_api_key.get_secret_value().strip():
            client = OpenRouterClient(settings)
            return Providers(
                OpenRouterImageEditor(client, settings.openrouter_image_model),
                OpenRouterTextModel(client, settings.openrouter_text_model),
            )
        log.warning("JAEW_AI_PROVIDER=openrouter but OPENROUTER_API_KEY is not set; using mock provider")
    return Providers(MockImageEditor(settings.mock_failure), MockTextModel())


_NUMBER = re.compile(r"\d+(?:[.,]\d+)?")


def caption_is_grounded(caption: str, fields: dict[str, str]) -> bool:
    """Reject captions that introduce numbers (prices, discounts, counts) the shop didn't confirm."""
    allowed = {n for v in fields.values() for n in _NUMBER.findall(v)}
    return all(n in allowed for n in _NUMBER.findall(caption))
