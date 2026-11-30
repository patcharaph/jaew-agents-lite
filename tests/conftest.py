from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from jaew_lite.config import Settings
from jaew_lite.db import connect, init_db
from jaew_lite.main import create_app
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
    with TestClient(create_app(settings)) as c:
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
