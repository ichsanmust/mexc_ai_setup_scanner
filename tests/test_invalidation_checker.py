"""Unit tests for deterministic and AI setup invalidation checker."""

from datetime import timedelta
from decimal import Decimal

from app.core.invalidation_checker import evaluate_setup_invalidation_deterministic
from app.models import TradeSetup, utcnow


def _make_setup(**overrides) -> TradeSetup:
    now = utcnow()
    defaults = dict(
        symbol="BTC_USDT",
        strategy_used="TREND_PULLBACK",
        decision="LONG",
        market_regime="TRENDING_UP",
        entry_type="LIMIT",
        entry_price=Decimal("100.0"),
        stop_loss=Decimal("95.0"),
        take_profit=Decimal("110.0"),
        risk_reward_ratio=Decimal("2.0"),
        confidence=85,
        invalidation_reason="Close 15m di bawah 95",
        rationale="Bullish pullback",
        status="OPEN",
        expires_at=now + timedelta(hours=12),
        features_snapshot={"htf_1h": {"interval": "Min60"}, "ltf_15m": {"interval": "Min15"}},
        ai_payload={},
    )
    defaults.update(overrides)
    return TradeSetup(**defaults)


def test_deterministic_invalidated_when_close_breaches_invalidation_price_open():
    setup = _make_setup(status="OPEN", invalidation_price=Decimal("97.0"))
    status, detail = evaluate_setup_invalidation_deterministic(
        setup,
        htf_summary={"interval": "Min60", "ema_bias": "BULLISH_ALIGNED"},
        ltf_summary={"interval": "Min15", "close": 96.5, "ema50": 98.0, "ema_bias": "MIXED"},
        live_price=96.5,
    )
    assert status == "INVALIDATED"
    assert "OPEN" in detail
    assert "97" in detail


def test_deterministic_warning_when_htf_flips_on_entered_setup():
    setup = _make_setup(status="ENTRY_HIT", decision="LONG")
    status, detail = evaluate_setup_invalidation_deterministic(
        setup,
        htf_summary={"interval": "Min60", "ema_bias": "BEARISH_ALIGNED"},
        ltf_summary={"interval": "Min15", "close": 98.0, "ema50": 99.5, "ema_bias": "BEARISH_ALIGNED"},
        live_price=98.0,
    )
    assert status == "WARNING"
    assert "BEARISH_ALIGNED" in detail


def test_deterministic_warning_when_near_stop_loss():
    setup = _make_setup(status="MANUAL_TAKEN", decision="LONG", entry_price=Decimal("100.0"), stop_loss=Decimal("95.0"))
    status, detail = evaluate_setup_invalidation_deterministic(
        setup,
        htf_summary={"interval": "Min60", "ema_bias": "BULLISH_ALIGNED"},
        ltf_summary={"interval": "Min15", "close": 96.0, "ema50": 97.0, "ema_bias": "MIXED"},
        live_price=96.0,
    )
    assert status == "WARNING"
    assert "Stop Loss" in detail


def test_deterministic_valid_when_structure_holds():
    setup = _make_setup(status="OPEN", decision="SHORT", entry_price=Decimal("100.0"), stop_loss=Decimal("105.0"), take_profit=Decimal("90.0"))
    status, detail = evaluate_setup_invalidation_deterministic(
        setup,
        htf_summary={"interval": "Min60", "ema_bias": "BEARISH_ALIGNED"},
        ltf_summary={"interval": "Min15", "close": 99.0, "ema50": 101.0, "ema_bias": "BEARISH_ALIGNED"},
        live_price=99.0,
    )
    assert status == "VALID"
    assert "SHORT" in detail


def test_deterministic_warning_on_opposing_btc_intraday_reversal():
    short_setup = _make_setup(
        symbol="SOL_USDT",
        status="ENTRY_HIT",
        decision="SHORT",
        entry_price=Decimal("100.0"),
        stop_loss=Decimal("105.0"),
        take_profit=Decimal("90.0"),
    )
    status_w, detail_w = evaluate_setup_invalidation_deterministic(
        short_setup,
        htf_summary={"interval": "Min60", "ema_bias": "BEARISH_ALIGNED"},
        ltf_summary={"interval": "Min15", "close": 100.5, "ema50": 101.0, "ema_bias": "BEARISH_ALIGNED"},
        live_price=100.5,
        btc_reversal={"direction": "UP", "move_pct": 1.35, "reason": "lonjakan cepat +1.35%"},
    )
    assert status_w == "WARNING"
    assert "BTC Reversal UP" in detail_w

    # Same-direction BTC reversal (DOWN for SHORT) does NOT trigger warning
    status_ok, _ = evaluate_setup_invalidation_deterministic(
        short_setup,
        htf_summary={"interval": "Min60", "ema_bias": "BEARISH_ALIGNED"},
        ltf_summary={"interval": "Min15", "close": 99.0, "ema50": 101.0, "ema_bias": "BEARISH_ALIGNED"},
        live_price=99.0,
        btc_reversal={"direction": "DOWN", "move_pct": -1.4, "reason": "penurunan cepat -1.40%"},
    )
    assert status_ok == "VALID"
