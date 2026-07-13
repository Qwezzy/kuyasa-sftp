"""Integration test fixtures — in-memory DB + FastAPI TestClient."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.config import KUYASA_API_SECRET
from app.db import get_db
from app.main import create_app
from app.seed_data import seed_database
from tests.helpers import make_memory_db


@pytest.fixture()
def db():
    session, _ = make_memory_db()
    yield session
    session.close()


@pytest.fixture()
def seeded_db(db):
    seed_database(db, passphrase="test-passphrase-for-dev")
    return db


@pytest.fixture()
def auth_headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {KUYASA_API_SECRET}"}


@pytest.fixture()
def api_client(db, auth_headers):
    application = create_app(start_scheduler=False)

    def override_get_db():
        try:
            yield db
        finally:
            pass

    application.dependency_overrides[get_db] = override_get_db

    with TestClient(application) as client:
        client.headers.update(auth_headers)
        yield client

    application.dependency_overrides.clear()


@pytest.fixture()
def seeded_client(seeded_db, auth_headers):
    application = create_app(start_scheduler=False)

    def override_get_db():
        try:
            yield seeded_db
        finally:
            pass

    application.dependency_overrides[get_db] = override_get_db

    with TestClient(application) as client:
        client.headers.update(auth_headers)
        yield client

    application.dependency_overrides.clear()