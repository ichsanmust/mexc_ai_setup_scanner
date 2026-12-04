from datetime import datetime, timedelta
from decimal import Decimal

from app.models import ScanEvaluation, ScanRun, TradeSetup


def _make_run(db, *, started_at: datetime, setups_created_count: int = 0, status: str = "COMPLETED", n_evals: int = 2):
    run = ScanRun(
        strategy="TREND_PULLBACK",
        status=status,
        setups_created_count=setups_created_count,
        started_at=started_at,
        finished_at=started_at + timedelta(seconds=10) if status != "RUNNING" else None,
    )
    db.add(run)
    db.flush()
    for i in range(n_evals):
        db.add(
            ScanEvaluation(
                scan_run_id=run.id,
                symbol=f"SYM{i}_USDT",
                strategy_used="TREND_PULLBACK",
                raw_decision="NO_TRADE",
                rejection_reason="skip",
            )
        )
    db.commit()
    db.refresh(run)
    return run


def _attach_setup(db, scan_run_id: int, symbol: str = "SOL_USDT"):
    now = datetime(2026, 11, 20, 5, 0, 0)
    s = TradeSetup(
        scan_run_id=scan_run_id,
        symbol=symbol,
        strategy_used="TREND_PULLBACK",
        decision="LONG",
        market_regime="TRENDING_UP",
        entry_type="LIMIT",
        entry_price=Decimal("100.0"),
        stop_loss=Decimal("95.0"),
        take_profit=Decimal("110.0"),
        risk_reward_ratio=Decimal("2.0"),
        confidence=85,
        invalidation_reason="SL tembus",
        rationale="Keep me",
        status="HIT_TP",
        expires_at=now + timedelta(hours=12),
        features_snapshot={},
        ai_payload={},
    )
    db.add(s)
    db.commit()
    db.refresh(s)
    return s


def test_smart_prune_only_empty_before_date_preserves_setups_and_running(api_client, db_session):
    db, _, _ = db_session

    # 1. Old empty run (2026-11-20 UTC) -> SHOULD BE PRUNED
    r_old_empty_id = _make_run(db, started_at=datetime(2026, 11, 20, 4, 0, 0), setups_created_count=0, n_evals=3).id
    # 2. Old run WITH setup (2026-11-20 UTC) -> MUST BE KEPT when only_empty=True
    r_old_with_setup_id = _make_run(db, started_at=datetime(2026, 11, 20, 5, 0, 0), setups_created_count=1, n_evals=2).id
    s_keep_id = _attach_setup(db, r_old_with_setup_id, symbol="SOL_USDT").id
    # 3. Old RUNNING run (2026-11-20 UTC) -> MUST NEVER BE PRUNED
    r_old_running_id = _make_run(db, started_at=datetime(2026, 11, 20, 6, 0, 0), setups_created_count=0, status="RUNNING", n_evals=1).id
    # 4. Newer empty run (2026-12-03 UTC) -> AFTER cutoff, MUST BE KEPT
    r_new_empty_id = _make_run(db, started_at=datetime(2026, 12, 3, 4, 0, 0), setups_created_count=0, n_evals=2).id

    # Dry-run preview first
    prev = api_client.post(
        "/api/scanner/runs/prune",
        json={"before_date": "2026-11-25", "tz_offset": -420, "only_empty": True, "dry_run": True},
    )
    assert prev.status_code == 200
    pb = prev.json()
    assert pb["dry_run"] is True
    assert pb["runs_matched"] == 1
    assert pb["evaluations_matched"] == 3
    assert pb["runs_deleted"] == 0
    assert db.get(ScanRun, r_old_empty_id) is not None

    # Actual prune (only_empty=True)
    res = api_client.post(
        "/api/scanner/runs/prune",
        json={"before_date": "2026-11-25", "tz_offset": -420, "only_empty": True, "dry_run": False},
    )
    assert res.status_code == 200
    rb = res.json()
    assert rb["runs_deleted"] == 1
    assert rb["evaluations_deleted"] == 3

    db.expire_all()
    assert db.get(ScanRun, r_old_empty_id) is None
    assert db.query(ScanEvaluation).filter(ScanEvaluation.scan_run_id == r_old_empty_id).count() == 0
    assert db.get(ScanRun, r_old_with_setup_id) is not None
    assert db.get(ScanRun, r_old_running_id) is not None
    assert db.get(ScanRun, r_new_empty_id) is not None
    assert db.get(TradeSetup, s_keep_id) is not None

    # Prune with only_empty=False -> deletes r_old_with_setup, keeps TradeSetup intact with scan_run_id=None
    res_all = api_client.post(
        "/api/scanner/runs/prune",
        json={"before_date": "2026-11-25", "tz_offset": -420, "only_empty": False, "dry_run": False},
    )
    assert res_all.status_code == 200
    assert res_all.json()["runs_deleted"] == 1
    db.expire_all()
    assert db.get(ScanRun, r_old_with_setup_id) is None
    kept_setup = db.get(TradeSetup, s_keep_id)
    assert kept_setup is not None
    assert kept_setup.scan_run_id is None
