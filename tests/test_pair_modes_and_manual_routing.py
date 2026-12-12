"""Mode pemilihan pair disederhanakan + optimasi mode Pilih Pair Manual.

- Hanya AI_AUTOPILOT (opsional Hybrid Event Radar) dan CUSTOM yang bisa dipilih; nilai lama di DB dipetakan.
- Pair Manual + Routing AI: Stage-1 skor (0 token) + 1x triage -> tiap pair dianalisa 1 strategi terbaik.
- Pair Manual tanpa routing: semua strategi aktif per pair, tapi NO_TRADE memo tetap menghemat token.
"""

import pytest

from app.core.runtime_settings import is_event_radar_active, resolve_runtime_settings
from app.models import AppSetting, ScanEvaluation
from tests.test_autopilot_scan_efficiency import STRATS, _make_candles, _no_trade, _ticker

MANUAL_PAIRS = ["SOL_USDT", "ETH_USDT", "ARB_USDT"]


def _set(db, **kv):
    for k, v in kv.items():
        row = db.query(AppSetting).filter(AppSetting.key == k).first()
        if row:
            row.value = v
        else:
            db.add(AppSetting(key=k, value=v))
    db.commit()


@pytest.mark.parametrize(
    "stored, radar_flag, expected_mode, expected_radar",
    [
        ("AI_EVENT_DRIVEN", None, "AI_AUTOPILOT", True),
        ("AUTO", None, "AI_AUTOPILOT", False),
        ("TOP_N", "true", "AI_AUTOPILOT", True),
        ("CUSTOM", "true", "CUSTOM", True),
        ("garbage", None, "TOP_N", False),  # default test = mode internal TOP_N (conftest)
    ],
)
def test_legacy_pair_modes_are_mapped(db_session, stored, radar_flag, expected_mode, expected_radar):
    db, _, _ = db_session
    _set(db, pair_selection_mode=stored)
    if radar_flag is not None:
        _set(db, autopilot_event_radar_enabled=radar_flag)
    rt = resolve_runtime_settings(db)
    assert rt["pair_selection_mode"] == expected_mode
    assert rt["autopilot_event_radar_enabled"] is expected_radar
    # Event Radar hanya aktif sebagai Hybrid di atas Autopilot (tidak di Pair Manual)
    assert is_event_radar_active(rt) is (expected_mode == "AI_AUTOPILOT" and expected_radar)


def test_manual_ai_routing_setting_roundtrip(api_client):
    body = api_client.get("/api/scanner/settings").json()
    assert body["manual_ai_routing"] is True
    resp = api_client.post(
        "/api/scanner/settings",
        json={"pair_selection_mode": "CUSTOM", "selected_pairs": ["SOL_USDT"], "manual_ai_routing": False},
    )
    assert resp.status_code == 200
    assert resp.json()["manual_ai_routing"] is False
    assert resp.json()["pair_selection_mode"] == "CUSTOM"


@pytest.fixture
def manual_env(monkeypatch, db_session):
    from app.core import pipeline as pipeline_mod
    from app.scanner.mexc_public import MexcPublicClient

    db, SessionMaker, _ = db_session
    monkeypatch.setattr(pipeline_mod, "SessionLocal", SessionMaker)
    _set(
        db,
        pair_selection_mode="CUSTOM",
        selected_pairs=",".join(MANUAL_PAIRS),
        commandcode_api_key="test-key",
    )

    async def fake_selected_pairs(self, symbols):
        pairs = [{"symbol": s, "ticker": _ticker(), "contract": {"contractSize": 1}, "amount24": 5e7} for s in symbols]
        return 500, pairs, []

    async def fake_auto_pairs(self, *a, **kw):  # Pair Manual tidak boleh menyapu market
        raise AssertionError("get_auto_pairs must not be called in Pair Manual mode")

    async def fake_get_kline(self, symbol, interval="Min15", limit=200):
        return _make_candles(100.0, max(120, min(limit, 150)))

    async def fake_get_depth(self, symbol, limit=20):
        return None

    triage_calls: list[dict] = []

    async def fake_triage(candidates, strategies, max_picks, llm_config, **kwargs):
        triage_calls.append({"symbols": [c["symbol"] for c in candidates], "max_picks": max_picks})
        return [
            {"symbol": "SOL_USDT", "strategy": "TREND_PULLBACK", "bias": "LONG", "reason": "Tren"},
            {"symbol": "ARB_USDT", "strategy": "BREAKOUT_MOMENTUM", "bias": "SHORT", "reason": "Breakdown"},
        ], {}

    calls: list[tuple[str, str]] = []

    async def fake_analyze(snapshot, strategy, llm_config, **kwargs):
        calls.append((snapshot["symbol"], strategy))
        return _no_trade(snapshot["symbol"], strategy), {}

    monkeypatch.setattr(MexcPublicClient, "get_selected_pairs", fake_selected_pairs)
    monkeypatch.setattr(MexcPublicClient, "get_auto_pairs", fake_auto_pairs)
    monkeypatch.setattr(MexcPublicClient, "get_kline", fake_get_kline)
    monkeypatch.setattr(MexcPublicClient, "get_depth", fake_get_depth)
    monkeypatch.setattr(pipeline_mod, "triage_and_route_pairs_with_ai", fake_triage)
    monkeypatch.setattr(pipeline_mod, "analyze_market_snapshot", fake_analyze)
    monkeypatch.setattr(pipeline_mod, "prescreen_for_strategy", lambda *a, **kw: (True, "OK"))
    return {"db": db, "pipe": pipeline_mod.ScanPipeline(), "calls": calls, "triage": triage_calls}


@pytest.mark.asyncio
async def test_manual_pairs_routed_to_one_strategy_each(manual_env):
    env = manual_env
    res = await env["pipe"].run_once(strategies=STRATS)
    assert res["status"] == "COMPLETED", res

    # 1x triage atas SEMUA pair pilihan user (bukan sapuan market), boleh merouting semuanya
    assert len(env["triage"]) == 1
    assert sorted(env["triage"][0]["symbols"]) == sorted(MANUAL_PAIRS)
    assert env["triage"][0]["max_picks"] == len(MANUAL_PAIRS)

    # Deep analysis: 1 strategi per pair terpilih (2 call), bukan 3 pair x 3 strategi (9 call)
    assert sorted(env["calls"]) == [("ARB_USDT", "BREAKOUT_MOMENTUM"), ("SOL_USDT", "TREND_PULLBACK")]

    ap = res["ai_autopilot"]
    assert ap["source"] == "MANUAL_PAIRS"
    assert ap["estimated_calls_saved"] == 9 - 3  # 9 naive vs 2 deep + 1 triage

    # Pair yang tidak dipilih triage tercatat jelas di Riwayat Scan
    skipped = (
        env["db"].query(ScanEvaluation)
        .filter(ScanEvaluation.scan_run_id == res["scan_run_id"], ScanEvaluation.strategy_used == "ROUTER")
        .all()
    )
    assert [e.symbol for e in skipped] == ["ETH_USDT"]
    assert skipped[0].rejection_reason.startswith("[MANUAL ROUTER]")


@pytest.mark.asyncio
async def test_manual_pairs_routing_respects_no_trade_memo(manual_env):
    env = manual_env
    await env["pipe"].run_once(strategies=STRATS)
    first = len(env["calls"])
    res2 = await env["pipe"].run_once(strategies=STRATS)
    assert len(env["calls"]) == first  # candle LTF belum close -> tidak dikirim ulang ke LLM
    assert res2["no_trade_memo_skipped"] == 2


@pytest.mark.asyncio
async def test_manual_pairs_without_routing_scan_all_strategies_with_memo(manual_env):
    env = manual_env
    _set(env["db"], manual_ai_routing="false")
    res = await env["pipe"].run_once(strategies=STRATS)
    assert res["status"] == "COMPLETED", res
    assert env["triage"] == []
    assert len(env["calls"]) == len(MANUAL_PAIRS) * len(STRATS)

    res2 = await env["pipe"].run_once(strategies=STRATS)
    assert len(env["calls"]) == len(MANUAL_PAIRS) * len(STRATS)  # semua kena NO_TRADE memo
    assert res2["no_trade_memo_skipped"] == len(MANUAL_PAIRS) * len(STRATS)
