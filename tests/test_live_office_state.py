"""Snapshot /api/agents/live-state untuk halaman /live (Live AI Office)."""

from app.automation.config import get_or_create_automation_config
from app.core.agent_activity import agent_hub


def test_live_state_exposes_quiet_market_flag(api_client, db_session):
    db, _, _ = db_session
    sys0 = api_client.get("/api/agents/live-state").json()["system"]
    assert sys0["quiet_market_mode_enabled"] is False
    assert sys0["quiet_market_overrides"] == {}

    resp = api_client.post("/api/scanner/settings", json={"quiet_market_mode_enabled": True})
    assert resp.status_code == 200, resp.text
    sys1 = api_client.get("/api/agents/live-state").json()["system"]
    assert sys1["quiet_market_mode_enabled"] is True
    assert isinstance(sys1["quiet_market_overrides"], dict)


def _agent(snap, aid):
    return next(a for a in snap["agents"] if a["id"] == aid)


def test_kill_switch_not_hidden_by_stale_off_state(api_client, db_session):
    db, _, _ = db_session
    cfg = get_or_create_automation_config(db)
    cfg.enabled = True
    cfg.mode = "PAPER"
    cfg.kill_switch_active = True
    db.commit()
    # Status hub lama masih OFF (mis. dari sebelum automation dinyalakan)
    agent_hub.emit("entry_agent", "OFF", "Automation OFF", log_event=False)
    snap = api_client.get("/api/agents/live-state").json()
    assert _agent(snap, "entry_agent")["state"] == "ALERT"
    assert _agent(snap, "risk_broker")["state"] == "ALERT"
    agent_hub.emit("entry_agent", "IDLE", "Standby", log_event=False)


def test_risk_broker_off_when_live_mode_but_automation_disabled(api_client, db_session):
    db, _, _ = db_session
    cfg = get_or_create_automation_config(db)
    cfg.enabled = False
    cfg.mode = "LIVE"
    cfg.kill_switch_active = False
    db.commit()
    snap = api_client.get("/api/agents/live-state").json()
    assert _agent(snap, "risk_broker")["state"] == "OFF"
