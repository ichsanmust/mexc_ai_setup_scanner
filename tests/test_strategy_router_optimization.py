"""P5-P8: optimasi strategi untuk Router AI.

P5: strategies.router_enabled -> strategi reversal/contrarian tidak dipilih Router AI
    (Autopilot / Hybrid Radar / Pair Manual + Routing), tapi tetap dipakai Pair Manual tanpa routing.
P6: strategi breakout dikecualikan dari filter DSS F2, diganti guard RSI exhaustion (validator + prompt).
P7: prompt 4 strategi router memuat ATURAN SISTEM (Filter Searah BTC, batas TP, syarat LIMIT).
P8: deskripsi router tidak terpotong di katalog triage.
"""

import json
import re
from pathlib import Path

import pytest

from app.config import settings
from app.core.validator import validate_and_guard_setup
from app.models import Strategy
from tests.test_btc_alignment_and_tp_cap import _decision, _snap
from tests.test_autopilot_scan_efficiency import STRATS
from tests.test_pair_modes_and_manual_routing import MANUAL_PAIRS, _set, manual_env  # noqa: F401,F811 (fixture)

ROOT = Path(__file__).resolve().parents[1]
ROUTER_OFF = {"MEAN_REVERSION_SCALP", "SCALP_LIQUIDITY_SWEEP_REVERSAL", "SWING_CONTRARIAN_SQUEEZE", "BREAKOUT_MOMENTUM"}


@pytest.fixture(autouse=True)
def _validator_defaults(monkeypatch):
    monkeypatch.setattr(settings, "btc_alignment_mode", "OFF")
    monkeypatch.setattr(settings, "tp_max_rr", 0.0)
    monkeypatch.setattr(settings, "min_confidence", 65)


# ---------------- P6: validator ----------------
def _breakout_snap(dss: float, rsi: float) -> dict:
    snap = _snap("BULLISH_ALIGNED", live=100.0)
    snap["ltf_15m"].update({"dss": dss, "rsi14": rsi})
    return snap


@pytest.mark.parametrize("strategy", ["INTRADAY_BREAKOUT_RETEST", "BREAKOUT_MOMENTUM"])
def test_breakout_long_allowed_with_high_dss(strategy):
    d = _decision(strategy_used=strategy, entry_price=100.0, stop_loss=98.0, take_profit=104.6, risk_reward_ratio=2.3)
    ok, _, reason = validate_and_guard_setup(d, snapshot=_breakout_snap(dss=88.0, rsi=70.0), min_rr_override=2.0)
    assert ok is True, reason


def test_breakout_rsi_exhaustion_rejected_both_sides():
    d_long = _decision(strategy_used="INTRADAY_BREAKOUT_RETEST", entry_price=100.0, stop_loss=98.0, take_profit=104.0)
    ok, _, reason = validate_and_guard_setup(d_long, snapshot=_breakout_snap(dss=90.0, rsi=84.0), min_rr_override=2.0)
    assert ok is False and "exhaustion" in reason

    d_short = _decision(
        strategy_used="INTRADAY_BREAKOUT_RETEST", decision="SHORT", market_regime="TRENDING_DOWN",
        entry_price=100.0, stop_loss=102.0, take_profit=96.0,
    )
    snap = _breakout_snap(dss=8.0, rsi=15.0)
    snap["htf_1h"]["ema_bias"] = "BEARISH_ALIGNED"
    ok, _, reason = validate_and_guard_setup(d_short, snapshot=snap, min_rr_override=2.0)
    assert ok is False and "exhaustion" in reason


def test_pullback_strategy_still_blocked_by_dss_filter():
    d = _decision(strategy_used="TREND_PULLBACK", entry_price=100.0, stop_loss=98.0, take_profit=104.0)
    ok, _, reason = validate_and_guard_setup(d, snapshot=_breakout_snap(dss=88.0, rsi=60.0), min_rr_override=1.8)
    assert ok is False and "Hard filter F2: LONG dilarang saat LTF DSS" in reason


# ---------------- P5: router_enabled ----------------
def test_strategy_api_router_enabled_roundtrip(api_client):
    items = api_client.get("/api/strategies").json()
    target = next(s for s in items if s["name"] == "TREND_PULLBACK")
    assert target["router_enabled"] is True
    resp = api_client.put(f"/api/strategies/{target['id']}", json={"router_enabled": False})
    assert resp.status_code == 200 and resp.json()["router_enabled"] is False


def test_seed_excludes_reversal_and_breakout_momentum_from_router(db_session):
    db, _, _ = db_session
    rows = {s.name: s for s in db.query(Strategy).all()}
    assert rows["TREND_PULLBACK"].router_enabled is True
    assert rows["BREAKOUT_MOMENTUM"].router_enabled is False
    assert rows["MEAN_REVERSION_SCALP"].router_enabled is False


@pytest.mark.asyncio
async def test_router_catalog_skips_router_disabled_strategies(manual_env, monkeypatch):
    env = manual_env
    db = env["db"]
    for name in ("MEAN_REVERSION_SCALP", "BREAKOUT_MOMENTUM"):
        row = db.query(Strategy).filter(Strategy.name == name).first()
        row.router_enabled = False
    db.commit()

    seen_catalog: list[list[str]] = []
    from app.core import pipeline as pipeline_mod

    async def capture_triage(candidates, strategies, max_picks, llm_config, **kwargs):
        seen_catalog.append([s["name"] for s in strategies])
        return [{"symbol": "SOL_USDT", "strategy": "TREND_PULLBACK", "bias": "LONG", "reason": "Tren"}], {}

    monkeypatch.setattr(pipeline_mod, "triage_and_route_pairs_with_ai", capture_triage)
    res = await env["pipe"].run_once(strategies=STRATS)
    assert res["status"] == "COMPLETED", res
    assert seen_catalog == [["TREND_PULLBACK"]]

    # Pair Manual tanpa routing tetap memakai semua strategi aktif (termasuk Router OFF)
    _set(db, manual_ai_routing="false")
    env["calls"].clear()
    await env["pipe"].run_once(strategies=STRATS)
    assert {s for _, s in env["calls"]} == set(STRATS)


def test_router_strategies_falls_back_to_all_when_everything_disabled():
    from app.core.pipeline import _router_strategies

    profiles = {"A": {"router_enabled": False}, "B": {"router_enabled": False}}
    assert _router_strategies(["A", "B"], profiles) == ["A", "B"]
    profiles["B"]["router_enabled"] = True
    assert _router_strategies(["A", "B"], profiles) == ["B"]


# ---------------- P7: prompt files ----------------
def _prompt(folder: str) -> str:
    """Prompt text of prompts/<strategy>/prompt.txt (folder = lowercase strategy name)."""
    return (ROOT / "prompts" / folder / "prompt.txt").read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "fn",
    ["trend_pullback", "breakout_momentum", "intraday_breakout_retest", "swing_trend_pullback"],
)
def test_router_prompts_contain_system_rules(fn):
    text = _prompt(fn)
    assert text.count("ATURAN SISTEM (DIPAKSA OTOMATIS OLEH VALIDATOR") == 1
    assert "Filter Searah BTC" in text and "Batas TP" in text


@pytest.mark.parametrize("fn", ["breakout_momentum", "intraday_breakout_retest"])
def test_breakout_prompts_use_rsi_exhaustion_not_dss(fn):
    text = _prompt(fn)
    assert "ltf_15m.dss > 70" not in text
    assert "ltf_15m.rsi14 > 82" in text and "ltf_15m.rsi14 < 18" in text


def test_init_sql_strategy_prompts_match_prompt_files():
    """init_database.sql harus sinkron dengan prompts/ (fresh install = prompt terbaru)."""
    sql = (ROOT / "init_database.sql").read_text()
    files = {
        "TREND_PULLBACK": "trend_pullback",
        "BREAKOUT_MOMENTUM": "breakout_momentum",
        "INTRADAY_BREAKOUT_RETEST": "intraday_breakout_retest",
        "SWING_TREND_PULLBACK": "swing_trend_pullback",
    }
    for name, fn in files.items():
        expected = _prompt(fn).rstrip("\n").replace("\\", "\\\\").replace("'", "\\'").replace("\n", "\\n")
        assert f"'{expected}'" in sql, name
    # router_enabled ikut di-seed
    assert re.search(r"`is_active`, `router_enabled`, `is_builtin`", sql)


# ---------------- P8: triage catalog ----------------
def test_triage_catalog_keeps_full_router_description():
    import inspect
    from app.ai import analyzer

    src = inspect.getsource(analyzer.triage_and_route_pairs_with_ai)
    assert '[:255]' in src and '[:120]' not in src
