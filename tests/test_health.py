from jaew_lite.db import MIGRATIONS


def test_healthz_ok_and_db_migrated(client, settings):
    resp = client.get("/healthz")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["db"] == "ok"
    assert body["schema_version"] == max(v for v, _ in MIGRATIONS)
    assert body["ai_provider"] == "mock"
    assert body["review_before_send"] is False
    assert settings.database_path.exists()


def test_healthz_does_not_leak_api_key(tmp_path):
    from fastapi.testclient import TestClient

    from jaew_lite.config import Settings
    from jaew_lite.main import create_app

    fake = "placeholder-not-a-real-key"
    s = Settings(
        _env_file=None,
        database_path=tmp_path / "t.db",
        media_dir=tmp_path / "m",
        run_workers=False,
        openrouter_api_key=fake,
    )
    with TestClient(create_app(s)) as c:
        assert fake not in c.get("/healthz").text
    assert fake not in repr(s)
