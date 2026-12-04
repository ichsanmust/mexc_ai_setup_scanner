import pytest

from app.ai.analyzer import resolve_llm_config_for_model, triage_and_route_pairs_with_ai
from app.models import AIModel, AppSetting
from app.scanner.features import fallback_route_hunter_candidates, score_hunter_candidate


def _ticker(**kw):
    base = {
        "lastPrice": 100.0,
        "amount24": 50_000_000.0,
        "high24Price": 110.0,
        "lower24Price": 95.0,
        "riseFallRate": 0.04,
        "fundingRate": 0.0001,
        "holdVol": 1_000_000.0,
        "bid1": 99.99,
        "ask1": 100.01,
    }
    base.update(kw)
    return base


def _summary(**kw):
    base = {
        "interval": "Min15",
        "close": 100.0,
        "ema_bias": "MIXED",
        "structure_bias": "MIXED_RANGE",
        "adx14": 22.0,
        "chop14": 50.0,
        "rsi14": 52.0,
        "atr_pct": 0.6,
        "volume_ratio": 1.1,
        "compression_ratio": 0.8,
        "swept_prior_low": False,
        "swept_prior_high": False,
        "dist_to_support_pct": 2.5,
        "dist_to_resistance_pct": 2.5,
        "dist_to_ema21_pct": 1.2,
        "return_1h_pct": 0.4,
    }
    base.update(kw)
    return base


def test_score_hunter_candidate_rewards_actionable_structures_and_penalizes_chop():
    choppy_score, choppy_tags, _ = score_hunter_candidate(
        "CHOP_USDT",
        _summary(chop14=70.0, atr_pct=0.08, adx14=12.0),
        _ticker(),
        rule_score=40.0,
    )
    sweep_score, sweep_tags, sweep_profile = score_hunter_candidate(
        "SWEEP_USDT",
        _summary(swept_prior_low=True, dist_to_support_pct=0.4, volume_ratio=1.8, return_1h_pct=1.8),
        _ticker(),
        rule_score=60.0,
        btc_return_1h=0.2,
        oi_delta_pct=1.5,
    )
    assert sweep_score > choppy_score + 30.0
    assert "sweep_low" in sweep_tags
    assert "choppy" in choppy_tags
    assert sweep_profile["symbol"] == "SWEEP_USDT"
    assert sweep_profile["rs_1h_pct"] == 1.6
    assert sweep_profile["oi_delta_pct"] == 1.5


def test_fallback_route_hunter_candidates_maps_by_structure():
    cands = [
        {"symbol": "SWP_USDT", "swept_low": True, "compression": 0.9, "vol_ratio": 0.8, "ema_bias": "MIXED", "hunter_score": 85},
        {"symbol": "SQZ_USDT", "swept_low": False, "compression": 0.42, "vol_ratio": 1.2, "ema_bias": "BULLISH_ALIGNED", "hunter_score": 80},
        {"symbol": "TRD_USDT", "swept_low": False, "compression": 0.85, "vol_ratio": 0.9, "ema_bias": "BEARISH_ALIGNED", "hunter_score": 75},
    ]
    strats = ["TREND_PULLBACK", "BREAKOUT_MOMENTUM", "MEAN_REVERSION_SCALP"]
    routes = fallback_route_hunter_candidates(cands, strats, max_picks=3)
    assert [(r["symbol"], r["strategy"], r["bias"]) for r in routes] == [
        ("SWP_USDT", "MEAN_REVERSION_SCALP", "LONG"),
        ("SQZ_USDT", "BREAKOUT_MOMENTUM", "LONG"),
        ("TRD_USDT", "TREND_PULLBACK", "SHORT"),
    ]


class _FakeResp:
    def __init__(self, content, status=200):
        self.status_code = status
        self.is_error = status >= 400
        self.text = str(content)
        self._content = content

    def json(self):
        return {"choices": [{"message": {"content": self._content}, "finish_reason": "stop"}]}


class _FakeClient:
    def __init__(self, content, status=200):
        self.resp = _FakeResp(content, status)
        self.calls = 0

    async def post(self, url, headers=None, json=None):
        self.calls += 1
        return self.resp


_LLM = {"provider": "commandcode", "base_url": "http://llm", "api_key": "k", "model_id": "m"}
_STRATS = [
    {"name": "TREND_PULLBACK", "trade_style": "INTRADAY", "htf": "Min60", "ltf": "Min15", "description": "Pullback"},
    {"name": "BREAKOUT_MOMENTUM", "trade_style": "INTRADAY", "htf": "Min60", "ltf": "Min15", "description": "Breakout"},
    {"name": "MEAN_REVERSION_SCALP", "trade_style": "SCALP", "htf": "Min30", "ltf": "Min5", "description": "Scalp"},
]


@pytest.mark.asyncio
async def test_triage_and_route_filters_invalid_and_deduplicates():
    cands = [
        {"symbol": "SOL_USDT", "hunter_score": 82},
        {"symbol": "ETH_USDT", "hunter_score": 78},
        {"symbol": "ARB_USDT", "hunter_score": 70},
    ]
    content = (
        '```json\n{"routes":['
        '{"symbol":"sol_usdt","strategy":"trend_pullback","bias":"LONG","reason":"Pullback EMA21"},'
        '{"symbol":"FAKE_USDT","strategy":"TREND_PULLBACK","bias":"LONG","reason":"halusinasi"},'
        '{"symbol":"SOL_USDT","strategy":"BREAKOUT_MOMENTUM","bias":"LONG","reason":"duplikat"},'
        '{"symbol":"ETH_USDT","strategy":"UNKNOWN_STRAT","bias":"SHORT","reason":"bad strat"},'
        '{"symbol":"ARB_USDT","strategy":"MEAN_REVERSION_SCALP","bias":"SHORT","reason":"Sweep high"}'
        ']}\n```'
    )
    routes, _ = await triage_and_route_pairs_with_ai(
        cands, _STRATS, max_picks=3, llm_config=_LLM, client=_FakeClient(content)
    )
    assert [(r["symbol"], r["strategy"], r["bias"]) for r in routes] == [
        ("SOL_USDT", "TREND_PULLBACK", "LONG"),
        ("ARB_USDT", "MEAN_REVERSION_SCALP", "SHORT"),
    ]


@pytest.mark.asyncio
async def test_triage_and_route_recovers_truncated_json():
    cands = [{"symbol": "SOL_USDT", "hunter_score": 80}, {"symbol": "ETH_USDT", "hunter_score": 75}]
    truncated = (
        '{"routes":[{"symbol":"SOL_USDT","strategy":"TREND_PULLBACK","bias":"LONG","reason":"ok"},'
        '{"symbol":"ETH_USDT","strategy":"BREAKOUT_MOMENTUM","bias":"LO'
    )
    routes, _ = await triage_and_route_pairs_with_ai(
        cands, _STRATS, max_picks=2, llm_config=_LLM, client=_FakeClient(truncated)
    )
    assert len(routes) == 1
    assert routes[0]["symbol"] == "SOL_USDT"
    assert routes[0]["strategy"] == "TREND_PULLBACK"


@pytest.mark.asyncio
async def test_triage_and_route_retries_once_on_empty_content():
    class _EmptyThenOkClient:
        def __init__(self):
            self.calls = 0
            self.max_tokens_seen: list[int] = []

        async def post(self, url, headers=None, json=None):
            self.calls += 1
            self.max_tokens_seen.append((json or {}).get("max_tokens", 0))
            if self.calls == 1:
                return _FakeResp("", status=200)
            return _FakeResp(
                '{"routes":[{"symbol":"SOL_USDT","strategy":"TREND_PULLBACK","bias":"LONG","reason":"ok"}]}',
                status=200,
            )

    client = _EmptyThenOkClient()
    routes, _ = await triage_and_route_pairs_with_ai(
        [{"symbol": "SOL_USDT", "hunter_score": 80}],
        _STRATS,
        max_picks=2,
        llm_config=_LLM,
        client=client,
        max_tokens=1500,
    )
    assert client.calls == 2
    assert client.max_tokens_seen[1] >= 4096
    assert len(routes) == 1
    assert routes[0]["symbol"] == "SOL_USDT"


def test_resolve_llm_config_for_model_uses_override_or_active(db_session):
    db, _, _ = db_session
    for k, v in [("openrouter_api_key", "or-secret-key"), ("commandcode_api_key", "cc-secret-key")]:
        row = db.query(AppSetting).filter(AppSetting.key == k).first()
        if row:
            row.value = v
        else:
            db.add(AppSetting(key=k, value=v))
    db.add(
        AIModel(
            name="Gemini Flash Triage",
            model_id="google/gemini-2.5-flash-lite",
            provider="openrouter",
            is_active=False,
        )
    )
    db.commit()

    active_cfg = resolve_llm_config_for_model(db, "")
    override_cfg = resolve_llm_config_for_model(db, "google/gemini-2.5-flash-lite")
    assert override_cfg["model_id"] == "google/gemini-2.5-flash-lite"
    assert override_cfg["provider"] == "openrouter"
    assert override_cfg["api_key"] == "or-secret-key"
    assert active_cfg["model_id"] != override_cfg["model_id"]


def test_scanner_settings_api_persists_ai_autopilot(api_client):
    resp = api_client.post(
        "/api/scanner/settings",
        json={
            "pair_selection_mode": "AI_AUTOPILOT",
            "autopilot_pool_size": 50,
            "autopilot_max_picks": 6,
            "autopilot_auto_adapt_btc": False,
            "autopilot_triage_model_id": "google/gemini-2.5-flash",
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["pair_selection_mode"] == "AI_AUTOPILOT"
    assert body["autopilot_pool_size"] == 50
    assert body["autopilot_max_picks"] == 6
    assert body["autopilot_auto_adapt_btc"] is False
    assert body["autopilot_triage_model_id"] == "google/gemini-2.5-flash"


@pytest.mark.asyncio
async def test_pipeline_ai_autopilot_routes_one_strategy_per_pair(monkeypatch, db_session):
    from app.core import pipeline as pipeline_mod
    from app.models import ScanRun
    from app.scanner.mexc_public import MexcPublicClient
    from app.schemas import AISetupDecision, SetupChecklist

    db, SessionMaker, _ = db_session
    monkeypatch.setattr(pipeline_mod, "SessionLocal", SessionMaker)

    # Configure AI_AUTOPILOT mode + API key in DB
    for k, v in [
        ("pair_selection_mode", "AI_AUTOPILOT"),
        ("autopilot_pool_size", "12"),
        ("autopilot_max_picks", "2"),
        ("commandcode_api_key", "test-key"),
    ]:
        row = db.query(AppSetting).filter(AppSetting.key == k).first()
        if row:
            row.value = v
        else:
            db.add(AppSetting(key=k, value=v))
    db.commit()

    # Build synthetic closed candles (enough for indicators)
    def _make_candles(base_price: float = 100.0, n: int = 120):
        start_ts = 1_700_000_000
        candles = []
        price = base_price
        for i in range(n):
            price *= 1.001 if i % 3 != 0 else 0.999
            candles.append({
                "time": start_ts + i * 900,
                "open": price * 0.999,
                "high": price * 1.004,
                "low": price * 0.996,
                "close": price,
                "volume": 1000.0 + (i % 5) * 200.0,
            })
        return candles

    async def fake_auto_pairs(self, top_n=None, min_quote_volume=None):
        syms = ["SOL_USDT", "ETH_USDT", "ARB_USDT", "DOGE_USDT"]
        return 100, [{"symbol": s, "auto_score": 70.0, "auto_reasons": [], "ticker": _ticker()} for s in syms]

    async def fake_get_kline(self, symbol, interval="Min15", limit=200):
        return _make_candles(100.0, max(120, min(limit, 150)))

    async def fake_get_depth(self, symbol, limit=20):
        return None

    async def fake_triage(candidates, strategies, max_picks, llm_config, **kwargs):
        return [
            {"symbol": "SOL_USDT", "strategy": "TREND_PULLBACK", "bias": "LONG", "reason": "Tren kuat"},
            {"symbol": "ARB_USDT", "strategy": "BREAKOUT_MOMENTUM", "bias": "LONG", "reason": "Squeeze"},
        ], {}

    analyzed_pairs: list[tuple[str, str]] = []

    async def fake_analyze(snapshot, strategy, llm_config, **kwargs):
        analyzed_pairs.append((snapshot["symbol"], strategy))
        return (
            AISetupDecision(
                symbol=snapshot["symbol"],
                strategy_used=strategy,
                htf_analysis="ok",
                ltf_trigger_analysis="ok",
                checklist=SetupChecklist(
                    htf_trend_ok=False,
                    pullback_or_level_ok=False,
                    trigger_candle_ok=False,
                    volume_ok=False,
                    momentum_ok=False,
                    rr_ok=False,
                ),
                market_regime="RANGING",
                decision="NO_TRADE",
                entry_type="NONE",
                entry_price=None,
                stop_loss=None,
                take_profit=None,
                risk_reward_ratio=None,
                confidence=40,
                invalidation_reason="Belum ada trigger",
                rationale="Skip",
            ),
            {},
        )

    monkeypatch.setattr(MexcPublicClient, "get_auto_pairs", fake_auto_pairs)
    monkeypatch.setattr(MexcPublicClient, "get_kline", fake_get_kline)
    monkeypatch.setattr(MexcPublicClient, "get_depth", fake_get_depth)
    monkeypatch.setattr(pipeline_mod, "triage_and_route_pairs_with_ai", fake_triage)
    monkeypatch.setattr(pipeline_mod, "analyze_market_snapshot", fake_analyze)
    monkeypatch.setattr(pipeline_mod, "prescreen_for_strategy", lambda *a, **kw: (True, "OK"))

    pipe = pipeline_mod.ScanPipeline()
    res = await pipe.run_once(strategies=["TREND_PULLBACK", "BREAKOUT_MOMENTUM", "MEAN_REVERSION_SCALP"])

    assert res["status"] == "COMPLETED"
    # Only the 2 routed (symbol, strategy) pairs should be analyzed — NOT 4 pairs x 3 strategies = 12!
    assert set(analyzed_pairs) == {
        ("SOL_USDT", "TREND_PULLBACK"),
        ("ARB_USDT", "BREAKOUT_MOMENTUM"),
    }
    ap = res["ai_autopilot"]
    assert ap["triage_used_ai"] is True
    assert ap["pool_fetched"] == 4
    assert len(ap["routes"]) == 2
    assert ap["estimated_calls_saved"] == 4 * 3 - (2 + 1)

    run_row = db.get(ScanRun, res["scan_run_id"])
    assert run_row is not None
    assert run_row.settings_snapshot["ai_autopilot"]["triage_used_ai"] is True
