import io
import threading

import httpx
import pytest
from PIL import Image
from pydantic import SecretStr

from jaew_lite import credits
from jaew_lite.db import now_iso
from jaew_lite.images import TARGET_SIZE
from jaew_lite.jobs import get_job
from jaew_lite.pricing import DEMO_TRIAL_GRANT, STYLES
from jaew_lite.providers import (
    MockImageEditor,
    MockTextModel,
    OpenRouterClient,
    OpenRouterImageEditor,
    ProviderError,
    Providers,
    UncertainOutcome,
    build_providers,
    caption_is_grounded,
)
from jaew_lite.runtime import set_review_before_send
from jaew_lite.worker import Workers


class ScriptedEditor:
    """Fake ImageEditor that follows a script of outcomes, then succeeds via the mock."""

    name = "scripted"

    def __init__(self, *script: Exception | bytes) -> None:
        self.script = list(script)
        self.calls = 0
        self._mock = MockImageEditor()

    def edit(self, image, style):
        self.calls += 1
        if self.script:
            step = self.script.pop(0)
            if isinstance(step, Exception):
                raise step
            return step
        return self._mock.edit(image, style)


class FailingText:
    name = "failing"

    def caption(self, fields, style):
        raise RuntimeError("caption service down")


def _confirm_one(chat, photo, style="Wooden", add_text: str | None = None):
    chat.send_photo(photo())
    chat.tap(style)
    if add_text is None:
        chat.tap("Image only")
    else:
        chat.tap("Add text")
        chat.send_text(add_text)
    chat.tap("Confirm")
    return chat.conn.execute("SELECT id FROM jobs ORDER BY id DESC LIMIT 1").fetchone()["id"]


def _with(chat, settings, editor=None, text=None) -> Workers:
    w = Workers(settings, Providers(editor or MockImageEditor(), text or MockTextModel()))
    chat.workers = w
    return w


def _ledger(conn, job_id):
    return [r["entry_type"] for r in credits.ledger_for(conn, job_id=job_id)]


def _flags(conn, job_id):
    return [r["kind"] for r in conn.execute("SELECT kind FROM flags WHERE job_id = ?", (job_id,))]


# ---- happy path -----------------------------------------------------------


def test_full_flow_with_mock_provider_delivers_and_captures(chat, conn, photo, workers, client):
    job_id = _confirm_one(chat, photo, add_text="Baan Somtum | Som tam Thai | 60 baht")
    assert workers.generation_step(conn) is True

    job = get_job(conn, job_id)
    assert job.state == "DELIVERED"
    assert _ledger(conn, job_id) == ["RESERVE", "CONSUME"]
    cost = STYLES["wood"].cost
    assert credits.balance(conn, "shop-a") == credits.Balance(DEMO_TRIAL_GRANT - cost, 0)

    last = chat.messages()[-1]
    assert last["kind"] == "image" and last["media"] == job.output_media
    assert last["text"] == "Som tam Thai at Baan Somtum · 60 baht"  # confirmed fields only
    img = client.get(f"/media/{job.output_media}")
    assert img.status_code == 200
    with Image.open(io.BytesIO(img.content)) as im:
        assert im.size == TARGET_SIZE
    assert workers.generation_step(conn) is False  # nothing left


def test_image_only_has_no_caption_and_no_text(chat, conn, photo, workers):
    job_id = _confirm_one(chat, photo, style="Bright")
    workers.drain_generation(conn)
    job = get_job(conn, job_id)
    assert job.state == "DELIVERED" and job.caption is None
    assert chat.messages()[-1]["text"] is None


def test_no_model_call_before_confirm(chat, conn, photo, settings):
    editor = ScriptedEditor()
    w = _with(chat, settings, editor)
    chat.send_photo(photo())
    chat.tap("Wooden")
    chat.tap("Image only")  # AWAITING_CONFIRM, not confirmed
    assert w.generation_step(conn) is False
    assert editor.calls == 0


# ---- retries and failures ---------------------------------------------------


def test_known_failure_is_retried_once_then_succeeds(chat, conn, photo, settings):
    editor = ScriptedEditor(ProviderError("503"))
    w = _with(chat, settings, editor)
    job_id = _confirm_one(chat, photo)
    w.generation_step(conn)
    assert editor.calls == 2
    assert get_job(conn, job_id).state == "DELIVERED"
    assert _ledger(conn, job_id) == ["RESERVE", "CONSUME"]


def test_known_failure_twice_fails_and_refunds(chat, conn, photo, settings):
    editor = ScriptedEditor(ProviderError("503"), ProviderError("503 again"))
    w = _with(chat, settings, editor)
    job_id = _confirm_one(chat, photo)
    w.generation_step(conn)
    job = get_job(conn, job_id)
    assert editor.calls == 2
    assert job.state == "FAILED" and job.needs_human == 0
    assert _ledger(conn, job_id) == ["RESERVE", "RELEASE"]
    assert credits.balance(conn, "shop-a") == credits.Balance(DEMO_TRIAL_GRANT, 0)
    assert "credits have been returned" in chat.last_text()
    assert _flags(conn, job_id) == ["provider_error"]


def test_non_retryable_known_failure_is_not_retried(chat, conn, photo, settings):
    editor = ScriptedEditor(ProviderError("400 bad request", retryable=False))
    w = _with(chat, settings, editor)
    job_id = _confirm_one(chat, photo)
    w.generation_step(conn)
    assert editor.calls == 1
    assert get_job(conn, job_id).state == "FAILED"


def test_uncertain_outcome_is_not_retried_blindly(chat, conn, photo, settings):
    editor = ScriptedEditor(UncertainOutcome("read timeout after request was sent"))
    w = _with(chat, settings, editor)
    job_id = _confirm_one(chat, photo)
    w.generation_step(conn)
    job = get_job(conn, job_id)
    assert editor.calls == 1  # exactly one call: no blind retry
    assert job.state == "FAILED" and job.needs_human == 1
    assert "uncertain" in job.error
    assert _ledger(conn, job_id) == ["RESERVE", "RELEASE"]
    assert _flags(conn, job_id) == ["uncertain_outcome"]
    assert w.generation_step(conn) is False  # and it is not picked up again


def test_blank_output_fails_auto_check_and_refunds(chat, conn, photo, settings):
    blank = io.BytesIO()
    Image.new("RGB", (1200, 1500), (255, 255, 255)).save(blank, "PNG")
    w = _with(chat, settings, ScriptedEditor(blank.getvalue()))
    job_id = _confirm_one(chat, photo)
    w.generation_step(conn)
    job = get_job(conn, job_id)
    assert job.state == "FAILED" and "blank" in job.error
    assert _ledger(conn, job_id) == ["RESERVE", "RELEASE"]
    assert _flags(conn, job_id) == ["qc_failed"]


def test_caption_failure_still_delivers_image(chat, conn, photo, settings):
    w = _with(chat, settings, text=FailingText())
    job_id = _confirm_one(chat, photo, add_text="Shop | Menu | 50")
    w.generation_step(conn)
    job = get_job(conn, job_id)
    assert job.state == "DELIVERED" and job.caption is None
    assert chat.messages()[-1]["kind"] == "image"


def test_ungrounded_caption_is_dropped(chat, conn, photo, settings):
    class Inventive:
        name = "inventive"

        def caption(self, fields, style):
            return "Best som tam in town, now 20% off!"

    w = _with(chat, settings, text=Inventive())
    job_id = _confirm_one(chat, photo, add_text="Shop | Som tam | 50 baht")
    w.generation_step(conn)
    assert get_job(conn, job_id).caption is None
    assert caption_is_grounded("Som tam · 50 baht", {"price_text": "50 baht"})
    assert not caption_is_grounded("Som tam · 45 baht", {"price_text": "50 baht"})


def test_unexpected_crash_fails_job_and_releases(chat, conn, photo, settings):
    w = _with(chat, settings, ScriptedEditor(RuntimeError("bug in provider adapter")))
    job_id = _confirm_one(chat, photo)
    w.generation_step(conn)
    job = get_job(conn, job_id)
    assert job.state == "FAILED" and job.needs_human == 1
    assert _ledger(conn, job_id) == ["RESERVE", "RELEASE"]


def test_stale_generating_lease_is_failed_for_human_not_rerun(chat, conn, photo, settings):
    editor = ScriptedEditor()
    w = _with(chat, settings, editor)
    job_id = _confirm_one(chat, photo)
    # Simulate a worker that claimed the job and died mid-call.
    conn.execute(
        "UPDATE jobs SET state = 'GENERATING', lease_owner = 'dead', lease_until = ? WHERE id = ?",
        (now_iso(-5), job_id),
    )
    assert w.generation_step(conn) is False
    job = get_job(conn, job_id)
    assert job.state == "FAILED" and job.needs_human == 1
    assert editor.calls == 0
    assert _flags(conn, job_id) == ["stale_lease"]
    assert _ledger(conn, job_id) == ["RESERVE", "RELEASE"]


# ---- review-before-send ----------------------------------------------------


def test_review_before_send_holds_job_with_credits_reserved(chat, conn, photo, workers, settings):
    set_review_before_send(conn, True)
    job_id = _confirm_one(chat, photo)
    workers.generation_step(conn)
    job = get_job(conn, job_id)
    assert job.state == "QC_PENDING" and job.output_media
    assert _ledger(conn, job_id) == ["RESERVE"]
    assert not any(m["kind"] == "image" and m["direction"] == "out" for m in chat.messages())


# ---- the two loops ------------------------------------------------------------


def test_slow_generation_does_not_block_chat_replies(chat, conn, photo, settings):
    started, release = threading.Event(), threading.Event()

    class SlowEditor:
        name = "slow"

        def edit(self, image, style):
            started.set()
            assert release.wait(10)
            return MockImageEditor().edit(image, style)

    w = _with(chat, settings, SlowEditor())
    job_id = _confirm_one(chat, photo)

    from jaew_lite.db import connect

    gen_conn = connect(settings.database_path)
    t = threading.Thread(target=w.generation_step, args=(gen_conn,))
    t.start()
    try:
        assert started.wait(5)
        chat.send_text("credits")  # chat loop runs while the model call is in flight
        assert "demo credits" in chat.last_text()
    finally:
        release.set()
        t.join(10)
        gen_conn.close()
    assert get_job(conn, job_id).state == "DELIVERED"


# ---- provider selection + OpenRouter adapter (no network) ----------------------


def test_openrouter_without_key_falls_back_to_mock(settings):
    s = settings.model_copy(update={"ai_provider": "openrouter", "openrouter_api_key": None})
    assert build_providers(s).name == "mock"


def _router(settings, handler):
    s = settings.model_copy(update={"ai_provider": "openrouter", "openrouter_api_key": SecretStr("test-placeholder")})
    return OpenRouterImageEditor(OpenRouterClient(s, transport=httpx.MockTransport(handler)), "m")


@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        (httpx.ConnectError("refused"), ProviderError),
        (httpx.ReadTimeout("slow"), UncertainOutcome),
        (httpx.RemoteProtocolError("dropped"), UncertainOutcome),
    ],
)
def test_openrouter_transport_errors_are_classified(settings, photo, exc, expected):
    def handler(request):
        raise exc

    with pytest.raises(expected):
        _router(settings, handler).edit(photo(), STYLES["bright"])


def test_openrouter_http_errors_and_success(settings, photo):
    import base64

    png = io.BytesIO()
    Image.new("RGB", (10, 10), (200, 10, 10)).save(png, "PNG")
    data_url = "data:image/png;base64," + base64.b64encode(png.getvalue()).decode()
    seen = {}

    def handler(request: httpx.Request):
        seen["auth"] = request.headers["authorization"]
        return httpx.Response(200, json={"choices": [{"message": {"images": [{"image_url": {"url": data_url}}]}}]})

    assert _router(settings, handler).edit(photo(), STYLES["bright"]) == png.getvalue()
    assert seen["auth"] == "Bearer test-placeholder"

    with pytest.raises(ProviderError) as e503:
        _router(settings, lambda r: httpx.Response(503)).edit(photo(), STYLES["bright"])
    assert e503.value.retryable
    with pytest.raises(ProviderError) as e400:
        _router(settings, lambda r: httpx.Response(400)).edit(photo(), STYLES["bright"])
    assert not e400.value.retryable
