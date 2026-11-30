import io
import random
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from jaew_lite.config import Settings
from jaew_lite.db import connect, init_db
from jaew_lite.main import create_app
from jaew_lite.messages import list_messages
from jaew_lite.worker import Workers


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    # _env_file=None: tests never read a developer's local .env.
    # run_workers=False: tests drive the worker loops one step at a time.
    return Settings(
        _env_file=None,
        database_path=tmp_path / "test.db",
        media_dir=tmp_path / "media",
        run_workers=False,
        ai_provider="mock",
        openrouter_api_key=None,
    )


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    # Present as a loopback client: with no admin password, /admin is local-only.
    with TestClient(create_app(settings), client=("127.0.0.1", 50000)) as c:
        yield c


@pytest.fixture
def conn(settings: Settings):
    init_db(settings.database_path)
    c = connect(settings.database_path)
    yield c
    c.close()


@pytest.fixture
def workers(settings: Settings) -> Workers:
    return Workers(settings)


def make_photo(width: int = 800, height: int = 600, fmt: str = "JPEG", blank: bool = False) -> bytes:
    """A synthetic 'dish' photo (no real shop photos in this repo)."""
    im = Image.new("RGB", (width, height), (235, 225, 205))
    if not blank:
        rnd = random.Random(42)
        d = ImageDraw.Draw(im)
        cx, cy, r = width // 2, height // 2, min(width, height) // 3
        d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(250, 250, 245), outline=(120, 90, 60), width=6)
        for _ in range(60):
            x, y = rnd.randint(cx - r // 2, cx + r // 2), rnd.randint(cy - r // 2, cy + r // 2)
            s = rnd.randint(8, 30)
            d.ellipse((x, y, x + s, y + s), fill=(rnd.randint(150, 240), rnd.randint(40, 160), rnd.randint(20, 80)))
    buf = io.BytesIO()
    im.save(buf, fmt)
    return buf.getvalue()


@pytest.fixture
def photo() -> Callable[..., bytes]:
    return make_photo


class ChatDriver:
    """Drives the mock chat over HTTP the way a shop would, stepping the chat worker in between."""

    def __init__(self, client: TestClient, conn, workers: Workers, shop: str = "shop-a") -> None:
        self.client, self.conn, self.workers, self.shop = client, conn, workers, shop
        self._n = 0

    def _eid(self) -> str:
        self._n += 1
        return f"{self.shop}-t{self._n}"

    def send_photo(self, data: bytes) -> None:
        self.client.post(
            f"/chat/{self.shop}/photo", data={"event_id": self._eid()}, files={"photo": ("dish.jpg", data, "image/jpeg")}
        )
        self.workers.drain_chat(self.conn)

    def send_text(self, text: str) -> None:
        self.client.post(f"/chat/{self.shop}/text", data={"text": text, "event_id": self._eid()})
        self.workers.drain_chat(self.conn)

    def messages(self) -> list[dict]:
        return list_messages(self.conn, self.shop)

    def last_text(self) -> str:
        return self.messages()[-1].get("text") or ""

    def tap(self, label_prefix: str, *, event_id: str | None = None) -> None:
        """Tap the most recent button whose label starts with label_prefix."""
        for m in reversed(self.messages()):
            if m["kind"] != "buttons":
                continue
            for i, b in enumerate(m["buttons"], start=1):
                if b["label"].startswith(label_prefix):
                    form = {"event_id": event_id or f"pb-{m['id']}-{i}", "action": b["action"], "label": b["label"]}
                    if b["job_id"] is not None:
                        form["job_id"] = str(b["job_id"])
                    if b["value"] is not None:
                        form["value"] = b["value"]
                    self.client.post(f"/chat/{self.shop}/postback", data=form)
                    self.workers.drain_chat(self.conn)
                    return
        raise AssertionError(f"no button starting with {label_prefix!r}")


@pytest.fixture
def chat(client, conn, workers) -> ChatDriver:
    return ChatDriver(client, conn, workers)
