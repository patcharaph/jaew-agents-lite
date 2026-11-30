from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from jaew_lite.config import Settings
from jaew_lite.main import create_app


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    # _env_file=None: tests never read a developer's local .env
    return Settings(_env_file=None, database_path=tmp_path / "test.db")


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(settings)) as c:
        yield c
