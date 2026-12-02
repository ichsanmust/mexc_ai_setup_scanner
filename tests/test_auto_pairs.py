import pytest

from app.scanner.mexc_public import score_auto_candidate


def _ticker(**kw):
    base = {
        "lastPrice": 100.0,
        "amount24": 50_000_000.0,
        "high24Price": 110.0,
        "lower24Price": 95.0,
        "riseFallRate": 0.05,
        "fundingRate": 0.0001,
        "bid1": 99.99,
        "ask1": 100.01,
    }
    base.update(kw)
    return base


def test_score_rejects_low_volume():
    assert score_auto_candidate(_ticker(amount24=1_000.0), 2_000_000.0) is None


def test_score_rejects_dead_range():
    assert score_auto_candidate(_ticker(high24Price=100.3, lower24Price=100.0), 2_000_000.0) is None


def test_score_rejects_wide_spread():
    assert score_auto_candidate(_ticker(bid1=99.0, ask1=100.5), 2_000_000.0) is None


def test_score_rejects_invalid_price():
    assert score_auto_candidate(_ticker(lastPrice=0), 0.0) is None


def test_more_volatile_momentum_pair_scores_higher():
    calm = score_auto_candidate(_ticker(high24Price=102.0, lower24Price=99.0, riseFallRate=0.001), 2_000_000.0)
    hot = score_auto_candidate(_ticker(high24Price=115.0, lower24Price=92.0, riseFallRate=0.08, lastPrice=114.0), 2_000_000.0)
    assert calm is not None and hot is not None
    assert hot[0] > calm[0]


def test_score_bounded_0_100():
    res = score_auto_candidate(
        _ticker(amount24=9e9, high24Price=130.0, lower24Price=70.0, riseFallRate=0.3, fundingRate=0.01, lastPrice=130.0),
        2_000_000.0,
    )
    assert res is not None
    assert 0.0 <= res[0] <= 100.0


@pytest.mark.asyncio
async def test_get_auto_pairs_ranks_and_limits(monkeypatch):
    from app.scanner.mexc_public import MexcPublicClient

    async def fake_contracts(self):
        return [{"symbol": s} for s in ("A_USDT", "B_USDT", "C_USDT", "D_USDT")]

    async def fake_tickers(self):
        return {
            "A_USDT": _ticker(),
            "B_USDT": _ticker(high24Price=130.0, lower24Price=90.0, riseFallRate=0.1, lastPrice=128.0),
            "C_USDT": _ticker(amount24=10.0),  # filtered out
            "D_USDT": _ticker(high24Price=100.2, lower24Price=100.0),  # dead range
        }

    monkeypatch.setattr(MexcPublicClient, "get_active_usdt_contracts", fake_contracts)
    monkeypatch.setattr(MexcPublicClient, "get_all_tickers", fake_tickers)

    client = MexcPublicClient(base_url="http://x", proxy_url="", max_concurrency=1)
    total, picked = await client.get_auto_pairs(top_n=5, min_quote_volume=2_000_000.0)
    assert total == 4
    assert [p["symbol"] for p in picked] == ["B_USDT", "A_USDT"]
    assert picked[0]["auto_score"] >= picked[1]["auto_score"]
    assert picked[0]["auto_reasons"]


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


def _cands(*syms):
    return [
        {"symbol": s, "auto_score": 50.0, "ticker": _ticker(), "auto_reasons": []}
        for s in syms
    ]


@pytest.mark.asyncio
async def test_rank_pairs_with_ai_filters_hallucinated_and_duplicates():
    from app.ai.analyzer import rank_pairs_with_ai

    content = '```json\n{"picks":[{"symbol":"b_usdt","reason":"bagus"},{"symbol":"FAKE_USDT","reason":"x"},{"symbol":"B_USDT","reason":"dup"},{"symbol":"A_USDT","reason":"ok"}]}\n```'
    picks, _ = await rank_pairs_with_ai(_cands("A_USDT", "B_USDT", "C_USDT"), 2, _LLM, client=_FakeClient(content))
    assert [p["symbol"] for p in picks] == ["B_USDT", "A_USDT"]
    assert picks[0]["reason"] == "bagus"


@pytest.mark.asyncio
async def test_rank_pairs_with_ai_raises_on_invalid_output():
    from app.ai.analyzer import rank_pairs_with_ai

    with pytest.raises(RuntimeError):
        await rank_pairs_with_ai(_cands("A_USDT"), 1, _LLM, client=_FakeClient("bukan json"))
    with pytest.raises(RuntimeError):
        await rank_pairs_with_ai(_cands("A_USDT"), 1, _LLM, client=_FakeClient('{"picks":[{"symbol":"ZZZ"}]}'))
    with pytest.raises(RuntimeError):
        await rank_pairs_with_ai(_cands("A_USDT"), 1, {**_LLM, "api_key": ""}, client=_FakeClient("{}"))


def test_btc_context_for_ranking_from_saved_report(db_session):
    import json

    from app.core.market_mover import LATEST_BTC_MOVER_KEY, load_btc_context_for_ranking
    from app.models import AppSetting

    db, _, _ = db_session
    assert load_btc_context_for_ranking(db) is None

    report = {
        "btc": {
            "overall_regime": "TRENDING_UP",
            "overall_bias": "BULLISH",
            "volatility_state": "NORMAL",
            "funding_extreme": False,
            "last_price": 90000,
            "change_24h_pct": 1.2,
            "scanned_at": "2026-11-28T00:00:00+00:00",
            "styles": {"INTRADAY": {"regime": "TRENDING_UP", "bias": "BULLISH", "htf": {"big": "x"}}},
        },
        "advisor": {"suggested_settings": {"recommended_styles": ["INTRADAY"]}},
    }
    db.add(AppSetting(key=LATEST_BTC_MOVER_KEY, value=json.dumps(report)))
    db.commit()

    ctx = load_btc_context_for_ranking(db)
    assert ctx["overall_regime"] == "TRENDING_UP"
    assert ctx["styles"]["INTRADAY"] == {"regime": "TRENDING_UP", "bias": "BULLISH"}
    assert ctx["suggested_styles"] == ["INTRADAY"]


def test_is_crypto_contract_filters_tradfi_and_stocks():
    from app.scanner.mexc_public import is_crypto_contract

    # Crypto pairs (with plates or empty plates) -> True
    assert is_crypto_contract({"symbol": "BTC_USDT", "type": 1, "conceptPlate": ["mc-trade-zone-mainly", "mc-trade-zone-pow"]}) is True
    assert is_crypto_contract({"symbol": "SPX_USDT", "type": 1, "conceptPlate": ["mc-trade-zone-MEME", "mc-trade-zone-0fees"]}) is True
    assert is_crypto_contract({"symbol": "NEWCOIN_USDT", "type": 1, "conceptPlate": []}) is True
    assert is_crypto_contract({"symbol": "MINIMAL_USDT"}) is True

    # Stocks, indices, commodities, metals, forex, pre-IPO -> False
    assert is_crypto_contract({"symbol": "NVIDIA_USDT", "type": 2, "conceptPlate": ["mc-trade-zone-Stock", "mc-trade-zone-tradfi", "mc-trade-zone-usstocks"]}) is False
    assert is_crypto_contract({"symbol": "ABBVSTOCK_USDT", "type": 2, "conceptPlate": []}) is False
    assert is_crypto_contract({"symbol": "SPX500_USDT", "type": 2, "conceptPlate": ["mc-trade-zone-Stock", "mc-trade-zone-stockindex"]}) is False
    assert is_crypto_contract({"symbol": "XAU_USDT", "type": 1, "conceptPlate": ["mc-trade-zone-metals", "mc-trade-zone-tradfi", "mc-trade-zone-Commodities"]}) is False
    assert is_crypto_contract({"symbol": "EUR_USDT", "type": 1, "conceptPlate": ["mc-trade-zone-tradfi", "mc-trade-zone-Forex"]}) is False
    assert is_crypto_contract({"symbol": "USOIL_USDT", "type": 1, "conceptPlate": ["mc-trade-zone-OIL"]}) is False
    assert is_crypto_contract({"symbol": "OPENAI_USDT", "type": 1, "conceptPlate": ["mc-trade-zone-preipo"]}) is False


@pytest.mark.asyncio
async def test_get_active_usdt_contracts_crypto_only(monkeypatch):
    from app.scanner.mexc_public import MexcPublicClient

    raw_contracts = [
        {"symbol": "BTC_USDT", "quoteCoin": "USDT", "state": 0, "type": 1, "conceptPlate": ["mc-trade-zone-mainly"]},
        {"symbol": "NEW_USDT", "quoteCoin": "USDT", "state": 0, "type": 1, "conceptPlate": []},
        {"symbol": "NVIDIA_USDT", "quoteCoin": "USDT", "state": 0, "type": 2, "conceptPlate": ["mc-trade-zone-Stock", "mc-trade-zone-tradfi"]},
        {"symbol": "XAU_USDT", "quoteCoin": "USDT", "state": 0, "type": 1, "conceptPlate": ["mc-trade-zone-tradfi", "mc-trade-zone-Commodities"]},
        {"symbol": "EUR_USDT", "quoteCoin": "USDT", "state": 0, "type": 1, "conceptPlate": ["mc-trade-zone-Forex"]},
        {"symbol": "INACTIVE_USDT", "quoteCoin": "USDT", "state": 3, "type": 1, "conceptPlate": ["mc-trade-zone-mainly"]},
        {"symbol": "BTC_USD", "quoteCoin": "USD", "state": 0, "type": 1, "conceptPlate": ["mc-trade-zone-mainly"]},
    ]

    async def fake_get_json(self, path, params=None, retries=3):
        return raw_contracts

    monkeypatch.setattr(MexcPublicClient, "_get_json", fake_get_json)
    client = MexcPublicClient(base_url="http://x", proxy_url="", max_concurrency=1)

    crypto = await client.get_active_usdt_contracts()
    assert [c["symbol"] for c in crypto] == ["BTC_USDT", "NEW_USDT"]

    all_active = await client.get_active_usdt_contracts(crypto_only=False)
    assert [c["symbol"] for c in all_active] == ["BTC_USDT", "NEW_USDT", "NVIDIA_USDT", "XAU_USDT", "EUR_USDT"]


@pytest.mark.asyncio
async def test_rank_pairs_with_ai_recovers_truncated_json_and_scales_max_tokens():
    from app.ai.analyzer import rank_pairs_with_ai

    captured_payloads: list[dict] = []

    class _CapturingClient(_FakeClient):
        async def post(self, url, headers=None, json=None):
            captured_payloads.append(json or {})
            return await super().post(url, headers=headers, json=json)

    # Simulate output truncated mid-way through the 3rd pick (like finish_reason=length)
    truncated = (
        '{"picks":['
        '{"symbol":"B_USDT","reason":"momentum kuat"},'
        '{"symbol":"A_USDT","reason":"likuiditas tinggi"},'
        '{"symbol":"C_USDT","reason":"terpotong di tengah'
    )
    cands = _cands(*[f"P{i}_USDT" for i in range(30)], "A_USDT", "B_USDT", "C_USDT")
    client = _CapturingClient(truncated)
    picks, _ = await rank_pairs_with_ai(cands, 30, _LLM, client=client, max_tokens=1500)

    assert [p["symbol"] for p in picks] == ["B_USDT", "A_USDT"]
    assert captured_payloads[0]["max_tokens"] >= 4624
