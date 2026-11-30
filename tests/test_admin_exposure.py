"""/admin must not be public without JAEW_ADMIN_PASSWORD."""

import subprocess
import sys

from fastapi.testclient import TestClient
from pydantic import SecretStr

from jaew_lite.config import Settings
from jaew_lite.main import create_app


def _client(settings, host):
    return TestClient(create_app(settings), client=(host, 50000))


def test_no_password_admin_is_loopback_only(settings):
    with _client(settings, "127.0.0.1") as c:
        assert c.get("/admin/jobs").status_code == 200
        # Through a proxy (even one on localhost): refused.
        assert c.get("/admin/jobs", headers={"X-Forwarded-For": "203.0.113.7"}).status_code == 403
    with _client(settings, "203.0.113.7") as c:
        r = c.get("/admin/approvals")
        assert r.status_code == 403 and "JAEW_ADMIN_PASSWORD" in r.text
        assert c.post("/admin/credits/grant", data={}).status_code == 403
        assert c.get("/chat/demo-shop").status_code == 200  # the shop-facing chat stays public


def test_with_password_remote_admin_needs_basic_auth(settings):
    s = settings.model_copy(update={"admin_password": SecretStr("local-test-only")})
    with _client(s, "203.0.113.7") as c:
        assert c.get("/admin/jobs").status_code == 401
        assert c.get("/admin/jobs", auth=("admin", "local-test-only")).status_code == 200


def test_blank_password_from_env_example_means_unset(monkeypatch, tmp_path):
    monkeypatch.setenv("JAEW_ADMIN_PASSWORD", "")
    monkeypatch.setenv("OPENROUTER_API_KEY", "   ")
    s = Settings(_env_file=None, database_path=tmp_path / "x.db")
    assert s.admin_password is None and s.openrouter_api_key is None


def test_server_refuses_public_bind_without_password(tmp_path):
    env = {"JAEW_HOST": "0.0.0.0", "JAEW_ADMIN_PASSWORD": "", "JAEW_DATABASE_PATH": str(tmp_path / "x.db"),
           "PATH": "", "SYSTEMROOT": __import__("os").environ.get("SYSTEMROOT", "")}
    r = subprocess.run([sys.executable, "-m", "jaew_lite"], env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode != 0 and "JAEW_ADMIN_PASSWORD" in r.stderr
