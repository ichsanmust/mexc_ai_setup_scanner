"""Pytest fixtures providing isolated temporary SQLite DB for tests."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.config import settings
from app.core.auth import hash_password
from app.database import Base, get_db
from app.models import User
from app.seed import seed_all
from app.web import dashboard

TEST_AUTH_USERNAME = "test_admin"
TEST_AUTH_PASSWORD = "test-password-123"


@pytest.fixture()
def db_session(tmp_path):
    db_file = tmp_path / "test_scanner.db"
    test_engine = create_engine(
        f"sqlite:///{db_file}",
        connect_args={"check_same_thread": False},
    )
    TestingSessionLocal = sessionmaker(bind=test_engine, autoflush=False, autocommit=False)
    Base.metadata.create_all(bind=test_engine)

    db = TestingSessionLocal()
    seed_all(db)
    db.add(
        User(
            username=TEST_AUTH_USERNAME,
            password_hash=hash_password(TEST_AUTH_PASSWORD),
            is_active=True,
        )
    )
    db.commit()
    try:
        yield db, TestingSessionLocal, test_engine
    finally:
        db.close()
        test_engine.dispose()


@pytest.fixture()
def unauthenticated_api_client(db_session, monkeypatch):
    _, TestingSessionLocal, test_engine = db_session

    monkeypatch.setattr(settings, "auto_start_scheduler", False)
    monkeypatch.setattr(dashboard, "engine", test_engine)
    monkeypatch.setattr(dashboard, "SessionLocal", TestingSessionLocal)

    def override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    dashboard.app.dependency_overrides[get_db] = override_get_db
    with TestClient(dashboard.app) as client:
        yield client
    dashboard.app.dependency_overrides.clear()


@pytest.fixture()
def api_client(unauthenticated_api_client):
    resp = unauthenticated_api_client.post(
        "/api/auth/login",
        json={"username": TEST_AUTH_USERNAME, "password": TEST_AUTH_PASSWORD},
    )
    assert resp.status_code == 200, resp.text
    token = resp.json()["access_token"]
    unauthenticated_api_client.headers["Authorization"] = f"Bearer {token}"
    return unauthenticated_api_client


@pytest.fixture(autouse=True)
def _internal_top_n_pair_mode(monkeypatch):
    """Test lama memakai fake `get_top_pairs`: pakai mode internal TOP_N sebagai default kecuali test mengubahnya.

    Di aplikasi, default-nya AI_AUTOPILOT dan UI/API hanya menerima AI_AUTOPILOT atau CUSTOM.
    """
    monkeypatch.setattr(settings, "pair_selection_mode", "TOP_N")


class RealNetworkBlocked(RuntimeError):
    """Raised instead of a real MEXC request inside tests."""


@pytest.fixture(autouse=True)
def _block_real_mexc_public_http(monkeypatch):
    """Tests must never hit real MEXC (HANDOVER §5 no. 6). Code paths a test forgets to fake (e.g. the
    Position Manager scheduler refreshing a 'stale' mark price) fail fast instead of making a real request
    whose outcome depends on the network and the live price. Tests that inject their own client
    (`client._client = ...`) or fake higher-level methods are unaffected."""
    import httpx

    from app.scanner.mexc_public import MexcPublicClient

    def _handler(request):
        raise RealNetworkBlocked(f"Real MEXC call blocked in tests: {request.url}")

    def _build_blocked_client(self):
        return httpx.AsyncClient(base_url="http://mexc-blocked.test", transport=httpx.MockTransport(_handler))

    monkeypatch.setattr(MexcPublicClient, "_build_client", _build_blocked_client)
