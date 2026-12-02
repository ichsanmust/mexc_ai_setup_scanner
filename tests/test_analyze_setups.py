"""Unit tests for scripts.analyze_setups historical audit calculations."""

from datetime import datetime, timedelta
from decimal import Decimal

from app.models import TradeSetup
from scripts.analyze_setups import build_report, compute_diagnostics, compute_group_stats, load_rows


def _make_setup(
    *,
    symbol: str = "ETH_USDT",
    strategy: str = "TREND_PULLBACK",
    decision: str = "LONG",
    regime: str = "TRENDING_UP",
    entry_type: str = "LIMIT",
    entry: float = 100.0,
    sl: float = 95.0,
    tp: float = 110.0,
    rr: float = 2.0,
    confidence: int = 84,
    status: str = "HIT_TP",
    created_at: datetime | None = None,
    entry_hit_at: datetime | None = None,
    tp50_hit_at: datetime | None = None,
    missed_tp_at: datetime | None = None,
    llm_model: str = "google/gemini-2.5-flash",
) -> TradeSetup:
    now = created_at or datetime(2026, 12, 1, 9, 0, 0)
    return TradeSetup(
        symbol=symbol,
        strategy_used=strategy,
        decision=decision,
        market_regime=regime,
        entry_type=entry_type,
        entry_price=Decimal(str(entry)),
        stop_loss=Decimal(str(sl)),
        take_profit=Decimal(str(tp)),
        risk_reward_ratio=Decimal(str(rr)),
        confidence=confidence,
        llm_model=llm_model,
        invalidation_reason="test",
        rationale="test",
        status=status,
        entry_hit_at=entry_hit_at,
        tp50_hit_at=tp50_hit_at,
        missed_tp_at=missed_tp_at,
        expires_at=now + timedelta(hours=12),
        created_at=now,
        features_snapshot={
            "htf_1h": {"ema_bias": "BULLISH_ALIGNED", "structure_bias": "HH_HL"},
            "ltf_15m": {"ema_bias": "BULLISH_ALIGNED", "dss": 45.0, "dss_cross_up": True, "volume_ratio": 1.4},
        },
        ai_payload={},
    )


def test_analyze_setups_expectancy_pf_and_diagnostics(db_session):
    db, _, _ = db_session
    t0 = datetime(2026, 12, 1, 2, 0, 0)  # ASIA session
    t1 = datetime(2026, 12, 1, 14, 0, 0)  # NY_OVERLAP session

    setups = [
        # 1. Entered Win (+2.0R)
        _make_setup(symbol="ETH_USDT", rr=2.0, status="HIT_TP", created_at=t0, entry_hit_at=t0, tp50_hit_at=t0),
        # 2. Entered Loss (-1.0R) that hit TP50 first
        _make_setup(symbol="SOL_USDT", rr=2.0, status="HIT_SL", created_at=t1, entry_hit_at=t1, tp50_hit_at=t1),
        # 3. Entered Loss (-1.0R) on SOL_USDT again -> triggers worst_symbols (>=2 losses)
        _make_setup(symbol="SOL_USDT", rr=2.0, status="HIT_SL", created_at=t1, entry_hit_at=t1),
        # 4. Entered BEP (0.0R)
        _make_setup(symbol="BTC_USDT", rr=2.0, status="BEP", created_at=t0, entry_hit_at=t0),
        # 5. LIMIT SL No Entry (excluded from entered win/loss, counted in sl_no_entry)
        _make_setup(symbol="ARB_USDT", rr=2.0, status="HIT_SL", created_at=t0, entry_hit_at=None),
        # 6. LIMIT Expired with missed_tp
        _make_setup(symbol="DOGE_USDT", rr=2.0, status="EXPIRED", created_at=t1, entry_hit_at=None, missed_tp_at=t1),
    ]
    db.add_all(setups)
    db.commit()

    rows = load_rows(db=db)
    assert len(rows) == 6

    # Exclude BEP: 1 win (+2R), 2 losses (-2R) -> win_rate=33.3%, total_r=0.0, exp_r=0.0, PF=1.0
    stats_no_bep = compute_group_stats(rows, include_bep=False)
    assert stats_no_bep["win"] == 1
    assert stats_no_bep["loss"] == 2
    assert stats_no_bep["bep"] == 1
    assert stats_no_bep["sl_no_entry"] == 1
    assert stats_no_bep["win_rate"] == 33.3
    assert stats_no_bep["total_r"] == 0.0
    assert stats_no_bep["expectancy_r"] == 0.0
    assert stats_no_bep["profit_factor"] == 1.0

    # Include BEP: 1 win, 2 loss, 1 bep -> closed=4, win_rate=25.0%
    stats_with_bep = compute_group_stats(rows, include_bep=True)
    assert stats_with_bep["closed"] == 4
    assert stats_with_bep["win_rate"] == 25.0

    diag = compute_diagnostics(rows)
    assert diag["tp50_total"] == 2
    assert diag["tp50_to_tp"] == 1
    assert diag["tp50_to_sl"] == 1
    assert diag["tp50_reversal_sl_pct"] == 50.0
    assert diag["missed_tp_total"] == 1
    assert diag["sl_no_entry_total"] == 1
    assert len(diag["worst_symbols"]) == 1
    assert diag["worst_symbols"][0][0] == "SOL_USDT"

    report = build_report(rows)
    assert "ASIA (00-07 UTC)" in report["by_session_utc"]
    assert "NY_OVERLAP (13-17 UTC)" in report["by_session_utc"]
    assert "TREND_PULLBACK" in report["by_strategy"]
