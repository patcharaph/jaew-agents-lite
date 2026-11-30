import base64
import sqlite3
import time

import pytest
from fastapi.testclient import TestClient

from jaew_lite.db import connect, connect_readonly, now_iso
from jaew_lite.main import create_app
from jaew_lite.media import MediaStore
from jaew_lite.messages import list_messages
from jaew_lite.queue import MAX_EVENT_ATTEMPTS, claim_next_event, enqueue_event


def _events(conn):
    return conn.execute("SELECT * FROM events ORDER BY id").fetchall()


def test_webhook_intake_is_idempotent(client, conn):
    body = {"event_id": "evt-1", "shop_id": "shop-a", "type": "text", "text": "hello"}
    r1 = client.post("/webhook/events", json=body).json()
    r2 = client.post("/webhook/events", json=body).json()
    assert r1 == {"accepted": True, "duplicate": False}
    assert r2 == {"accepted": False, "duplicate": True}
    assert len(_events(conn)) == 1
    assert [m["text"] for m in list_messages(conn, "shop-a")] == ["hello"]


def test_webhook_rejects_bad_shop_id(client):
    r = client.post("/webhook/events", json={"event_id": "e", "shop_id": "../x", "type": "text", "text": "hi"})
    assert r.status_code == 400


def test_mock_chat_text_is_acknowledged_by_worker(client, conn, workers):
    client.post("/chat/shop-a/text", data={"text": "hi there", "event_id": "form-1"})
    assert _events(conn)[0]["status"] == "QUEUED"
    assert workers.drain_chat(conn) == 1
    msgs = list_messages(conn, "shop-a")
    assert [(m["direction"], m["text"]) for m in msgs] == [
        ("in", "hi there"),
        ("out", "Got your message: hi there"),
    ]
    assert _events(conn)[0]["status"] == "DONE"
    page = client.get("/chat/shop-a").text
    assert "Got your message: hi there" in page


def test_mock_chat_photo_upload_is_enqueued_and_served(client, conn, workers, settings):
    client.post(
        "/chat/shop-a/photo",
        data={"event_id": "form-2"},
        files={"photo": ("dish.jpg", b"fake-bytes", "image/jpeg")},
    )
    ev = _events(conn)[0]
    assert ev["kind"] == "image"
    workers.drain_chat(conn)
    msgs = list_messages(conn, "shop-a")
    assert msgs[0]["kind"] == "image"
    assert client.get(f"/media/{msgs[0]['media']}").content == b"fake-bytes"


def test_webhook_image_base64(client, conn):
    data = base64.b64encode(b"abc").decode()
    r = client.post("/webhook/events", json={"event_id": "img-1", "shop_id": "s", "type": "image", "image_base64": data})
    assert r.json()["accepted"] is True
    bad = client.post("/webhook/events", json={"event_id": "img-2", "shop_id": "s", "type": "image", "image_base64": "!!"})
    assert bad.status_code == 422


def test_upload_size_cap(client, settings):
    big = b"x" * (settings.max_upload_bytes + 1)
    r = client.post("/chat/shop-a/photo", data={"event_id": "e"}, files={"photo": ("a.jpg", big, "image/jpeg")})
    assert r.status_code == 413


def test_lease_claims_are_exclusive_and_expire(conn):
    for i in range(2):
        enqueue_event(conn, event_id=f"e{i}", shop_id="s", kind="text", payload={"text": str(i)})
    a = claim_next_event(conn, "worker-a", lease_seconds=60)
    b = claim_next_event(conn, "worker-b", lease_seconds=60)
    assert {a.event_id, b.event_id} == {"e0", "e1"}
    assert claim_next_event(conn, "worker-c", lease_seconds=60) is None

    # Simulate worker-a crashing: its lease runs out and the event becomes claimable.
    conn.execute("UPDATE events SET lease_until = ? WHERE event_id = ?", (now_iso(-1), a.event_id))
    again = claim_next_event(conn, "worker-c", lease_seconds=60)
    assert again.event_id == a.event_id and again.attempts == 2


def test_failing_handler_rolls_back_and_eventually_fails(conn, workers, monkeypatch):
    def boom(conn, event, ctx):
        from jaew_lite.messages import reply_text

        reply_text(conn, event.shop_id, "partial reply that must not survive")
        raise RuntimeError("handler bug")

    monkeypatch.setattr("jaew_lite.worker.handle_event", boom)
    enqueue_event(conn, event_id="e", shop_id="s", kind="text", payload={"text": "x"})
    for _ in range(MAX_EVENT_ATTEMPTS):
        assert workers.chat_step(conn) is True
    ev = _events(conn)[0]
    assert ev["status"] == "FAILED" and "handler bug" in ev["error"]
    assert list_messages(conn, "s") == []
    assert workers.chat_step(conn) is False


def test_background_workers_reply_without_manual_steps(settings):
    settings = settings.model_copy(update={"run_workers": True, "worker_poll_seconds": 0.05})
    with TestClient(create_app(settings)) as c:
        c.post("/chat/shop-b/text", data={"text": "ping", "event_id": "bg-1"})
        deadline = time.time() + 5
        conn = connect(settings.database_path)
        try:
            while time.time() < deadline:
                if any(m["direction"] == "out" for m in list_messages(conn, "shop-b")):
                    break
                time.sleep(0.05)
            assert any(m["text"] == "Got your message: ping" for m in list_messages(conn, "shop-b"))
        finally:
            conn.close()


def test_media_store_rejects_path_escape(tmp_path):
    store = MediaStore(tmp_path / "m")
    with pytest.raises(ValueError):
        store.resolve("../secret.txt")


def test_readonly_connection_cannot_write(conn, settings):
    ro = connect_readonly(settings.database_path)
    with pytest.raises(sqlite3.OperationalError):
        ro.execute("INSERT INTO app_meta (key, value) VALUES ('x', 'y')")
    ro.close()

