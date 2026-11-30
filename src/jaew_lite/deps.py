"""Shared FastAPI dependencies."""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterator
from pathlib import Path

from fastapi import HTTPException, Request
from fastapi.templating import Jinja2Templates

from jaew_lite.config import Settings
from jaew_lite.db import connect
from jaew_lite.media import MediaStore

templates = Jinja2Templates(directory=Path(__file__).parent / "templates")

SHOP_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_media(request: Request) -> MediaStore:
    return request.app.state.media


def get_conn(request: Request) -> Iterator[sqlite3.Connection]:
    conn = connect(request.app.state.settings.database_path)
    try:
        yield conn
    finally:
        conn.close()


def check_shop_id(shop_id: str) -> str:
    if not SHOP_ID_RE.fullmatch(shop_id):
        raise HTTPException(status_code=400, detail="shop_id must be lowercase letters, digits or '-'")
    return shop_id
