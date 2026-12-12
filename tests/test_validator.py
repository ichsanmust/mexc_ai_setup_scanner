"""Unit tests for deterministic Risk & Math Guard."""

from datetime import timedelta
from decimal import Decimal

from app.core.validator import validate_and_guard_setup
from app.models import TradeSetup, utcnow
from app.schemas import AISetupDecision


def _make_decision(**overrides) -> AISetupDecision:
    base = {
        "symbol": "ETH_USDT",
        "strategy_used": "TREND_PULLBACK",
        "decision": "LONG",
        "market_regime": "TRENDING_UP",
        "entry_type": "LIMIT",
        "entry_price": 3000.0,
        "stop_loss": 2950.0,
        "take_profit": 3100.0,
        "risk_reward_ratio": 2.0,
        "confidence": 82,
        "invalidation_reason": "Break below 2950 swing low",
        "rationale": "HTF uptrend + pullback to EMA21",
    }
    base.update(overrides)
    return AISetupDecision(**base)


def test_validator_rejects_low_confidence_and_clears_prices():
    d = _make_decision(confidence=74)
    ok, normalized, reason = validate_and_guard_setup(d)
    assert ok is False
    assert "74 < threshold 75" in reason
    assert normalized.decision == "NO_TRADE"
    assert normalized.entry_type == "NONE"
    assert normalized.entry_price is None
    assert normalized.stop_loss is None
    assert normalized.take_profit is None


def test_validator_rejects_invalid_long_and_short_geometry():
    bad_long = _make_decision(decision="LONG", entry_price=3000.0, stop_loss=3010.0, take_profit=3100.0)
    ok_l, _, reason_l = validate_and_guard_setup(bad_long)
    assert ok_l is False
    assert "Invalid LONG geometry" in reason_l

    bad_short = _make_decision(decision="SHORT", entry_price=3000.0, stop_loss=3050.0, take_profit=3020.0)
    ok_s, _, reason_s = validate_and_guard_setup(bad_short)
    assert ok_s is False
    assert "Invalid SHORT geometry" in reason_s


def test_validator_recomputes_rr_and_enforces_strategy_minimum():
    # AI claims RR 2.5, but actual is (3080-3000)/(3000-2950) = 1.6 < 1.8 for TREND_PULLBACK
    d = _make_decision(
        strategy_used="TREND_PULLBACK",
        entry_price=3000.0,
        stop_loss=2950.0,
        take_profit=3080.0,
        risk_reward_ratio=2.5,
    )
    ok, _, reason = validate_and_guard_setup(d)
    assert ok is False
    assert "1.60 < minimum 1.80" in reason

    # MEAN_REVERSION_SCALP allows 1.5
    d_mr = _make_decision(
        strategy_used="MEAN_REVERSION_SCALP",
        market_regime="RANGING",
        entry_price=3000.0,
        stop_loss=2950.0,
        take_profit=3080.0,
    )
    ok_mr, norm_mr, _ = validate_and_guard_setup(d_mr)
    assert ok_mr is True
    assert norm_mr.risk_reward_ratio == 1.6


def test_validator_blocks_duplicate_open_setup(db_session):
    db, _, _ = db_session
    now = utcnow()
    existing = TradeSetup(
        symbol="ETH_USDT",
        strategy_used="TREND_PULLBACK",
        decision="LONG",
        market_regime="TRENDING_UP",
        entry_type="LIMIT",
        entry_price=Decimal("3000.0"),
        stop_loss=Decimal("2950.0"),
        take_profit=Decimal("3100.0"),
        risk_reward_ratio=Decimal("2.0"),
        confidence=85,
        invalidation_reason="test",
        rationale="test",
        status="OPEN",
        expires_at=now + timedelta(hours=12),
        features_snapshot={},
        ai_payload={},
    )
    db.add(existing)
    db.commit()

    dup = _make_decision(symbol="ETH_USDT", decision="LONG", strategy_used="TREND_PULLBACK")
    ok, _, reason = validate_and_guard_setup(dup, db=db)
    assert ok is False
    assert "Duplicate OPEN setup" in reason

    # Same symbol + decision on a DIFFERENT strategy is allowed for multi-strategy confluence & analytics
    other_strat = _make_decision(
        symbol="ETH_USDT",
        decision="LONG",
        strategy_used="BREAKOUT_MOMENTUM",
        entry_price=3000.0,
        stop_loss=2950.0,
        take_profit=3100.0,
    )
    ok_other, norm_other, reason_other = validate_and_guard_setup(other_strat, db=db)
    assert ok_other is True
    assert reason_other == "APPROVED"
    assert norm_other.strategy_used == "BREAKOUT_MOMENTUM"

    # Opposite direction (SHORT) on the same symbol with active LONG setup must be blocked
    opp_strat = _make_decision(
        symbol="ETH_USDT",
        decision="SHORT",
        strategy_used="MEAN_REVERSION_SCALP",
        entry_price=3000.0,
        stop_loss=3050.0,
        take_profit=2900.0,
    )
    ok_opp, _, reason_opp = validate_and_guard_setup(opp_strat, db=db)
    assert ok_opp is False
    assert "Conflicting active LONG setup" in reason_opp


def test_validator_enforces_atr_bounds_and_market_limit_entry_sanity():
    snap = {
        "market_ticker": {"last_price": 100.0},
        "ltf_15m": {"close": 100.0, "atr14": 2.0},
    }
    # 1. SL too tight (< 0.35 * 2.0 = 0.70)
    tight_sl = _make_decision(
        entry_type="LIMIT", entry_price=100.0, stop_loss=99.6, take_profit=105.0, risk_reward_ratio=12.5
    )
    ok_t, _, reason_t = validate_and_guard_setup(tight_sl, snapshot=snap)
    assert ok_t is False
    assert "SL too tight" in reason_t

    # 2. LIMIT LONG placed way above live price (> 100 + 0.25*2 = 100.5)
    bad_limit = _make_decision(entry_type="LIMIT", entry_price=102.0, stop_loss=99.0, take_profit=110.0)
    ok_l, _, reason_l = validate_and_guard_setup(bad_limit, snapshot=snap)
    assert ok_l is False
    assert "above live price" in reason_l

    # 3. MARKET entry within 0.75x ATR (1.5) is re-anchored to live_price=100.0
    mkt = _make_decision(entry_type="MARKET", entry_price=100.8, stop_loss=98.0, take_profit=105.0)
    ok_m, norm_m, _ = validate_and_guard_setup(mkt, snapshot=snap)
    assert ok_m is True
    assert norm_m.entry_price == 100.0


def test_validator_crosschecks_checklist_when_present():
    from app.schemas import SetupChecklist

    # 1. rr_ok=False must be rejected
    bad_rr = _make_decision(
        checklist=SetupChecklist(
            htf_trend_ok=True,
            pullback_or_level_ok=True,
            trigger_candle_ok=True,
            volume_ok=True,
            momentum_ok=True,
            rr_ok=False,
        )
    )
    ok_rr, _, reason_rr = validate_and_guard_setup(bad_rr)
    assert ok_rr is False
    assert "Checklist inconsistent" in reason_rr

    # 2. volume_ok=True when actual LTF volume_ratio < 1.0 must be rejected
    snap_low_vol = {
        "market_ticker": {"last_price": 100.0},
        "ltf_15m": {"close": 100.0, "atr14": 2.0, "volume_ratio": 0.65},
    }
    bad_vol = _make_decision(
        entry_type="LIMIT",
        entry_price=100.0,
        stop_loss=97.0,
        take_profit=106.0,
        checklist=SetupChecklist(
            htf_trend_ok=True,
            pullback_or_level_ok=True,
            trigger_candle_ok=True,
            volume_ok=True,
            momentum_ok=True,
            rr_ok=True,
        ),
    )
    ok_vol, _, reason_vol = validate_and_guard_setup(bad_vol, snapshot=snap_low_vol)
    assert ok_vol is False
    assert "volume_ok is true" in reason_vol


def test_validator_risk_profile_adjusts_confidence_and_rr():
    # Setup with confidence=58 and R:R=1.6 (below TREND_PULLBACK standard min_rr=1.8)
    dec = _make_decision(
        strategy_used="TREND_PULLBACK",
        confidence=58,
        entry_price=100.0,
        stop_loss=95.0,
        take_profit=108.0,  # R:R = 8/5 = 1.6
    )

    # min_confidence is always respected without silent cap
    ok_c, _, reason_c = validate_and_guard_setup(dec, min_confidence=70, risk_profile="MODERATE")
    assert ok_c is False
    assert "Confidence 58 < threshold 70" in reason_c

    # When min_confidence=55, CONSERVATIVE still rejects R:R 1.6 < 1.8
    ok_cons, _, reason_cons = validate_and_guard_setup(dec, min_confidence=55, risk_profile="CONSERVATIVE")
    assert ok_cons is False
    assert "R:R 1.60 < minimum 1.80" in reason_cons

    # MODERATE lowers min_rr by 0.2 (1.8 -> 1.6) -> accepted!
    ok_m, norm_m, _ = validate_and_guard_setup(dec, min_confidence=55, risk_profile="MODERATE")
    assert ok_m is True
    assert norm_m.risk_reward_ratio == 1.6

    # AGGRESSIVE lowers min_rr by 0.3 (1.8 -> 1.5) -> accepted!
    ok_a, norm_a, _ = validate_and_guard_setup(dec, min_confidence=55, risk_profile="AGGRESSIVE")
    assert ok_a is True
    assert norm_a.risk_reward_ratio == 1.6


def test_validator_enforces_hard_filters_f1_to_f4():
    base_snap = {
        "market_ticker": {"last_price": 100.0},
        "htf_1h": {"ema_bias": "BULLISH_ALIGNED"},
        "ltf_15m": {"close": 100.0, "atr14": 2.0, "dss": 50.0},
        "market_context": {
            "btc": {
                "htf": {"ema_bias": "BULLISH_ALIGNED"},
                "ltf": {"ema_bias": "BULLISH_ALIGNED"},
            }
        },
    }

    # F1: HTF MIXED requires confidence > 85 (except AGGRESSIVE)
    mixed_snap = {**base_snap, "htf_1h": {"ema_bias": "MIXED"}}
    d_mixed_low = _make_decision(
        entry_price=100.0, stop_loss=97.0, take_profit=106.0, confidence=85
    )
    ok, _, reason = validate_and_guard_setup(d_mixed_low, snapshot=mixed_snap, risk_profile="CONSERVATIVE")
    assert ok is False
    assert "Hard filter F1" in reason

    d_mixed_high = _make_decision(
        entry_price=100.0, stop_loss=97.0, take_profit=106.0, confidence=86
    )
    ok_h, _, _ = validate_and_guard_setup(d_mixed_high, snapshot=mixed_snap, risk_profile="CONSERVATIVE")
    assert ok_h is True

    ok_agg, _, _ = validate_and_guard_setup(d_mixed_low, snapshot=mixed_snap, risk_profile="AGGRESSIVE")
    assert ok_agg is True

    # F2: LTF DSS directional filter
    dss_high_snap = {**base_snap, "ltf_15m": {"close": 100.0, "atr14": 2.0, "dss": 74.5}}
    d_long = _make_decision(decision="LONG", entry_price=100.0, stop_loss=97.0, take_profit=106.0)
    ok_dss_l, _, reason_dss_l = validate_and_guard_setup(d_long, snapshot=dss_high_snap)
    assert ok_dss_l is False
    assert "Hard filter F2" in reason_dss_l

    dss_low_snap = {**base_snap, "ltf_15m": {"close": 100.0, "atr14": 2.0, "dss": 24.0}}
    d_short = _make_decision(decision="SHORT", entry_price=100.0, stop_loss=103.0, take_profit=94.0)
    ok_dss_s, _, reason_dss_s = validate_and_guard_setup(d_short, snapshot=dss_low_snap)
    assert ok_dss_s is False
    assert "Hard filter F2" in reason_dss_s

    # F3: SCALP_LIQUIDITY_SWEEP_REVERSAL counter-trend HTF forbidden
    bear_htf_snap = {**base_snap, "htf_1h": {"ema_bias": "BEARISH_ALIGNED"}}
    d_scalp_long = _make_decision(
        strategy_used="SCALP_LIQUIDITY_SWEEP_REVERSAL",
        decision="LONG",
        entry_price=100.0,
        stop_loss=97.0,
        take_profit=106.0,
    )
    ok_f3, _, reason_f3 = validate_and_guard_setup(d_scalp_long, snapshot=bear_htf_snap)
    assert ok_f3 is False
    assert "Hard filter F3" in reason_f3

    # F4 / BTC context filter for scalp strategies
    btc_bear_snap = {
        **base_snap,
        "market_context": {
            "btc": {
                "htf": {"ema_bias": "BEARISH_ALIGNED"},
                "ltf": {"ema_bias": "BEARISH_ALIGNED"},
            }
        },
    }
    ok_f4, _, reason_f4 = validate_and_guard_setup(d_scalp_long, snapshot=btc_bear_snap)
    assert ok_f4 is False
    assert "Hard filter BTC" in reason_f4

    d_mr_long = _make_decision(
        strategy_used="MEAN_REVERSION_SCALP",
        decision="LONG",
        entry_price=100.0,
        stop_loss=97.0,
        take_profit=105.0,
    )
    ok_mr_btc, _, reason_mr_btc = validate_and_guard_setup(d_mr_long, snapshot=btc_bear_snap)
    assert ok_mr_btc is False
    assert "Hard filter BTC" in reason_mr_btc


def test_validator_enforces_sl_cooldown_and_directional_exposure_cap(db_session):
    db, _, _ = db_session
    from app.models import AppSetting

    now = utcnow()
    # 1. Recent HIT_SL on NEAR_USDT within 90m cooldown -> must block new setup on NEAR_USDT
    recent_sl = TradeSetup(
        symbol="NEAR_USDT",
        strategy_used="TREND_PULLBACK",
        decision="LONG",
        market_regime="TRENDING_UP",
        entry_type="LIMIT",
        entry_price=Decimal("5.0"),
        stop_loss=Decimal("4.8"),
        take_profit=Decimal("5.4"),
        risk_reward_ratio=Decimal("2.0"),
        confidence=82,
        invalidation_reason="test",
        rationale="test",
        status="HIT_SL",
        resolved_at=now - timedelta(minutes=20),
        expires_at=now + timedelta(hours=12),
        features_snapshot={},
        ai_payload={},
    )
    db.add(recent_sl)
    db.commit()

    d_near = _make_decision(symbol="NEAR_USDT", decision="LONG")
    ok_cd, _, reason_cd = validate_and_guard_setup(d_near, db=db)
    assert ok_cd is False
    assert "SL cooldown active" in reason_cd

    # 2. Directional exposure cap: set max_active_same_direction=2, seed 2 active LONG symbols -> 3rd LONG blocked
    db.add(AppSetting(key="max_active_same_direction", value="2", description="test cap"))
    for sym in ("BTC_USDT", "SOL_USDT"):
        db.add(
            TradeSetup(
                symbol=sym,
                strategy_used="TREND_PULLBACK",
                decision="LONG",
                market_regime="TRENDING_UP",
                entry_type="LIMIT",
                entry_price=Decimal("100.0"),
                stop_loss=Decimal("95.0"),
                take_profit=Decimal("110.0"),
                risk_reward_ratio=Decimal("2.0"),
                confidence=82,
                invalidation_reason="test",
                rationale="test",
                status="OPEN",
                expires_at=now + timedelta(hours=12),
                features_snapshot={},
                ai_payload={},
            )
        )
    db.commit()

    d_third_long = _make_decision(symbol="AVAX_USDT", decision="LONG")
    ok_cap, _, reason_cap = validate_and_guard_setup(d_third_long, db=db)
    assert ok_cap is False
    assert "Directional exposure cap" in reason_cap

    # Opposite direction (SHORT) is unaffected by LONG cap
    d_short = _make_decision(
        symbol="AVAX_USDT", decision="SHORT", entry_price=100.0, stop_loss=105.0, take_profit=90.0
    )
    ok_short, _, _ = validate_and_guard_setup(d_short, db=db)
    assert ok_short is True


def test_validator_auto_pads_sl_hugging_sr_and_respects_setting(db_session):
    db, _, _ = db_session
    from app.models import AppSetting

    short_snap = {
        "market_ticker": {"last_price": 100.0},
        "htf_1h": {"ema_bias": "BEARISH_ALIGNED", "nearest_resistance": 105.0},
        "ltf_15m": {
            "close": 100.0,
            "atr14": 1.0,
            "dss": 60.0,
            "volume_ratio": 1.4,
            "nearest_resistance": 101.0,
            "recent_swing_high": 100.6,
            "recent_candles": [{"high": 100.9, "low": 99.7}],
        },
    }

    # 1. SHORT SL sitting right on nearest_resistance (101.0) -> auto-padded to 101.4 (+0.4x ATR)
    d_short_tight = _make_decision(
        symbol="WIF_USDT",
        decision="SHORT",
        entry_price=100.0,
        stop_loss=101.0,
        take_profit=97.0,
    )
    ok, norm, reason = validate_and_guard_setup(d_short_tight, snapshot=short_snap)
    assert ok is True, reason
    assert norm.stop_loss == 101.4
    assert "SL auto-pad" in norm.rationale

    # 2. SHORT SL already safe above resistance + buffer (101.5 >= 101.4) -> left untouched
    d_short_safe = _make_decision(
        symbol="WIF_USDT",
        decision="SHORT",
        entry_price=100.0,
        stop_loss=101.5,
        take_profit=96.0,
    )
    ok_safe, norm_safe, reason_safe = validate_and_guard_setup(d_short_safe, snapshot=short_snap)
    assert ok_safe is True, reason_safe
    assert norm_safe.stop_loss == 101.5
    assert "SL auto-pad" not in norm_safe.rationale

    # 3. LONG SL sitting right on nearest_support (99.0) -> auto-padded to 98.6 (-0.4x ATR)
    long_snap = {
        "market_ticker": {"last_price": 100.0},
        "htf_1h": {"ema_bias": "BULLISH_ALIGNED", "nearest_support": 95.0},
        "ltf_15m": {
            "close": 100.0,
            "atr14": 1.0,
            "dss": 40.0,
            "volume_ratio": 1.4,
            "nearest_support": 99.0,
            "recent_swing_low": 99.4,
            "recent_candles": [{"high": 100.3, "low": 99.1}],
        },
    }
    d_long_tight = _make_decision(
        symbol="SUI_USDT",
        decision="LONG",
        entry_price=100.0,
        stop_loss=99.0,
        take_profit=103.0,
    )
    ok_l, norm_l, reason_l = validate_and_guard_setup(d_long_tight, snapshot=long_snap)
    assert ok_l is True, reason_l
    assert norm_l.stop_loss == 98.6
    assert "SL auto-pad" in norm_l.rationale

    # 4. Disabled when sl_sr_buffer_atr=0 -> SL stays untouched at 101.0
    ok_off, norm_off, _ = validate_and_guard_setup(
        d_short_tight, snapshot=short_snap, sl_sr_buffer_atr_override=0.0
    )
    assert ok_off is True
    assert norm_off.stop_loss == 101.0

    # 5. Respects DB AppSetting sl_sr_buffer_atr (0.5 -> 101.5)
    db.add(AppSetting(key="sl_sr_buffer_atr", value="0.5", description="test sl buffer"))
    db.commit()
    ok_db, norm_db, reason_db = validate_and_guard_setup(d_short_tight, db=db, snapshot=short_snap)
    assert ok_db is True, reason_db
    assert norm_db.stop_loss == 101.5


def test_validator_btc_intraday_gate_blocks_opposing_trend_but_allows_contrarian(db_session):
    db, _, _ = db_session
    from app.models import AppSetting

    # Isolate the F5 intraday gate from the F6 BTC HTF alignment gate (covered in its own tests)
    db.add(AppSetting(key="btc_alignment_mode", value="OFF", description="isolate F5"))
    db.commit()

    btc_up_snap = {
        "market_ticker": {"last_price": 100.0},
        "htf_1h": {"ema_bias": "BEARISH_ALIGNED"},
        "ltf_15m": {"close": 100.0, "atr14": 1.0, "dss": 60.0, "volume_ratio": 1.4},
        "market_context": {
            "btc": {
                "htf": {"ema_bias": "BEARISH_ALIGNED"},
                "ltf": {
                    "close": 44500.0,
                    "ema50": 44000.0,
                    "ema_bias": "BULLISH_ALIGNED",
                    "ema21_slope_pct": 0.14,
                    "return_1h_pct": 1.45,
                    "volume_ratio": 1.6,
                },
            }
        },
    }

    # 1. Trend pullback SHORT on altcoin is blocked while BTC is surging UP
    d_trend_short = _make_decision(
        symbol="ETH_USDT",
        strategy_used="TREND_PULLBACK",
        decision="SHORT",
        entry_price=100.0,
        stop_loss=102.0,
        take_profit=95.0,
    )
    ok_t, _, reason_t = validate_and_guard_setup(d_trend_short, db=db, snapshot=btc_up_snap)
    assert ok_t is False
    assert "BTC Intraday Gate" in reason_t

    # 2. Contrarian squeeze LONG is allowed (and same-direction with BTC UP)
    d_sq_long = _make_decision(
        symbol="ETH_USDT",
        strategy_used="SWING_CONTRARIAN_SQUEEZE",
        decision="LONG",
        entry_price=100.0,
        stop_loss=98.0,
        take_profit=106.0,
    )
    ok_sq, _, reason_sq = validate_and_guard_setup(d_sq_long, db=db, snapshot=btc_up_snap)
    assert ok_sq is True, reason_sq

    # 3. Disabling btc_reversal_guard_enabled in DB lets the trend SHORT pass
    db.add(AppSetting(key="btc_reversal_guard_enabled", value="false", description="disable btc gate"))
    db.commit()
    ok_off, _, reason_off = validate_and_guard_setup(d_trend_short, db=db, snapshot=btc_up_snap)
    assert ok_off is True, reason_off


def test_validator_rejects_limit_setup_already_near_or_past_tp():
    # Case 1: ZETA_USDT-like case — live price (0.03718) is already ABOVE TP (0.03702)
    d_past = _make_decision(
        symbol="ZETA_USDT",
        strategy_used="BREAKOUT_MOMENTUM",
        decision="LONG",
        entry_type="LIMIT",
        entry_price=0.03535,
        stop_loss=0.03455,
        take_profit=0.03702,
    )
    snap_past = {
        "market_ticker": {"last_price": 0.03718},
        "ltf_15m": {"close": 0.03718, "atr14": 0.0008, "dss": 55.0},
        "htf_1h": {"ema_bias": "BULLISH_ALIGNED"},
    }
    ok_past, _, reason_past = validate_and_guard_setup(d_past, snapshot=snap_past)
    assert ok_past is False
    assert "already past TP" in reason_past

    # Case 2: LIMIT LONG where live price is 72% of the way to TP -> rejected (>= 65%)
    d_near = _make_decision(
        symbol="ZETA_USDT",
        strategy_used="BREAKOUT_MOMENTUM",
        decision="LONG",
        entry_type="LIMIT",
        entry_price=100.0,
        stop_loss=98.0,
        take_profit=105.0,
    )
    snap_near = {
        "market_ticker": {"last_price": 103.6},  # 3.6 / 5.0 = 72%
        "ltf_15m": {"close": 103.6, "atr14": 2.0, "dss": 55.0},
        "htf_1h": {"ema_bias": "BULLISH_ALIGNED"},
    }
    ok_near, _, reason_near = validate_and_guard_setup(d_near, snapshot=snap_near)
    assert ok_near is False
    assert "too close to TP" in reason_near

    # Case 3: LIMIT LONG where live price is only 30% of the way to TP -> allowed
    snap_ok = {
        "market_ticker": {"last_price": 101.5},  # 1.5 / 5.0 = 30%
        "ltf_15m": {"close": 101.5, "atr14": 2.0, "dss": 55.0},
        "htf_1h": {"ema_bias": "BULLISH_ALIGNED"},
    }
    ok_fresh, _, reason_fresh = validate_and_guard_setup(d_near, snapshot=snap_ok)
    assert ok_fresh is True, reason_fresh

    # Case 4: LIMIT SHORT where live price is already 70% toward TP -> rejected
    d_short = _make_decision(
        symbol="ZETA_USDT",
        strategy_used="BREAKOUT_MOMENTUM",
        decision="SHORT",
        entry_type="LIMIT",
        entry_price=100.0,
        stop_loss=102.0,
        take_profit=95.0,
    )
    snap_short_near = {
        "market_ticker": {"last_price": 96.5},  # (100 - 96.5) / 5.0 = 70%
        "ltf_15m": {"close": 96.5, "atr14": 2.0, "dss": 45.0},
        "htf_1h": {"ema_bias": "BEARISH_ALIGNED"},
    }
    ok_sh, _, reason_sh = validate_and_guard_setup(d_short, snapshot=snap_short_near)
    assert ok_sh is False
    assert "too close to TP" in reason_sh
