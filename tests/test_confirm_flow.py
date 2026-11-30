from jaew_lite import credits
from jaew_lite.bot import parse_fields
from jaew_lite.jobs import get_job
from jaew_lite.pricing import DEMO_TRIAL_GRANT, STYLES


def _jobs(conn):
    return conn.execute("SELECT * FROM jobs ORDER BY id").fetchall()


def test_bad_photo_is_rejected_without_creating_a_job(chat, conn, photo):
    chat.send_photo(b"not an image")
    assert "couldn't open" in chat.last_text()
    chat.send_photo(photo(300, 200))
    assert "too small" in chat.last_text()
    chat.send_photo(photo(800, 600, blank=True))
    assert "blank" in chat.last_text()
    assert _jobs(conn) == []
    assert credits.ledger_for(conn, shop_id="shop-a") == []  # no trial for rejected photos


def test_image_only_flow_reaches_queued_with_reservation(chat, conn, photo):
    chat.send_photo(photo())
    texts = [m.get("text") for m in chat.messages()]
    assert any(f"{DEMO_TRIAL_GRANT} demo credits" in (t or "") for t in texts)
    assert _jobs(conn)[0]["state"] == "DRAFT"

    chat.tap("Wooden table")
    chat.tap("Image only")
    job = get_job(conn, _jobs(conn)[0]["id"])
    assert job.state == "AWAITING_CONFIRM" and job.cost == STYLES["wood"].cost
    assert "Nothing is generated until you confirm" in chat.last_text()
    # No credits move before confirm.
    assert credits.balance(conn, "shop-a").held == 0

    chat.tap("Confirm")
    job = get_job(conn, job.id)
    assert job.state == "QUEUED"
    assert credits.balance(conn, "shop-a") == credits.Balance(DEMO_TRIAL_GRANT - job.cost, job.cost)


def test_double_tap_confirm_reserves_once(chat, conn, photo):
    chat.send_photo(photo())
    chat.tap("Bright")
    chat.tap("Image only")
    chat.tap("Confirm")
    # Same button again (same deterministic event id): deduplicated at intake.
    chat.tap("Confirm")
    # A different event for the same job (e.g. a re-sent confirm): handled by state + ledger key.
    chat.tap("Confirm", event_id="another-confirm-event")
    job_id = _jobs(conn)[0]["id"]
    assert [r["entry_type"] for r in credits.ledger_for(conn, job_id=job_id)] == ["RESERVE"]
    assert "won't be charged twice" in chat.last_text()


def test_add_text_uses_only_confirmed_fields(chat, conn, photo):
    chat.send_photo(photo())
    chat.tap("Street")
    chat.tap("Add text")
    chat.send_text("Baan Somtum | Som tam Thai | 60 baht")
    job = get_job(conn, _jobs(conn)[0]["id"])
    assert job.state == "AWAITING_CONFIRM"
    assert job.confirmed_fields() == {
        "shop_name": "Baan Somtum",
        "menu_name": "Som tam Thai",
        "price_text": "60 baht",
    }
    assert "Baan Somtum · Som tam Thai · 60 baht" in chat.last_text()


def test_insufficient_credits_keeps_job_awaiting_confirm(chat, conn, photo):
    # Spend the trial down with confirmed jobs.
    for _ in range(3):
        chat.send_photo(photo())
        chat.tap("Wooden")
        chat.tap("Image only")
        chat.tap("Confirm")
    assert credits.balance(conn, "shop-a").available == DEMO_TRIAL_GRANT - 9
    chat.send_photo(photo())
    chat.tap("Wooden")
    chat.tap("Image only")
    chat.tap("Confirm")
    assert "Not enough credits" in chat.last_text()
    assert _jobs(conn)[-1]["state"] == "AWAITING_CONFIRM"


def test_cancel_and_new_photo_replaces_draft(chat, conn, photo):
    chat.send_photo(photo())
    chat.send_photo(photo())
    states = [j["state"] for j in _jobs(conn)]
    assert states == ["CANCELLED", "DRAFT"]
    chat.tap("Cancel")
    assert _jobs(conn)[-1]["state"] == "CANCELLED"
    assert "No credits were used" in chat.last_text()


def test_credits_command(chat, photo):
    chat.send_text("credits")
    assert "You have 0 demo credits" in chat.last_text()
    chat.send_photo(photo())
    chat.send_text("เครดิต")
    assert f"You have {DEMO_TRIAL_GRANT} demo credits" in chat.last_text()


def test_buttons_for_another_shop_are_ignored(chat, client, conn, workers, photo):
    chat.send_photo(photo())
    job_id = _jobs(conn)[0]["id"]
    client.post("/chat/shop-x/postback", data={"event_id": "evil", "action": "cancel", "job_id": str(job_id)})
    workers.drain_chat(conn)
    assert get_job(conn, job_id).state == "DRAFT"


def test_parse_fields():
    assert parse_fields("A | B | C") == {"shop_name": "A", "menu_name": "B", "price_text": "C"}
    assert parse_fields("Only shop") == {"shop_name": "Only shop", "menu_name": None, "price_text": None}
    assert parse_fields(" | | ") is None
    assert parse_fields("a|b|c|d") is None
    assert parse_fields("x" * 41) is None
