"""Interval loop BTC Intraday Reversal Radar bisa diatur dari Settings (`btc_radar_poll_seconds`)."""

from app.core.runtime_settings import resolve_runtime_settings
from app.web.dashboard import btc_radar_poll_interval


def test_default_is_60_seconds(db_session):
    db, _, _ = db_session
    assert resolve_runtime_settings(db)["btc_radar_poll_seconds"] == 60


def test_interval_is_clamped():
    assert btc_radar_poll_interval({}) == 60
    assert btc_radar_poll_interval(None) == 60
    assert btc_radar_poll_interval({"btc_radar_poll_seconds": 5}) == 15
    assert btc_radar_poll_interval({"btc_radar_poll_seconds": 900}) == 300
    assert btc_radar_poll_interval({"btc_radar_poll_seconds": "abc"}) == 60
    assert btc_radar_poll_interval({"btc_radar_poll_seconds": 30}) == 30


def test_settings_api_saves_and_validates(api_client):
    assert api_client.get("/api/scanner/settings").json()["btc_radar_poll_seconds"] == 60
    resp = api_client.post("/api/scanner/settings", json={"btc_radar_poll_seconds": 30})
    assert resp.status_code == 200, resp.text
    assert resp.json()["btc_radar_poll_seconds"] == 30
    assert api_client.get("/api/scanner/settings").json()["btc_radar_poll_seconds"] == 30
    assert api_client.post("/api/scanner/settings", json={"btc_radar_poll_seconds": 5}).status_code == 422
    assert api_client.post("/api/scanner/settings", json={"btc_radar_poll_seconds": 301}).status_code == 422
