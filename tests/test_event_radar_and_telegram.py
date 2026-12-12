import pytest

from app.core.event_radar import EventRadar
from app.core.telegram_notifier import (
    notify_mexc_entry_hit,
    notify_mexc_position_closed,
    notify_mexc_tp50_bep,
    notify_new_setup,
)


def _ticker(price=100.0, oi=1_000_000.0, vol=20_000_000.0, high=105.0, low=95.0):
    return {
        "lastPrice": price,
        "holdVol": oi,
        "amount24": vol,
        "high24Price": high,
        "lower24Price": low,
        "bid1": price * 0.9999,
        "ask1": price * 1.0001,
    }


def _rt_cfg(**kw):
    base = {
        "auto_pair_min_volume": 2_000_000.0,
        "event_price_burst_pct": 1.2,
        "event_oi_spike_pct": 1.5,
        "event_btc_shock_pct": 0.8,
        "event_cooldown_minutes": 30,
        "event_max_pairs_per_trigger": 5,
        "telegram_enabled": True,
        "telegram_bot_token": "12345:TEST_TOKEN",
        "telegram_chat_id": "999999",
        "telegram_notify_new_setup": True,
        "telegram_notify_entry_hit": True,
        "telegram_notify_tp50_bep": True,
        "telegram_notify_tp_sl": True,
    }
    base.update(kw)
    return base


def test_event_radar_detects_burst_oi_btc_shock_and_enforces_cooldown():
    radar = EventRadar()
    contracts = [
        {"symbol": "BTC_USDT"},
        {"symbol": "SOL_USDT"},
        {"symbol": "ARB_USDT"},
        {"symbol": "ILLIQUID_USDT"},
    ]
    rt = _rt_cfg()

    # Poll 1 (baseline): must not trigger on cold start
    t0 = 1_700_000_000.0
    res1 = radar.evaluate_tickers(
        contracts,
        {
            "BTC_USDT": _ticker(price=90000.0, oi=500_000.0),
            "SOL_USDT": _ticker(price=100.0, oi=1_000_000.0),
            "ARB_USDT": _ticker(price=1.0, oi=1_000_000.0),
            "ILLIQUID_USDT": _ticker(price=1.0, vol=50_000.0),
        },
        rt,
        now_s=t0,
    )
    assert res1["triggered"] == []
    assert res1["tracked_symbols"] == 3  # ILLIQUID_USDT filtered out

    # Poll 2 (60s later): SOL price burst (+2.0%), ARB OI spike (+2.5%), BTC shock (-1.0%)
    t1 = t0 + 60.0
    res2 = radar.evaluate_tickers(
        contracts,
        {
            "BTC_USDT": _ticker(price=89100.0, oi=500_000.0),
            "SOL_USDT": _ticker(price=102.0, oi=1_000_000.0),
            "ARB_USDT": _ticker(price=1.001, oi=1_025_000.0),
            "ILLIQUID_USDT": _ticker(price=1.5, vol=50_000.0),
        },
        rt,
        now_s=t1,
    )
    assert res2["btc_shock"] is not None
    assert res2["btc_shock"]["direction"] == "DOWN"
    syms = [x["symbol"] for x in res2["triggered"]]
    assert "SOL_USDT" in syms
    assert "ARB_USDT" in syms
    assert "ILLIQUID_USDT" not in syms

    # Record cooldown -> next poll should skip SOL_USDT & ARB_USDT unless ignore_cooldown=True
    radar.record_triggered(res2["triggered"], cooldown_minutes=30, now_s=t1)
    res3 = radar.evaluate_tickers(
        contracts,
        {
            "BTC_USDT": _ticker(price=89000.0, oi=500_000.0),
            "SOL_USDT": _ticker(price=104.0, oi=1_000_000.0),
            "ARB_USDT": _ticker(price=1.002, oi=1_050_000.0),
        },
        rt,
        now_s=t1 + 45.0,
    )
    assert [x["symbol"] for x in res3["triggered"] if x["symbol"] in {"SOL_USDT", "ARB_USDT"}] == []

    res4 = radar.evaluate_tickers(
        contracts,
        {
            "BTC_USDT": _ticker(price=89000.0, oi=500_000.0),
            "SOL_USDT": _ticker(price=106.0, oi=1_000_000.0),
            "ARB_USDT": _ticker(price=1.003, oi=1_080_000.0),
        },
        rt,
        now_s=t1 + 90.0,
        ignore_cooldown=True,
    )
    assert "SOL_USDT" in [x["symbol"] for x in res4["triggered"]]


class _FakeTgResp:
    def __init__(self, ok=True, status=200):
        self.status_code = status
        self.is_error = status >= 400
        self.text = '{"ok": true}' if ok else '{"ok": false, "description": "bad"}'
        self._ok = ok

    def json(self):
        return {"ok": self._ok, "description": "" if self._ok else "bad"}


class _FakeTgClient:
    def __init__(self):
        self.sent: list[dict] = []

    async def post(self, url, json=None):
        self.sent.append({"url": url, "json": json})
        return _FakeTgResp(ok=True)


@pytest.mark.asyncio
async def test_telegram_notifications_respect_master_and_granular_flags():
    client = _FakeTgClient()

    # Master switch OFF -> nothing sent
    assert (
        await notify_new_setup(
            _rt_cfg(telegram_enabled=False),
            {"symbol": "SOL_USDT", "decision": "LONG", "entry_price": 100, "stop_loss": 98, "take_profit": 105, "confidence": 82, "risk_reward_ratio": 2.5},
            client=client,
        )
        is False
    )
    assert len(client.sent) == 0

    # Granular flag OFF for entry_hit -> skipped; new_setup ON -> sent
    assert (
        await notify_mexc_entry_hit(
            _rt_cfg(telegram_notify_entry_hit=False),
            symbol="SOL_USDT",
            decision="LONG",
            strategy="TREND_PULLBACK",
            fill_price=100.0,
            stop_loss=98.0,
            take_profit=105.0,
            client=client,
        )
        is False
    )
    assert len(client.sent) == 0

    assert (
        await notify_new_setup(
            _rt_cfg(),
            {
                "symbol": "SOL_USDT",
                "strategy_used": "TREND_PULLBACK",
                "decision": "LONG",
                "entry_type": "LIMIT",
                "entry_price": 100.0,
                "stop_loss": 98.0,
                "take_profit": 105.0,
                "risk_reward_ratio": 2.5,
                "confidence": 85,
                "pair_selection_mode": "AI_EVENT_DRIVEN",
                "event_triggers": ["price_burst:+1.8%"],
            },
            client=client,
        )
        is True
    )
    assert "SETUP BARU: <code>SOL_USDT</code> (LONG)" in client.sent[-1]["json"]["text"]
    assert "<code>100</code>" in client.sent[-1]["json"]["text"]
    assert "<code>98</code>" in client.sent[-1]["json"]["text"]
    assert "<code>105</code>" in client.sent[-1]["json"]["text"]
    assert "price_burst:+1.8%" in client.sent[-1]["json"]["text"]

    assert (
        await notify_mexc_tp50_bep(
            _rt_cfg(),
            symbol="SOL_USDT",
            decision="LONG",
            event_label="AUTO SL→BEP",
            price=102.5,
            bep_price=100.12,
            pct=50,
            client=client,
        )
        is True
    )
    assert "AUTO SL→BEP (MEXC)" in client.sent[-1]["json"]["text"]

    assert (
        await notify_mexc_position_closed(
            _rt_cfg(),
            symbol="SOL_USDT",
            decision="LONG",
            new_status="HIT_TP",
            close_reason="TP_HIT",
            close_price=105.0,
            realized_pnl=12.5,
            fee_usdt=0.25,
            client=client,
        )
        is True
    )
    assert "HIT TP (MEXC): <code>SOL_USDT</code>" in client.sent[-1]["json"]["text"]


def test_scanner_settings_api_persists_event_radar_and_telegram(api_client, monkeypatch):
    resp = api_client.post(
        "/api/scanner/settings",
        json={
            "pair_selection_mode": "AI_AUTOPILOT",
            "autopilot_event_radar_enabled": True,
            "event_radar_poll_seconds": 25,
            "event_price_burst_pct": 1.4,
            "event_oi_spike_pct": 2.0,
            "event_btc_shock_pct": 0.9,
            "event_cooldown_minutes": 45,
            "event_max_pairs_per_trigger": 4,
            "telegram_enabled": True,
            "telegram_bot_token": "123456789:ABCDEF_SECRET_TOKEN",
            "telegram_chat_id": "-100987654321",
            "telegram_notify_new_setup": True,
            "telegram_notify_entry_hit": True,
            "telegram_notify_tp50_bep": False,
            "telegram_notify_tp_sl": True,
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["pair_selection_mode"] == "AI_AUTOPILOT"
    assert body["autopilot_event_radar_enabled"] is True
    assert body["event_radar_poll_seconds"] == 25
    assert body["event_price_burst_pct"] == 1.4
    assert body["event_oi_spike_pct"] == 2.0
    assert body["event_btc_shock_pct"] == 0.9
    assert body["event_cooldown_minutes"] == 45
    assert body["event_max_pairs_per_trigger"] == 4
    assert body["telegram_enabled"] is True
    assert body["has_telegram_bot_token"] is True
    assert "ABCDEF_SECRET_TOKEN" not in body["telegram_bot_token_masked"]
    assert body["telegram_chat_id"] == "-100987654321"
    assert body["telegram_notify_tp50_bep"] is False

    # Scanner status reports the Hybrid Event Radar as active on top of AI_AUTOPILOT
    st_resp = api_client.get("/api/scanner/status")
    assert st_resp.status_code == 200
    st = st_resp.json()
    assert st["pair_selection_mode"] == "AI_AUTOPILOT"
    assert st["event_radar"]["active"] is True

    # Test Telegram endpoint uses saved credentials when body is empty
    from app.web import dashboard as dash_mod

    async def fake_tg_test(token, chat_id):
        assert token == "123456789:ABCDEF_SECRET_TOKEN"
        assert chat_id == "-100987654321"
        return {"success": True, "message": "Pesan uji berhasil dikirim ke Telegram."}

    monkeypatch.setattr(dash_mod, "test_telegram_connection", fake_tg_test)
    t_resp = api_client.post("/api/telegram/test", json={})
    assert t_resp.status_code == 200
    assert t_resp.json()["success"] is True

    # Clear Telegram token
    c_resp = api_client.post("/api/scanner/settings", json={"clear_telegram_bot_token": True})
    assert c_resp.status_code == 200
    assert c_resp.json()["has_telegram_bot_token"] is False


def test_event_radar_candle_close_confirmation_queue_merges_and_flushes_after_close():
    radar = EventRadar()
    # Start at minute :02 of a Min15 candle (900s bucket)
    bucket_start = 1_700_000_100  # divisible by 900? Let's align cleanly
    bucket_start = (1_700_000_000 // 900) * 900
    t_mid1 = float(bucket_start + 120)
    t_mid2 = float(bucket_start + 400)
    t_before_grace = float(bucket_start + 900 + 3)
    t_after_close = float(bucket_start + 900 + 6)

    q1 = radar.enqueue_pending(
        [{"symbol": "SOL_USDT", "anomaly_score": 55.0, "amount24": 50e6, "triggers": ["price_burst:+1.3%"], "ticker": _ticker(price=101.0)}],
        step_seconds=900,
        interval_label="Min15",
        total_contracts=200,
        now_s=t_mid1,
    )
    assert q1 == 1

    # Second anomaly on same symbol + another symbol mid-candle -> merges triggers & keeps highest score
    q2 = radar.enqueue_pending(
        [
            {"symbol": "SOL_USDT", "anomaly_score": 72.0, "amount24": 50e6, "triggers": ["oi_spike:+2.1%"], "ticker": _ticker(price=102.0)},
            {"symbol": "ARB_USDT", "anomaly_score": 60.0, "amount24": 20e6, "triggers": ["price_burst:+1.4%"], "ticker": _ticker(price=1.05)},
        ],
        step_seconds=900,
        interval_label="Min15",
        now_s=t_mid2,
    )
    assert q2 == 2

    # Before candle close + 5s grace -> nothing flushed yet
    ready_early, _ = radar.pop_ready_for_close(max_pairs=5, now_s=t_before_grace)
    assert ready_early == []
    st = radar.get_status(active=True)
    assert st["pending_count"] == 2
    assert set(st["pending_symbols"]) == {"SOL_USDT", "ARB_USDT"}

    # After candle close + 5s grace -> flushes sorted by anomaly_score with merged triggers & refreshed ticker
    ready, meta = radar.pop_ready_for_close(
        max_pairs=5,
        latest_tickers={"SOL_USDT": _ticker(price=103.5)},
        now_s=t_after_close,
    )
    assert [x["symbol"] for x in ready] == ["SOL_USDT", "ARB_USDT"]
    assert ready[0]["anomaly_score"] == 72.0
    assert set(ready[0]["triggers"]) == {"price_burst:+1.3%", "oi_spike:+2.1%"}
    assert ready[0]["ticker"]["lastPrice"] == 103.5
    assert meta["candle_interval"] == "Min15"
    assert meta["total_contracts"] == 200
    assert radar.get_status(active=True)["pending_count"] == 0
