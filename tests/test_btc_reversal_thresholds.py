"""BTC Intraday Reversal: separate ALARM threshold (radar/invalidation) and GATE threshold (validator).

Replay 4-12 Des 2026 (setups searah BTC HTF): gate paling efektif di 1.0% (setup yang dibuat saat BTC baru
berbalik PF 0.29-0.62), sedangkan alarm posisi berjalan paling efektif di 1.5-2.0% (1.0% menutup posisi
bagus terlalu cepat).
"""

from decimal import Decimal

from app.config import settings
from app.core.invalidation_checker import evaluate_setup_invalidation_deterministic
from app.core.runtime_settings import resolve_runtime_settings
from app.core.validator import validate_and_guard_setup
from app.models import AppSetting
from tests.test_invalidation_checker import _make_setup
from tests.test_validator import _make_decision


def _btc_up_snapshot(return_1h_pct: float) -> dict:
    """BTC 15m impulse UP of `return_1h_pct` (no structure trigger: ema bias MIXED, low volume)."""
    return {
        "market_ticker": {"last_price": 100.0},
        "htf_1h": {"ema_bias": "BEARISH_ALIGNED"},
        "ltf_15m": {"close": 100.0, "atr14": 1.0, "dss": 50.0, "volume_ratio": 1.2},
        "market_context": {
            "btc": {
                "htf": {"ema_bias": "BEARISH_ALIGNED"},
                "ltf": {
                    "close": 44500.0,
                    "ema50": 44600.0,
                    "ema_bias": "MIXED",
                    "ema21_slope_pct": 0.0,
                    "return_1h_pct": return_1h_pct,
                    "volume_ratio": 1.0,
                },
            }
        },
    }


def _short():
    return _make_decision(
        symbol="ETH_USDT", strategy_used="TREND_PULLBACK", decision="SHORT", market_regime="TRENDING_DOWN",
        entry_price=100.0, stop_loss=102.0, take_profit=96.0,
    )


def test_defaults_alarm_1_5_and_gate_1_0(db_session):
    db, _, _ = db_session
    cfg = resolve_runtime_settings(db)
    assert cfg["btc_reversal_pct_threshold"] == 1.5
    assert cfg["btc_reversal_gate_pct_threshold"] == 1.0
    assert settings.btc_reversal_gate_pct_threshold <= settings.btc_reversal_pct_threshold


def test_gate_uses_its_own_threshold(db_session, monkeypatch):
    db, _, _ = db_session
    db.add(AppSetting(key="btc_alignment_mode", value="OFF", description="isolate gate"))
    db.add(AppSetting(key="tp_max_rr", value="0", description="isolate gate"))
    db.commit()

    # BTC +1.2% in 1H: above the gate (1.0%) but below the alarm (1.5%) -> new SHORT is held
    ok, _, reason = validate_and_guard_setup(_short(), db=db, snapshot=_btc_up_snapshot(1.2))
    assert ok is False and "BTC Intraday Gate" in reason

    # Raising only the gate threshold lets it through; the alarm threshold no longer affects the gate
    db.add(AppSetting(key="btc_reversal_gate_pct_threshold", value="1.5", description="gate"))
    db.add(AppSetting(key="btc_reversal_pct_threshold", value="0.5", description="alarm"))
    db.commit()
    ok2, _, reason2 = validate_and_guard_setup(_short(), db=db, snapshot=_btc_up_snapshot(1.2))
    assert ok2 is True, reason2


def test_settings_api_roundtrip_gate_threshold(api_client):
    r = api_client.post("/api/scanner/settings", json={"btc_reversal_gate_pct_threshold": 0.8, "btc_reversal_pct_threshold": 1.7})
    assert r.status_code == 200
    body = api_client.get("/api/scanner/settings").json()
    assert body["btc_reversal_gate_pct_threshold"] == 0.8
    assert body["btc_reversal_pct_threshold"] == 1.7
    assert api_client.post("/api/scanner/settings", json={"btc_reversal_gate_pct_threshold": 9}).status_code == 422


def test_btc_reversal_warning_advises_closing_filled_position_and_cancelling_open_order():
    common = dict(
        htf_summary={"interval": "Min60", "ema_bias": "BULLISH_ALIGNED"},
        ltf_summary={"interval": "Min15", "close": 100.2, "ema50": 99.0, "ema_bias": "BULLISH_ALIGNED"},
        live_price=100.2,
        btc_reversal={"direction": "DOWN", "move_pct": -1.6, "reason": "penurunan cepat -1.60%"},
    )
    filled = _make_setup(symbol="SOL_USDT", status="ENTRY_HIT")
    status, detail = evaluate_setup_invalidation_deterministic(filled, **common)
    assert status == "WARNING" and "tutup posisi" in detail

    pending = _make_setup(symbol="SOL_USDT", status="OPEN")
    status_o, detail_o = evaluate_setup_invalidation_deterministic(pending, **common)
    assert status_o == "WARNING" and "batalkan order entry" in detail_o


def test_adverse_move_warning_tells_trader_to_let_sl_work():
    setup = _make_setup(symbol="SOL_USDT", status="ENTRY_HIT", entry_price=Decimal("100"), stop_loss=Decimal("95"))
    status, detail = evaluate_setup_invalidation_deterministic(
        setup,
        htf_summary={"interval": "Min60", "ema_bias": "BULLISH_ALIGNED"},
        ltf_summary={"interval": "Min15", "close": 96.0, "ema50": 99.0, "ema_bias": "MIXED"},
        live_price=96.0,
    )
    assert status == "WARNING" and "Biarkan SL bekerja" in detail
