"""Mode Market Sepi / Weekend (checkbox `quiet_market_mode_enabled`).

Preset hanya dipasang sebagai lapisan sementara saat runtime settings di-resolve; nilai setting user
tidak pernah ditimpa, sehingga hapus centang = semua aturan kembali seperti sebelumnya.
"""

from app.core.pipeline import _router_strategies
from app.core.runtime_settings import (
    QUIET_MARKET_ROUTER_STRATEGIES,
    apply_quiet_market_overlay,
    is_quiet_market_active,
    resolve_runtime_settings,
)
from app.models import AppSetting, Strategy
from app.scanner.features import score_hunter_candidate
from app.scanner.mexc_public import score_auto_candidate

LOOSENED_KEYS = (
    "auto_pair_min_volume",
    "min_atr_pct",
    "min_confidence",
    "event_price_burst_pct",
    "event_oi_spike_pct",
    "event_btc_shock_pct",
    "autopilot_pool_size",
    "autopilot_max_picks",
    "active_strategies",
)


def _set(db, **kv):
    for k, v in kv.items():
        row = db.query(AppSetting).filter(AppSetting.key == k).first()
        if row:
            row.value = v
        else:
            db.add(AppSetting(key=k, value=v))
    db.commit()


def test_overlay_off_by_default(db_session):
    db, _, _ = db_session
    rt = resolve_runtime_settings(db)
    assert rt["quiet_market_mode_enabled"] is False
    assert not is_quiet_market_active(rt)


def test_checkbox_loosens_rules_and_unchecking_restores_user_values(db_session):
    db, _, _ = db_session
    _set(db, auto_pair_min_volume="3000000", min_confidence="80", autopilot_max_picks="6", min_atr_pct="0.3")
    before = resolve_runtime_settings(db)

    _set(db, quiet_market_mode_enabled="true")
    quiet = resolve_runtime_settings(db)
    assert is_quiet_market_active(quiet)
    assert quiet["auto_pair_min_volume"] == 500_000.0
    assert quiet["min_confidence"] == 70
    assert quiet["autopilot_max_picks"] == 12
    assert quiet["autopilot_pool_size"] >= 60
    assert quiet["min_atr_pct"] == 0.10
    assert quiet["event_price_burst_pct"] <= 0.5
    assert quiet["quiet_market_overrides"]["min_confidence"] == {"from": 80, "to": 70}

    # Nilai milik user (dipakai form Settings) tidak ikut berubah.
    raw = resolve_runtime_settings(db, apply_quiet_overlay=False)
    for key in LOOSENED_KEYS:
        assert raw[key] == before[key], key
    stored = {r.key: r.value for r in db.query(AppSetting).all()}
    assert stored["min_confidence"] == "80"
    assert stored["auto_pair_min_volume"] == "3000000"

    _set(db, quiet_market_mode_enabled="false")
    after = resolve_runtime_settings(db)
    assert not is_quiet_market_active(after)
    for key in LOOSENED_KEYS:
        assert after[key] == before[key], key


def test_overlay_never_tightens_already_looser_user_values():
    rt = {
        "auto_pair_min_volume": 100_000.0,
        "min_atr_pct": 0.05,
        "min_confidence": 60,
        "autopilot_max_picks": 20,
        "autopilot_pool_size": 90,
        "event_price_burst_pct": 0.4,
        "active_strategies": ["TREND_PULLBACK"],
    }
    apply_quiet_market_overlay(rt, ["TREND_PULLBACK"])
    assert rt["auto_pair_min_volume"] == 100_000.0
    assert rt["min_atr_pct"] == 0.05
    assert rt["min_confidence"] == 60
    assert rt["autopilot_max_picks"] == 20
    assert rt["autopilot_pool_size"] == 90
    assert rt["event_price_burst_pct"] == 0.4
    assert rt["quiet_market_overrides"] == {}


def test_quiet_strategies_join_scan_and_router(db_session):
    db, _, _ = db_session
    names = {s.name for s in db.query(Strategy).all()}
    for row in db.query(Strategy).filter(Strategy.name.in_(QUIET_MARKET_ROUTER_STRATEGIES)).all():
        row.is_active = False
    db.commit()
    _set(db, quiet_market_mode_enabled="true")
    rt = resolve_runtime_settings(db)
    for strat in QUIET_MARKET_ROUTER_STRATEGIES:
        if strat in names:
            assert strat in rt["active_strategies"]

    profiles = {"TREND_PULLBACK": {"router_enabled": True}, "MEAN_REVERSION_SCALP": {"router_enabled": False}}
    strats = ["TREND_PULLBACK", "MEAN_REVERSION_SCALP"]
    assert _router_strategies(strats, profiles) == ["TREND_PULLBACK"]
    assert _router_strategies(strats, profiles, {"quiet_market_mode_active": False}) == ["TREND_PULLBACK"]
    assert _router_strategies(strats, profiles, rt) == strats


def test_settings_api_saves_only_checkbox(api_client, db_session):
    db, _, _ = db_session
    before = api_client.get("/api/scanner/settings").json()
    assert before["quiet_market_mode_enabled"] is False

    resp = api_client.post("/api/scanner/settings", json={"quiet_market_mode_enabled": True})
    assert resp.status_code == 200, resp.text
    on = resp.json()
    assert on["quiet_market_mode_enabled"] is True
    # Form Settings tetap menampilkan nilai user, bukan nilai preset.
    for key in ("auto_pair_min_volume", "min_confidence", "autopilot_max_picks", "min_atr_pct"):
        assert on[key] == before[key], key

    off = api_client.post("/api/scanner/settings", json={"quiet_market_mode_enabled": False}).json()
    assert off["quiet_market_mode_enabled"] is False
    for key in ("auto_pair_min_volume", "min_confidence", "autopilot_max_picks", "min_atr_pct"):
        assert off[key] == before[key], key


def _ticker(**kw):
    base = {
        "lastPrice": 100.0,
        "amount24": 3_000_000.0,
        "high24Price": 100.6,
        "lower24Price": 99.7,
        "riseFallRate": 0.002,
        "fundingRate": 0.0001,
        "bid1": 99.99,
        "ask1": 100.01,
    }
    base.update(kw)
    return base


def test_pool_scorer_accepts_quiet_range_only_in_quiet_mode():
    assert score_auto_candidate(_ticker(), 2_000_000.0) is None  # range 0.9% < 1.5%
    res = score_auto_candidate(_ticker(), 500_000.0, min_range_pct=0.5, quiet=True)
    assert res is not None and res[0] > 0


def test_hunter_does_not_penalize_quiet_sideways_in_quiet_mode():
    summary = {
        "interval": "Min15",
        "ema_bias": "MIXED",
        "structure_bias": "MIXED_RANGE",
        "adx14": 14.0,
        "chop14": 66.0,
        "rsi14": 42.0,
        "atr_pct": 0.09,
        "volume_ratio": 1.0,
        "compression_ratio": 0.9,
        "dist_to_support_pct": 0.3,
        "dist_to_resistance_pct": 1.8,
    }
    normal, normal_tags, _ = score_hunter_candidate("ABC_USDT", summary, {})
    quiet, quiet_tags, _ = score_hunter_candidate("ABC_USDT", summary, {}, quiet=True)
    assert "low_atr" in normal_tags and "choppy" in normal_tags
    assert "low_atr" not in quiet_tags and "choppy" not in quiet_tags
    assert "range_edge" in quiet_tags
    assert quiet > normal + 30


import pytest  # noqa: E402

from app.models import ScanRun  # noqa: E402
from tests.test_autopilot_scan_efficiency import STRATS, autopilot_env  # noqa: E402,F401


@pytest.mark.asyncio
async def test_pipeline_uses_quiet_pool_rules_and_records_profile(autopilot_env, monkeypatch):  # noqa: F811
    from app.scanner.mexc_public import MexcPublicClient
    from tests.test_autopilot_scan_efficiency import _ticker as eff_ticker

    db = autopilot_env["db"]
    _set(db, quiet_market_mode_enabled="true")
    seen: dict = {}

    async def fake_auto_pairs(self, top_n=None, min_quote_volume=None, **kwargs):
        seen.update(kwargs, top_n=top_n, min_quote_volume=min_quote_volume)
        syms = ["SOL_USDT", "ETH_USDT", "ARB_USDT", "DOGE_USDT"]
        return 100, [{"symbol": s, "auto_score": 70.0, "auto_reasons": [], "ticker": eff_ticker()} for s in syms]

    monkeypatch.setattr(MexcPublicClient, "get_auto_pairs", fake_auto_pairs)
    res = await autopilot_env["pipe"].run_once(strategies=STRATS)

    assert res["status"] == "COMPLETED"
    assert seen["quiet"] is True and seen["min_range_pct"] == 0.5
    assert seen["min_quote_volume"] == 500_000.0
    assert seen["top_n"] >= 60
    run = db.query(ScanRun).order_by(ScanRun.id.desc()).first()
    db.refresh(run)
    assert run.settings_snapshot["quiet_market_mode"] is True


def test_settings_api_exposes_quiet_preset_for_ui_hints(api_client):
    cfg = api_client.get("/api/scanner/settings").json()
    preset = cfg["quiet_market_preset"]
    assert preset["loosen_down"]["min_atr_pct"] == 0.10
    assert preset["loosen_down"]["min_confidence"] == 70
    assert preset["loosen_up"]["autopilot_max_picks"] == 12
    assert preset["min_rr_relax"] == 0.2
    assert "MEAN_REVERSION_SCALP" in preset["router_strategies"]


def test_quiet_mode_does_not_route_contrarian_squeeze(db_session):
    """Replay 4-12 Des 2026: SWING_CONTRARIAN_SQUEEZE 0 TP dari 11 trade -> tidak ikut preset Mode Sepi."""
    db, _, _ = db_session
    assert "SWING_CONTRARIAN_SQUEEZE" not in QUIET_MARKET_ROUTER_STRATEGIES
    row = db.query(Strategy).filter(Strategy.name == "SWING_CONTRARIAN_SQUEEZE").first()
    if row is not None:
        row.is_active = False
        db.commit()
    _set(db, quiet_market_mode_enabled="true")
    rt = resolve_runtime_settings(db)
    assert "SWING_CONTRARIAN_SQUEEZE" not in rt["active_strategies"]
    assert "SWING_CONTRARIAN_SQUEEZE" not in rt["quiet_router_strategies"]
