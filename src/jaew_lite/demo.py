"""`python -m jaew_lite.demo`: seed a local database with a short, realistic story.

1. A shop sends a (synthetic) dish photo, picks a style, adds its own text, and confirms.
   The job is delivered and the credits are captured.
2. A second shop's job hits an *uncertain* AI outcome. It is not retried, the credits are
   released, and it is flagged for a human.
3. The agent team runs. Monitor, Content and Ops drafts land in the approval queue,
   and nothing is sent.

Then open the mock chat and the admin pages to look around. Uses the mock provider
only, with no network and no keys. Synthetic images only, never real shop photos.
"""

from __future__ import annotations

import io
import json
import random

from PIL import Image, ImageDraw

from jaew_lite.agents import run_agents
from jaew_lite.config import Settings, get_settings
from jaew_lite.db import connect, init_db
from jaew_lite.intake import receive_event
from jaew_lite.media import MediaStore
from jaew_lite.providers import MockImageEditor, MockTextModel, Providers
from jaew_lite.queue import new_event_id
from jaew_lite.worker import Workers


def synthetic_dish(seed: int, width: int = 900, height: int = 700) -> bytes:
    rnd = random.Random(seed)
    im = Image.new("RGB", (width, height), (232, 222, 200))
    d = ImageDraw.Draw(im)
    cx, cy, r = width // 2, height // 2, min(width, height) // 3
    d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(250, 250, 244), outline=(110, 80, 50), width=8)
    for _ in range(90):
        x, y = rnd.randint(cx - r // 2, cx + r // 2), rnd.randint(cy - r // 2, cy + r // 2)
        s = rnd.randint(10, 34)
        d.ellipse((x, y, x + s, y + s), fill=(rnd.randint(120, 240), rnd.randint(60, 180), rnd.randint(20, 90)))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=90)
    return buf.getvalue()


class _Shop:
    def __init__(self, conn, media: MediaStore, workers: Workers, shop_id: str) -> None:
        self.conn, self.media, self.workers, self.shop = conn, media, workers, shop_id

    def photo(self, data: bytes) -> None:
        key = self.media.save("uploads", data, "jpg")
        receive_event(self.conn, event_id=new_event_id(), shop_id=self.shop, kind="image", payload={"media": key})
        self.workers.drain_chat(self.conn)

    def text(self, text: str) -> None:
        receive_event(self.conn, event_id=new_event_id(), shop_id=self.shop, kind="text", payload={"text": text})
        self.workers.drain_chat(self.conn)

    def tap(self, label_prefix: str) -> None:
        row = self.conn.execute(
            "SELECT id, body FROM messages WHERE shop_id = ? AND kind = 'buttons' ORDER BY id DESC LIMIT 1",
            (self.shop,),
        ).fetchone()
        for i, b in enumerate(json.loads(row["body"])["buttons"], start=1):
            if b["label"].startswith(label_prefix):
                receive_event(
                    self.conn,
                    event_id=f"pb-{row['id']}-{i}",
                    shop_id=self.shop,
                    kind="postback",
                    payload={"action": b["action"], "label": b["label"], "job_id": b["job_id"], "value": b["value"]},
                )
                self.workers.drain_chat(self.conn)
                return
        raise RuntimeError(f"no button {label_prefix!r}")


def seed(settings: Settings) -> dict[str, int]:
    init_db(settings.database_path)
    conn = connect(settings.database_path)
    media = MediaStore(settings.media_dir)
    ok = Workers(settings, Providers(MockImageEditor(), MockTextModel()))
    flaky = Workers(settings, Providers(MockImageEditor(failure="uncertain"), MockTextModel()))
    try:
        a = _Shop(conn, media, ok, "demo-shop")
        a.photo(synthetic_dish(1))
        a.tap("Wooden table")
        a.tap("Add text")
        a.text("Baan Somtum | Som tam Thai | 60 baht")
        a.tap("Confirm")
        ok.drain_generation(conn)

        b = _Shop(conn, media, flaky, "noodle-corner")
        b.photo(synthetic_dish(2))
        b.tap("Bright")
        b.tap("Image only")
        b.tap("Confirm")
        flaky.drain_generation(conn)
    finally:
        conn.close()

    summary = run_agents(settings)
    return {"drafted": len(summary.drafted)}


def main() -> None:
    settings = get_settings()
    result = seed(settings)
    print("Seeded:")
    print("  demo-shop      photo -> Wooden table + text -> confirmed -> DELIVERED (credits captured)")
    print("  noodle-corner  photo -> Bright -> confirmed -> uncertain AI outcome -> FAILED, credits released, flagged")
    print(f"  agents         drafted {result['drafted']} item(s) into the approval queue (nothing sent)")
    print()
    print("Start the app (python -m jaew_lite) and open:")
    print("  http://127.0.0.1:8000/chat/demo-shop      mock chat")
    print("  http://127.0.0.1:8000/admin/approvals     approve / reject agent drafts")
    print("  http://127.0.0.1:8000/admin/activity      what each agent did")


if __name__ == "__main__":
    main()
