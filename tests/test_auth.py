"""Tests for database-backed user login and HS256 Bearer token protection."""

from tests.conftest import TEST_AUTH_PASSWORD, TEST_AUTH_USERNAME


def test_public_endpoints_accessible_without_token(unauthenticated_api_client):
    r_health = unauthenticated_api_client.get("/api/health")
    assert r_health.status_code == 200
    assert r_health.json()["status"] == "online"

    r_root = unauthenticated_api_client.get("/")
    assert r_root.status_code == 200


def test_protected_endpoints_reject_missing_or_invalid_bearer(unauthenticated_api_client):
    r_no_auth = unauthenticated_api_client.get("/api/scanner/status")
    assert r_no_auth.status_code == 401
    assert "WWW-Authenticate" in r_no_auth.headers

    r_bad_auth = unauthenticated_api_client.get(
        "/api/scanner/status",
        headers={"Authorization": "Bearer invalid.token.value"},
    )
    assert r_bad_auth.status_code == 401

    r_me = unauthenticated_api_client.get("/api/auth/me")
    assert r_me.status_code == 401


def test_login_with_db_user_and_use_bearer_token(unauthenticated_api_client):
    r_wrong = unauthenticated_api_client.post(
        "/api/auth/login",
        json={"username": TEST_AUTH_USERNAME, "password": "wrong-password"},
    )
    assert r_wrong.status_code == 401

    r_ok = unauthenticated_api_client.post(
        "/api/auth/login",
        json={"username": TEST_AUTH_USERNAME, "password": TEST_AUTH_PASSWORD},
    )
    assert r_ok.status_code == 200
    body = r_ok.json()
    assert body["token_type"] == "bearer"
    assert body["username"] == TEST_AUTH_USERNAME
    assert body["access_token"]
    assert body["expires_in"] >= 3600

    auth_headers = {"Authorization": f"Bearer {body['access_token']}"}
    r_me = unauthenticated_api_client.get("/api/auth/me", headers=auth_headers)
    assert r_me.status_code == 200
    assert r_me.json()["username"] == TEST_AUTH_USERNAME

    r_status = unauthenticated_api_client.get("/api/scanner/status", headers=auth_headers)
    assert r_status.status_code == 200


def test_cors_remains_open_on_preflight_and_401(unauthenticated_api_client):
    origin = "http://192.168.1.99:8001"
    r_opt = unauthenticated_api_client.options(
        "/api/scanner/status",
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "Authorization",
        },
    )
    assert r_opt.status_code == 200
    assert r_opt.headers.get("access-control-allow-origin") == origin

    r_401 = unauthenticated_api_client.get("/api/scanner/status", headers={"Origin": origin})
    assert r_401.status_code == 401
    assert r_401.headers.get("access-control-allow-origin") == origin


def test_cli_reset_password_and_revoke_tokens(db_session, unauthenticated_api_client):
    from scripts.reset_password import reset_user_password

    db, _, _ = db_session
    r_old_login = unauthenticated_api_client.post(
        "/api/auth/login",
        json={"username": TEST_AUTH_USERNAME, "password": TEST_AUTH_PASSWORD},
    )
    assert r_old_login.status_code == 200
    old_token = r_old_login.json()["access_token"]

    user, created = reset_user_password(
        db,
        username=TEST_AUTH_USERNAME,
        new_password="new$super$password99",
        revoke_tokens=True,
    )
    assert created is False
    assert user.username == TEST_AUTH_USERNAME

    # Old token should now be rejected because JWT secret was rotated
    r_revoked = unauthenticated_api_client.get(
        "/api/auth/me",
        headers={"Authorization": f"Bearer {old_token}"},
    )
    assert r_revoked.status_code == 401

    # Old password fails, new password succeeds
    r_old_pw = unauthenticated_api_client.post(
        "/api/auth/login",
        json={"username": TEST_AUTH_USERNAME, "password": TEST_AUTH_PASSWORD},
    )
    assert r_old_pw.status_code == 401

    r_new_pw = unauthenticated_api_client.post(
        "/api/auth/login",
        json={"username": TEST_AUTH_USERNAME, "password": "new$super$password99"},
    )
    assert r_new_pw.status_code == 200
    new_token = r_new_pw.json()["access_token"]
    r_me = unauthenticated_api_client.get(
        "/api/auth/me",
        headers={"Authorization": f"Bearer {new_token}"},
    )
    assert r_me.status_code == 200


PROTECTED_PAGES = ["/automation", "/automation/guide", "/spot", "/live", "/flow", "/docs", "/redoc", "/openapi.json"]


def test_guest_is_redirected_from_every_page_to_login(unauthenticated_api_client):
    client = unauthenticated_api_client
    for path in PROTECTED_PAGES + ["/spot/", "/static/spot.html", "/static/index.html"]:
        r = client.get(path, follow_redirects=False)
        assert r.status_code == 303, path
        assert r.headers["location"].startswith("/?next=/"), path

    # Halaman login (Scanner) dan aset statis non-HTML tetap terbuka untuk tamu.
    assert client.get("/").status_code == 200
    assert client.get("/static/app.js").status_code == 200

    # Cookie palsu tetap diarahkan ke login (dan cookie-nya dihapus).
    client.cookies.set("mexc_page_session", "invalid.token.value")
    r = client.get("/spot", follow_redirects=False)
    assert r.status_code == 303
    assert "mexc_page_session" in r.headers.get("set-cookie", "")
    client.cookies.clear()


def test_login_sets_page_cookie_and_logout_clears_it(unauthenticated_api_client):
    client = unauthenticated_api_client
    r_login = client.post(
        "/api/auth/login",
        json={"username": TEST_AUTH_USERNAME, "password": TEST_AUTH_PASSWORD},
    )
    assert r_login.status_code == 200
    set_cookie = r_login.headers.get("set-cookie", "")
    assert "mexc_page_session=" in set_cookie
    assert "httponly" in set_cookie.lower()

    for path in PROTECTED_PAGES:
        assert client.get(path, follow_redirects=False).status_code == 200, path

    # Cookie halaman tidak berlaku untuk API: API tetap wajib header Bearer.
    assert client.get("/api/scanner/status").status_code == 401

    assert client.post("/api/auth/logout").status_code == 200
    assert client.get("/spot", follow_redirects=False).status_code == 303


def test_page_session_sync_from_existing_bearer(unauthenticated_api_client):
    client = unauthenticated_api_client
    token = client.post(
        "/api/auth/login",
        json={"username": TEST_AUTH_USERNAME, "password": TEST_AUTH_PASSWORD},
    ).json()["access_token"]
    client.cookies.clear()  # mis. login dari sebelum fitur ini: token ada, cookie belum
    assert client.get("/live", follow_redirects=False).status_code == 303

    assert client.post("/api/auth/session").status_code == 401
    r_sync = client.post("/api/auth/session", headers={"Authorization": f"Bearer {token}"})
    assert r_sync.status_code == 200
    assert client.get("/live", follow_redirects=False).status_code == 200
