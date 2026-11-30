from fastapi.testclient import TestClient
from pydantic import SecretStr

from jaew_lite import credits
from jaew_lite.jobs import get_job
from jaew_lite.main import create_app
from jaew_lite.runtime import review_before_send


def _confirmed_job(chat, photo):
    chat.send_photo(photo())
    chat.tap("Wooden")
    chat.tap("Image only")
    chat.tap("Confirm")
    return chat.conn.execute("SELECT id FROM jobs ORDER BY id DESC LIMIT 1").fetchone()["id"]


def test_admin_pages_render(client, chat, photo, workers, conn):
    job_id = _confirmed_job(chat, photo)
    workers.drain_generation(conn)
    for url in ["/admin/jobs", "/admin/jobs?state=DELIVERED", f"/admin/jobs/{job_id}", "/admin/credits", "/admin/settings"]:
        r = client.get(url)
        assert r.status_code == 200, url
    assert "DELIVERED" in client.get(f"/admin/jobs/{job_id}").text
    assert client.get("/admin/jobs?state=NOPE").status_code == 400


def test_grant_requires_reason_and_is_idempotent_per_form(client, conn):
    form = {"shop_id": "shop-z", "amount": "5", "reason": "", "form_token": "tok-12345678"}
    r = client.post("/admin/credits/grant", data=form, follow_redirects=False)
    assert r.status_code in (303, 422)
    assert credits.balance(conn, "shop-z").available == 0

    form["reason"] = "demo walkthrough"
    client.post("/admin/credits/grant", data=form)
    client.post("/admin/credits/grant", data=form)  # double submit of the same form
    assert credits.balance(conn, "shop-z").available == 5
    entry = credits.ledger_for(conn, shop_id="shop-z")[0]
    assert (entry["entry_type"], entry["actor"], entry["reason"]) == ("GRANT", "admin:admin", "demo walkthrough")


def test_review_switch_and_qc_approve(client, chat, photo, workers, conn, settings):
    client.post("/admin/settings/review-before-send", data={"on": "1"})
    assert review_before_send(conn, settings) is True
    job_id = _confirmed_job(chat, photo)
    workers.drain_generation(conn)
    assert get_job(conn, job_id).state == "QC_PENDING"
    assert "Approve" in client.get(f"/admin/jobs/{job_id}").text

    client.post(f"/admin/jobs/{job_id}/qc-approve")
    assert get_job(conn, job_id).state == "DELIVERED"
    assert [e["entry_type"] for e in credits.ledger_for(conn, job_id=job_id)] == ["RESERVE", "CONSUME"]
    assert chat.messages()[-1]["kind"] == "image"
    # Approving twice is refused.
    assert client.post(f"/admin/jobs/{job_id}/qc-approve").status_code == 409

    client.post("/admin/settings/review-before-send", data={"on": "0"})
    assert review_before_send(conn, settings) is False


def test_qc_reject_refunds(client, chat, photo, workers, conn):
    client.post("/admin/settings/review-before-send", data={"on": "1"})
    job_id = _confirmed_job(chat, photo)
    workers.drain_generation(conn)
    client.post(f"/admin/jobs/{job_id}/qc-reject", data={"reason": "dish looks altered"})
    job = get_job(conn, job_id)
    assert job.state == "FAILED" and "dish looks altered" in job.error
    assert [e["entry_type"] for e in credits.ledger_for(conn, job_id=job_id)] == ["RESERVE", "RELEASE"]


def test_admin_basic_auth_when_password_set(settings):
    s = settings.model_copy(update={"admin_password": SecretStr("local-test-only")})
    with TestClient(create_app(s)) as c:
        assert c.get("/admin/jobs").status_code == 401
        assert c.get("/admin/jobs", auth=("admin", "wrong")).status_code == 401
        assert c.get("/admin/jobs", auth=("admin", "local-test-only")).status_code == 200
        assert c.get("/chat/demo-shop").status_code == 200  # the shop-facing chat is not behind admin auth
