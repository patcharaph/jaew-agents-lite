"""Mock chat (stand-in for LINE) and the webhook-style intake endpoint.

Both write into the same `events` table through `intake.receive_event`, exactly as a
real LINE webhook handler would. Nothing here calls a model or touches credits.
"""

from __future__ import annotations

import base64
import binascii
import sqlite3
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from pydantic import BaseModel, Field

from jaew_lite.config import Settings
from jaew_lite.deps import check_shop_id, get_conn, get_media, get_settings, templates
from jaew_lite.intake import receive_event
from jaew_lite.media import MediaStore
from jaew_lite.messages import list_messages
from jaew_lite.queue import new_event_id

router = APIRouter()

Conn = Annotated[sqlite3.Connection, Depends(get_conn)]
Media = Annotated[MediaStore, Depends(get_media)]
AppSettings = Annotated[Settings, Depends(get_settings)]

DEFAULT_SHOP = "demo-shop"


def _to_chat(shop_id: str) -> RedirectResponse:
    return RedirectResponse(f"/chat/{shop_id}", status_code=303)


@router.get("/", include_in_schema=False)
@router.get("/chat", include_in_schema=False)
def chat_index() -> RedirectResponse:
    return _to_chat(DEFAULT_SHOP)


@router.get("/chat/{shop_id}", response_class=HTMLResponse)
def chat_page(request: Request, shop_id: str, conn: Conn) -> HTMLResponse:
    check_shop_id(shop_id)
    return templates.TemplateResponse(
        request,
        "chat.html",
        {"shop_id": shop_id, "messages": list_messages(conn, shop_id), "form_event_id": new_event_id()},
    )


@router.get("/chat/{shop_id}/feed", response_class=HTMLResponse)
def chat_feed(request: Request, shop_id: str, conn: Conn) -> HTMLResponse:
    check_shop_id(shop_id)
    return templates.TemplateResponse(
        request, "_feed.html", {"shop_id": shop_id, "messages": list_messages(conn, shop_id)}
    )


@router.post("/chat/{shop_id}/text")
def chat_text(
    shop_id: str,
    conn: Conn,
    text: Annotated[str, Form(max_length=500)],
    event_id: Annotated[str, Form(max_length=64)],
) -> RedirectResponse:
    check_shop_id(shop_id)
    if text.strip():
        receive_event(conn, event_id=event_id, shop_id=shop_id, kind="text", payload={"text": text.strip()})
    return _to_chat(shop_id)


@router.post("/chat/{shop_id}/photo")
async def chat_photo(
    shop_id: str,
    conn: Conn,
    media: Media,
    settings: AppSettings,
    photo: UploadFile,
    event_id: Annotated[str, Form(max_length=64)],
) -> RedirectResponse:
    check_shop_id(shop_id)
    data = await photo.read(settings.max_upload_bytes + 1)
    if len(data) > settings.max_upload_bytes:
        raise HTTPException(status_code=413, detail="photo too large")
    if data:
        ext = (photo.filename or "").rsplit(".", 1)[-1] if "." in (photo.filename or "") else "bin"
        key = media.save("uploads", data, ext)
        receive_event(conn, event_id=event_id, shop_id=shop_id, kind="image", payload={"media": key})
    return _to_chat(shop_id)


@router.post("/chat/{shop_id}/postback")
def chat_postback(
    shop_id: str,
    conn: Conn,
    event_id: Annotated[str, Form(max_length=64)],
    action: Annotated[str, Form(max_length=40)],
    label: Annotated[str, Form(max_length=80)] = "",
    job_id: Annotated[int | None, Form()] = None,
    value: Annotated[str | None, Form(max_length=80)] = None,
) -> RedirectResponse:
    check_shop_id(shop_id)
    receive_event(
        conn,
        event_id=event_id,
        shop_id=shop_id,
        kind="postback",
        payload={"action": action, "label": label, "job_id": job_id, "value": value},
    )
    return _to_chat(shop_id)


class WebhookEvent(BaseModel):
    event_id: str = Field(min_length=1, max_length=64)
    shop_id: str
    type: Literal["text", "image", "postback"]
    text: str | None = Field(default=None, max_length=500)
    image_base64: str | None = None
    action: str | None = Field(default=None, max_length=40)
    job_id: int | None = None
    value: str | None = Field(default=None, max_length=80)


@router.post("/webhook/events")
def webhook_event(body: WebhookEvent, conn: Conn, media: Media, settings: AppSettings) -> dict:
    """LINE-webhook-shaped intake for scripts and tests. Idempotent on event_id."""
    check_shop_id(body.shop_id)
    if body.type == "text":
        payload: dict = {"text": (body.text or "").strip()}
    elif body.type == "postback":
        if not body.action:
            raise HTTPException(status_code=422, detail="postback needs action")
        payload = {"action": body.action, "label": body.action, "job_id": body.job_id, "value": body.value}
    else:
        try:
            data = base64.b64decode(body.image_base64 or "", validate=True)
        except binascii.Error as exc:
            raise HTTPException(status_code=422, detail="image_base64 is not valid base64") from exc
        if not data or len(data) > settings.max_upload_bytes:
            raise HTTPException(status_code=422, detail="image missing or too large")
        payload = {"media": media.save("uploads", data, "bin")}
    accepted = receive_event(conn, event_id=body.event_id, shop_id=body.shop_id, kind=body.type, payload=payload)
    return {"accepted": accepted, "duplicate": not accepted}


@router.get("/media/{key:path}", include_in_schema=False)
def media_file(key: str, media: Media) -> FileResponse:
    try:
        path = media.resolve(key)
    except ValueError as exc:
        raise HTTPException(status_code=404) from exc
    if not path.is_file():
        raise HTTPException(status_code=404)
    return FileResponse(path)
