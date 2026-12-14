"""Comprehensive unit & API tests for Automation Phase 1 (Config, Portfolio State, Hard Risk Engine, Audit Logs)."""

from datetime import datetime, timedelta
from decimal import Decimal

import pytest

from app.automation import (
    EntryRiskRequest,
    HardRiskEngine,
    OpenPositionSnapshot,
    PortfolioStateSnapshot,
    PositionActionRiskRequest,
    build_portfolio_state,
    get_or_create_automation_config,
    persist_circuit_event_if_needed,
    record_ai_decision_log,
    resolve_agent_llm_config,
    set_kill_switch,
    update_automation_config,
)
from app.models import AIModel, AppSetting, OrderExecution, RiskCircuitEvent, TradeSetup, utcnow


def _make_active_config(db, **overrides):
    base = {
        "enabled": True,
        "mode": "PAPER",
        "max_open_positions": 3,
        "max_same_direction": 2,
        "max_daily_loss_pct": 3.0,
        "max_risk_per_trade_pct": 1.0,
        "max_spread_pct": 0.15,
        "losing_streak_limit": 3,
        "cooldown_minutes": 240,
        "symbol_sl_cooldown_minutes": 90,
        "min_entry_confidence": 75,
        "min_hold_minutes": 15,
        "position_action_cooldown_minutes": 10,
    }
    base.update(overrides)
    return update_automation_config(db, base)


def _make_portfolio(now: datetime, **overrides) -> PortfolioStateSnapshot:
    base = dict(
        captured_at=now,
        mode="PAPER",
        equity_usdt=1000.0,
        available_balance_usdt=900.0,
        used_margin_usdt=100.0,
        open_positions=[],
        daily_realized_pnl_usdt=0.0,
        daily_unrealized_pnl_usdt=0.0,
        daily_total_pnl_usdt=0.0,
        daily_pnl_pct=0.0,
        consecutive_losses=0,
        recent_sl_by_symbol={},
        active_circuit_events=[],
    )
    base.update(overrides)
    return PortfolioStateSnapshot(**base)


def _make_entry_req(**overrides) -> EntryRiskRequest:
    base = dict(
        symbol="SOL_USDT",
        direction="LONG",
        entry_price=150.0,
        stop_loss=145.0,
        take_profit=165.0,
        confidence=82.0,
        risk_usdt=8.0,
        spread_pct=0.04,
        position_size_multiplier=1.0,
    )
    base.update(overrides)
    return EntryRiskRequest(**base)


def _make_open_pos(symbol="BTC_USDT", direction="LONG", pos_id="mexc:1") -> OpenPositionSnapshot:
    return OpenPositionSnapshot(
        position_id=pos_id,
        setup_id=1,
        symbol=symbol,
        direction=direction,
        entry_price=100.0,
        stop_loss=95.0,
        take_profit=110.0,
        margin_usdt=50.0,
        risk_usdt=5.0,
        unrealized_pnl_usdt=2.0,
        realized_pnl_usdt=0.0,
        remaining_pct=100.0,
        opened_at=utcnow() - timedelta(minutes=30),
    )


def test_resolve_agent_llm_config_supports_single_and_cross_provider(db_session):
    db, _, _ = db_session
    for k, v in [
        ("commandcode_api_key", "cc-key"),
        ("openrouter_api_key", "or-key"),
        ("custom_llm_base_url", "https://custom.local/v1/chat/completions"),
        ("custom_llm_api_key", "custom-key"),
    ]:
        row = db.query(AppSetting).filter(AppSetting.key == k).first()
        if row:
            row.value = v
        else:
            db.add(AppSetting(key=k, value=v))
    db.add(
        AIModel(
            name="Custom Fast Model",
            model_id="custom/qwen-fast",
            provider="custom",
            is_active=False,
            is_custom=True,
        )
    )
    db.commit()

    # 1) Default (all overrides empty): all roles use the same Active Model
    cfg = get_or_create_automation_config(db)
    entry_default = resolve_agent_llm_config(db, "entry_agent", cfg)
    pm_default = resolve_agent_llm_config(db, "position_manager", cfg)
    assert entry_default["model_id"] == pm_default["model_id"]

    # 2) Multi-model & cross-provider overrides
    cfg = update_automation_config(
        db,
        {
            "entry_agent_model_id": "anthropic/claude-3.7-sonnet",  # openrouter in seed
            "position_manager_routine_model_id": "custom/qwen-fast",  # custom provider
        },
    )
    entry_cfg = resolve_agent_llm_config(db, "entry_agent", cfg)
    routine_cfg = resolve_agent_llm_config(db, "position_manager_routine", cfg)
    pm_cfg = resolve_agent_llm_config(db, "position_manager", cfg)

    assert entry_cfg["provider"] == "openrouter"
    assert entry_cfg["model_id"] == "anthropic/claude-3.7-sonnet"
    assert entry_cfg["api_key"] == "or-key"

    assert routine_cfg["provider"] == "custom"
    assert routine_cfg["model_id"] == "custom/qwen-fast"
    assert routine_cfg["api_key"] == "custom-key"

    # Unset role still inherits Active Model
    assert pm_cfg["model_id"] == pm_default["model_id"]


def test_risk_engine_entry_pass_and_multiplier_clamp(db_session):
    db, _, _ = db_session
    now = datetime(2026, 12, 7, 10, 0, 0)
    cfg = _make_active_config(db)
    portfolio = _make_portfolio(now)

    # AI tries to oversize multiplier to 2.5 -> hard clamped to 1.0
    res = HardRiskEngine.evaluate_entry(cfg, portfolio, _make_entry_req(position_size_multiplier=2.5), now=now)
    assert res.allowed is True
    assert res.clamped_multiplier == 1.0

    # AI tries 0.1 -> clamped to 0.5
    res_low = HardRiskEngine.evaluate_entry(cfg, portfolio, _make_entry_req(position_size_multiplier=0.1), now=now)
    assert res_low.allowed is True
    assert res_low.clamped_multiplier == 0.5


def test_risk_engine_blocks_kill_switch_and_off_mode(db_session):
    db, _, _ = db_session
    now = datetime(2026, 12, 7, 10, 0, 0)
    portfolio = _make_portfolio(now)

    cfg_off = get_or_create_automation_config(db)
    res_off = HardRiskEngine.evaluate_entry(cfg_off, portfolio, _make_entry_req(), now=now)
    assert res_off.allowed is False
    assert res_off.reject_code == "AUTOMATION_DISABLED"

    _make_active_config(db)
    cfg_killed = set_kill_switch(db, active=True, reason="BTC flash crash")
    res_killed = HardRiskEngine.evaluate_entry(cfg_killed, portfolio, _make_entry_req(), now=now)
    assert res_killed.allowed is False
    assert res_killed.reject_code == "KILL_SWITCH_ACTIVE"

    # Releasing kill switch re-allows entries
    cfg_resumed = set_kill_switch(db, active=False, reason="Market stable")
    res_ok = HardRiskEngine.evaluate_entry(cfg_resumed, portfolio, _make_entry_req(), now=now)
    assert res_ok.allowed is True


def test_risk_engine_daily_loss_and_losing_streak_circuit_breakers(db_session):
    db, _, _ = db_session
    now = datetime(2026, 12, 7, 14, 30, 0)
    cfg = _make_active_config(db, max_daily_loss_pct=3.0, losing_streak_limit=3, cooldown_minutes=180)

    # Daily loss limit hit (-3.5% <= -3.0%)
    pf_loss = _make_portfolio(now, equity_usdt=965.0, daily_pnl_pct=-3.5)
    res_dl = HardRiskEngine.evaluate_entry(cfg, pf_loss, _make_entry_req(), now=now)
    assert res_dl.allowed is False
    assert res_dl.reject_code == "DAILY_LOSS_LIMIT_HIT"
    assert res_dl.triggered_circuit_event is not None
    assert res_dl.triggered_circuit_event["event_type"] == "DAILY_LOSS_HIT"
    assert res_dl.triggered_circuit_event["paused_until"] == datetime(2026, 12, 8, 0, 0, 0)

    ev = persist_circuit_event_if_needed(db, res_dl)
    assert ev is not None
    assert ev.event_type == "DAILY_LOSS_HIT"

    # Losing streak limit hit (3 consecutive losses)
    pf_streak = _make_portfolio(now, consecutive_losses=3)
    res_st = HardRiskEngine.evaluate_entry(cfg, pf_streak, _make_entry_req(), now=now)
    assert res_st.allowed is False
    assert res_st.reject_code == "LOSING_STREAK_LIMIT_HIT"
    assert res_st.triggered_circuit_event is not None
    assert res_st.triggered_circuit_event["paused_until"] == now + timedelta(minutes=180)


def test_risk_engine_exposure_cooldown_confidence_risk_and_spread_guards(db_session):
    db, _, _ = db_session
    now = datetime(2026, 12, 7, 10, 0, 0)
    cfg = _make_active_config(
        db,
        max_open_positions=3,
        max_same_direction=2,
        symbol_sl_cooldown_minutes=90,
        min_entry_confidence=75,
        max_risk_per_trade_pct=1.0,
        max_spread_pct=0.15,
    )

    # Max same direction (2 LONG open -> block 3rd LONG, allow SHORT)
    pf_2long = _make_portfolio(
        now,
        open_positions=[
            _make_open_pos("BTC_USDT", "LONG", "mexc:1"),
            _make_open_pos("ETH_USDT", "LONG", "mexc:2"),
        ],
    )
    res_same = HardRiskEngine.evaluate_entry(cfg, pf_2long, _make_entry_req(symbol="SOL_USDT", direction="LONG"), now=now)
    assert res_same.allowed is False
    assert res_same.reject_code == "MAX_SAME_DIRECTION"

    res_opp = HardRiskEngine.evaluate_entry(
        cfg,
        pf_2long,
        _make_entry_req(symbol="SOL_USDT", direction="SHORT", entry_price=150.0, stop_loss=155.0, take_profit=135.0),
        now=now,
    )
    assert res_opp.allowed is True

    # Max open positions (3 open)
    pf_full = _make_portfolio(
        now,
        open_positions=[
            _make_open_pos("BTC_USDT", "LONG", "mexc:1"),
            _make_open_pos("ETH_USDT", "LONG", "mexc:2"),
            _make_open_pos("ARB_USDT", "SHORT", "mexc:3"),
        ],
    )
    res_full = HardRiskEngine.evaluate_entry(cfg, pf_full, _make_entry_req(symbol="SOL_USDT"), now=now)
    assert res_full.allowed is False
    assert res_full.reject_code == "MAX_OPEN_POSITIONS"

    # Duplicate open symbol
    res_dup = HardRiskEngine.evaluate_entry(
        cfg,
        _make_portfolio(now, open_positions=[_make_open_pos("SOL_USDT", "LONG", "mexc:1")]),
        _make_entry_req(symbol="SOL_USDT"),
        now=now,
    )
    assert res_dup.allowed is False
    assert res_dup.reject_code == "SYMBOL_ALREADY_OPEN"

    # Symbol SL cooldown
    pf_sl = _make_portfolio(now, recent_sl_by_symbol={"SOL_USDT": now - timedelta(minutes=25)})
    res_cd = HardRiskEngine.evaluate_entry(cfg, pf_sl, _make_entry_req(symbol="SOL_USDT"), now=now)
    assert res_cd.allowed is False
    assert res_cd.reject_code == "SYMBOL_SL_COOLDOWN"

    # Low confidence
    res_conf = HardRiskEngine.evaluate_entry(cfg, _make_portfolio(now), _make_entry_req(confidence=68.0), now=now)
    assert res_conf.allowed is False
    assert res_conf.reject_code == "LOW_CONFIDENCE"

    # Max risk per trade (15 USDT on 1000 equity = 1.5% > 1.0%)
    res_risk = HardRiskEngine.evaluate_entry(cfg, _make_portfolio(now, equity_usdt=1000.0), _make_entry_req(risk_usdt=15.0), now=now)
    assert res_risk.allowed is False
    assert res_risk.reject_code == "MAX_RISK_PER_TRADE"

    # Spread too wide (0.22% > 0.15%)
    res_spread = HardRiskEngine.evaluate_entry(cfg, _make_portfolio(now), _make_entry_req(spread_pct=0.22), now=now)
    assert res_spread.allowed is False
    assert res_spread.reject_code == "SPREAD_TOO_WIDE"


def test_risk_engine_position_actions_sl_tightening_and_anti_panic(db_session):
    db, _, _ = db_session
    now = datetime(2026, 12, 7, 12, 0, 0)
    cfg = _make_active_config(db, min_hold_minutes=15, position_action_cooldown_minutes=10)
    # Even when Kill Switch is active, reduce-only / SL tightening actions remain allowed
    cfg = set_kill_switch(db, active=True, reason="Emergency stop")

    # LONG: widening SL (94 < 95) forbidden
    res_widen = HardRiskEngine.evaluate_position_action(
        cfg,
        PositionActionRiskRequest(
            symbol="SOL_USDT",
            direction="LONG",
            action="MOVE_SL",
            entry_price=100.0,
            current_stop_loss=95.0,
            new_stop_loss=94.0,
            current_price=103.0,
        ),
        now=now,
    )
    assert res_widen.allowed is False
    assert res_widen.reject_code == "SL_WIDENING_FORBIDDEN"

    # LONG: tightening SL to BEP (100.1 > 95.0 and < 103.0) allowed
    res_tight = HardRiskEngine.evaluate_position_action(
        cfg,
        PositionActionRiskRequest(
            symbol="SOL_USDT",
            direction="LONG",
            action="MOVE_SL",
            entry_price=100.0,
            current_stop_loss=95.0,
            new_stop_loss=100.1,
            current_price=103.0,
        ),
        now=now,
    )
    assert res_tight.allowed is True

    # SHORT: widening SL (106 > 105) forbidden, tightening (100 < 105 and > 97) allowed
    res_short_widen = HardRiskEngine.evaluate_position_action(
        cfg,
        PositionActionRiskRequest(
            symbol="SOL_USDT",
            direction="SHORT",
            action="MOVE_SL",
            entry_price=100.0,
            current_stop_loss=105.0,
            new_stop_loss=106.0,
            current_price=97.0,
        ),
        now=now,
    )
    assert res_short_widen.allowed is False
    assert res_short_widen.reject_code == "SL_WIDENING_FORBIDDEN"

    # CLOSE_NOW within min_hold_minutes blocked unless severe_invalidation=True
    res_panic = HardRiskEngine.evaluate_position_action(
        cfg,
        PositionActionRiskRequest(
            symbol="SOL_USDT",
            direction="LONG",
            action="CLOSE_NOW",
            entry_price=100.0,
            current_stop_loss=95.0,
            opened_at=now - timedelta(minutes=5),
            severe_invalidation=False,
        ),
        now=now,
    )
    assert res_panic.allowed is False
    assert res_panic.reject_code == "MIN_HOLD_TIME"

    res_severe = HardRiskEngine.evaluate_position_action(
        cfg,
        PositionActionRiskRequest(
            symbol="SOL_USDT",
            direction="LONG",
            action="CLOSE_NOW",
            entry_price=100.0,
            current_stop_loss=95.0,
            opened_at=now - timedelta(minutes=5),
            severe_invalidation=True,
        ),
        now=now,
    )
    assert res_severe.allowed is True

    # PARTIAL_CLOSE blocked during action cooldown
    res_cd = HardRiskEngine.evaluate_position_action(
        cfg,
        PositionActionRiskRequest(
            symbol="SOL_USDT",
            direction="LONG",
            action="PARTIAL_CLOSE",
            entry_price=100.0,
            current_stop_loss=95.0,
            partial_close_pct=50.0,
            last_action_at=now - timedelta(minutes=3),
        ),
        now=now,
    )
    assert res_cd.allowed is False
    assert res_cd.reject_code == "ACTION_COOLDOWN"


def test_build_portfolio_state_aggregates_orders_pnl_and_losses(db_session):
    db, _, _ = db_session
    now = datetime(2026, 12, 7, 12, 0, 0)

    setup = TradeSetup(
        symbol="SOL_USDT",
        strategy_used="TREND_PULLBACK",
        decision="LONG",
        market_regime="TRENDING_UP",
        entry_type="LIMIT",
        entry_price=Decimal("150.0"),
        stop_loss=Decimal("145.0"),
        take_profit=Decimal("165.0"),
        risk_reward_ratio=Decimal("3.0"),
        confidence=85,
        invalidation_reason="Close below 145",
        rationale="Strong pullback",
        status="TAKEN",
        expires_at=now + timedelta(hours=12),
        features_snapshot={},
        ai_payload={},
    )
    db.add(setup)
    db.commit()
    db.refresh(setup)

    # 1 active LONG position + 2 recent closed losses today
    db.add_all(
        [
            OrderExecution(
                setup_id=setup.id,
                external_oid="oid_open_1",
                symbol="SOL_USDT",
                side="OPEN_LONG",
                order_type="LIMIT",
                open_type="ISOLATED",
                leverage=5,
                vol=Decimal("10"),
                margin_usdt=Decimal("100"),
                risk_usdt=Decimal("10"),
                entry_price=Decimal("150"),
                avg_fill_price=Decimal("150"),
                stop_loss=Decimal("145"),
                take_profit=Decimal("165"),
                status="FILLED",
                filled_at=now - timedelta(minutes=40),
                raw_response={"synced_unrealized_pnl_usdt": 12.5, "synced_margin_usdt": 100.0},
            ),
            OrderExecution(
                setup_id=setup.id,
                external_oid="oid_loss_1",
                symbol="ETH_USDT",
                side="OPEN_SHORT",
                order_type="LIMIT",
                open_type="ISOLATED",
                leverage=5,
                vol=Decimal("5"),
                margin_usdt=Decimal("50"),
                risk_usdt=Decimal("10"),
                entry_price=Decimal("3000"),
                stop_loss=Decimal("3050"),
                take_profit=Decimal("2850"),
                realized_pnl_usdt=Decimal("-10.0"),
                close_reason="HIT_SL",
                status="CLOSED",
                closed_at=now - timedelta(hours=1),
            ),
            OrderExecution(
                setup_id=setup.id,
                external_oid="oid_loss_2",
                symbol="ARB_USDT",
                side="OPEN_LONG",
                order_type="LIMIT",
                open_type="ISOLATED",
                leverage=5,
                vol=Decimal("100"),
                margin_usdt=Decimal("50"),
                risk_usdt=Decimal("10"),
                entry_price=Decimal("1.0"),
                stop_loss=Decimal("0.95"),
                take_profit=Decimal("1.15"),
                realized_pnl_usdt=Decimal("-15.0"),
                close_reason="HIT_SL",
                status="CLOSED",
                closed_at=now - timedelta(minutes=20),
            ),
        ]
    )
    db.commit()

    snap = build_portfolio_state(
        db,
        account_balance={"equity": 987.5, "available_balance": 887.5, "position_margin": 100.0},
        now=now,
        mode="LIVE",
    )
    assert snap.open_positions_count == 1
    assert snap.long_count == 1
    assert snap.short_count == 0
    assert snap.daily_realized_pnl_usdt == pytest.approx(-25.0)
    assert snap.daily_unrealized_pnl_usdt == pytest.approx(12.5)
    assert snap.daily_total_pnl_usdt == pytest.approx(-12.5)
    assert snap.daily_pnl_pct == pytest.approx(-1.25)
    assert snap.consecutive_losses == 2
    assert "ARB_USDT" in snap.recent_sl_by_symbol
    assert "ETH_USDT" in snap.recent_sl_by_symbol


def test_automation_phase1_api_endpoints(api_client, db_session):
    db, _, _ = db_session

    # 1. GET config (defaults OFF)
    r_get = api_client.get("/api/automation/config")
    assert r_get.status_code == 200
    body = r_get.json()
    assert body["enabled"] is False
    assert body["mode"] == "OFF"
    assert body["kill_switch_active"] is False
    assert "entry_agent" in body["resolved_models"]
    assert body["resolved_models"]["entry_agent"]["is_override"] is False

    # 2. POST config update (including per-role model override)
    r_upd = api_client.post(
        "/api/automation/config",
        json={
            "enabled": True,
            "mode": "PAPER",
            "max_open_positions": 4,
            "max_same_direction": 2,
            "max_daily_loss_pct": 2.5,
            "entry_agent_model_id": "google/gemini-2.5-flash",
        },
    )
    assert r_upd.status_code == 200
    upd = r_upd.json()
    assert upd["enabled"] is True
    assert upd["mode"] == "PAPER"
    assert upd["max_open_positions"] == 4
    assert upd["max_daily_loss_pct"] == 2.5
    assert upd["entry_agent_model_id"] == "google/gemini-2.5-flash"
    assert upd["resolved_models"]["entry_agent"]["is_override"] is True

    # 3. POST kill switch ON -> creates MANUAL_KILL circuit event
    r_ks = api_client.post("/api/automation/kill-switch", json={"active": True, "reason": "Test panic stop"})
    assert r_ks.status_code == 200
    assert r_ks.json()["kill_switch_active"] is True

    r_ev = api_client.get("/api/automation/circuit-events?active_only=true")
    assert r_ev.status_code == 200
    events = r_ev.json()["items"]
    assert len(events) == 1
    assert events[0]["event_type"] == "MANUAL_KILL"
    ev_id = events[0]["id"]

    # Resolve circuit event via API
    r_res = api_client.post(f"/api/automation/circuit-events/{ev_id}/resolve")
    assert r_res.status_code == 200
    assert r_res.json()["resolved_at"] is not None

    # 4. GET portfolio-state
    r_pf = api_client.get("/api/automation/portfolio-state")
    assert r_pf.status_code == 200
    assert r_pf.json()["mode"] == "PAPER"

    # 5. Record & query AI decision audit logs
    record_ai_decision_log(
        db,
        decision_type="ENTRY",
        symbol="SOL_USDT",
        ai_action="OPEN_ORDER",
        mode="PAPER",
        provider_used="openrouter",
        model_used="google/gemini-2.5-flash",
        confidence=84.5,
        position_size_multiplier=0.85,
        reasoning="Strong HTF alignment & low funding",
        key_risks_json=["BTC near resistance"],
        risk_check_passed=True,
        execution_status="EXECUTED",
    )
    r_logs = api_client.get("/api/automation/decisions?symbol=SOL_USDT&decision_type=ENTRY")
    assert r_logs.status_code == 200
    logs_data = r_logs.json()
    assert logs_data["total"] == 1
    assert logs_data["items"][0]["ai_action"] == "OPEN_ORDER"
    assert logs_data["items"][0]["risk_check_passed"] is True


def test_risk_budget_floors_and_never_breaches_max_risk(db_session):
    """Paper VPS 2026-12-14: equity 62.31, risk 3% -> round() naik ke 1.8694 dan ditolak '3.00% melebihi 3.00%'."""
    import random

    from app.automation.risk_engine import risk_budget_usdt

    db, _, _ = db_session
    now = utcnow()
    cfg = _make_active_config(db, max_risk_per_trade_pct=3.0)

    assert round(62.3125 * 0.03, 4) == 1.8694  # pembulatan lama: naik melewati batas
    assert risk_budget_usdt(62.3125, 3.0) == 1.8693
    assert risk_budget_usdt(1000.0, 1.0) == 10.0
    assert risk_budget_usdt(10.0, 100.0, 0.5) == 5.0
    assert risk_budget_usdt(0.0, 3.0) == 0.0

    rng = random.Random(7)
    for _ in range(300):
        equity = round(rng.uniform(20.0, 5000.0), 6)
        budget = risk_budget_usdt(equity, 3.0)
        assert budget <= equity * 0.03 + 1e-12
        res = HardRiskEngine.evaluate_entry(
            cfg, _make_portfolio(now, equity_usdt=equity), _make_entry_req(risk_usdt=budget, confidence=80.0), now=now
        )
        assert res.reject_code != "MAX_RISK_PER_TRADE", (equity, budget, res.reason)

    # Pelanggaran nyata tetap ditolak
    res = HardRiskEngine.evaluate_entry(
        cfg, _make_portfolio(now, equity_usdt=62.3125), _make_entry_req(risk_usdt=1.88, confidence=80.0), now=now
    )
    assert res.allowed is False and res.reject_code == "MAX_RISK_PER_TRADE"
