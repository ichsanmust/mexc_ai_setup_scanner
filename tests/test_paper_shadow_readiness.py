"""Kesiapan paper shadow (12 Des 2026): celah paper vs live no. 1-6 di HANDOVER §2.

1. Leverage paper di-clamp agar likuidasi selalu di belakang SL (seperti rencana live).
2. Mode SEMI_AUTO ikut mendapat evaluasi tick realtime PaperBroker.
3. Metrik R + Go/No-Go + periode paper (epoch) tanpa menghapus histori.
4. Approval rate SEMI_AUTO.
5. Token LLM dicatat di ai_decision_logs.
6. Panel AI vs Statis & What-If hanya menghitung posisi terisi, dalam R, TP awal dibatasi 2R.
Tidak ada panggilan jaringan MEXC/LLM sungguhan.
"""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from app.automation import PaperBroker
from app.automation.config import is_paper_shadow_tick_mode, update_automation_config
from app.automation.position_manager import (
    COUNTERFACTUAL_TP_CAP_R,
    compute_ai_vs_static_comparison,
    compute_counterfactual_comparison,
)
from app.automation.risk_engine import extract_llm_usage, record_ai_decision_log, usage_columns
from app.automation.shadow_metrics import (
    GO_MIN_CLOSED_TRADES,
    compute_shadow_readiness,
    get_paper_epoch,
    go_no_go,
    profit_factor,
    r_stats,
    semi_auto_approval_stats,
    set_paper_epoch,
)
from app.core.order_sizing import (
    clear_contract_risk_cache,
    effective_paper_leverage,
    max_safe_isolated_leverage,
    remember_contract_risk,
)
from app.models import AIDecisionLog, PaperPosition

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _clean_contract_cache():
    clear_contract_risk_cache()
    yield
    clear_contract_risk_cache()


def _cfg(db, **kw):
    base = {"enabled": True, "mode": "PAPER", "paper_initial_balance_usdt": 1000.0}
    base.update(kw)
    return update_automation_config(db, base)


# ---------------------------------------------------------------- 1. leverage clamp


def test_max_safe_isolated_leverage_keeps_liquidation_beyond_sl():
    # SL 2%, MMR 2%, cushion 0.2% -> 1 / 0.042 = 23x
    assert max_safe_isolated_leverage(100.0, 98.0, mmr=0.02) == 23
    # Contract max leverage is respected
    assert max_safe_isolated_leverage(100.0, 98.0, mmr=0.004, max_leverage=10) == 10
    # Very wide SL still returns >= 1
    assert max_safe_isolated_leverage(100.0, 10.0, mmr=0.02) == 1
    for lev_sl in ((100.0, 98.0), (100.0, 101.5), (50.0, 49.0)):
        lev = max_safe_isolated_leverage(*lev_sl, mmr=0.02)
        sl_pct = abs(lev_sl[0] - lev_sl[1]) / lev_sl[0]
        liq_dist = 1.0 / lev - 0.02
        assert liq_dist > sl_pct  # liquidation is further than SL


def test_effective_paper_leverage_uses_cached_contract_mmr_or_safe_fallback():
    # Unknown contract -> conservative fallback MMR 2%
    assert effective_paper_leverage(50, "AAA_USDT", 100.0, 98.0) == 23
    # Cached MMR 0.4% allows more, still capped by configured leverage
    remember_contract_risk([{"symbol": "AAA_USDT", "maintenanceMarginRate": 0.004, "maxLeverage": 200}])
    assert effective_paper_leverage(50, "AAA_USDT", 100.0, 98.0) == 38
    assert effective_paper_leverage(5, "AAA_USDT", 100.0, 98.0) == 5


@pytest.mark.asyncio
async def test_active_contract_fetch_remembers_contract_risk(monkeypatch):
    from app.core.order_sizing import get_contract_risk
    from app.scanner.mexc_public import MexcPublicClient

    client = MexcPublicClient()

    async def fake_get_json(path, params=None):
        return [{"symbol": "BBB_USDT", "quoteCoin": "USDT", "state": 0, "maintenanceMarginRate": 0.01, "maxLeverage": 75}]

    monkeypatch.setattr(client, "_get_json", fake_get_json)
    await client.get_active_usdt_contracts(crypto_only=False)
    assert get_contract_risk("BBB_USDT") == {"mmr": 0.01, "max_leverage": 75.0}


def test_paper_broker_clamps_50x_leverage_to_liquidation_safe(db_session):
    db, _, _ = db_session
    cfg = _cfg(db, paper_default_leverage=50)
    pos, created = PaperBroker.open_position(
        db, cfg, symbol="ARB_USDT", direction="LONG", entry_type="MARKET",
        entry_price=1.0, stop_loss=0.98, take_profit=1.04, risk_usdt=10.0, current_price=1.0,
    )
    assert created
    assert pos.leverage == 23  # not 50: at 50x liquidation (~-1.6%) would come before SL (-2%)
    # Margin follows the clamped leverage
    assert float(pos.margin_usdt) == pytest.approx(float(pos.initial_qty) * float(pos.avg_entry_price) / 23, rel=1e-3)


# ---------------------------------------------------------------- 2. realtime tick for SEMI_AUTO


def test_paper_shadow_tick_mode_covers_paper_and_semi_auto_only(db_session):
    db, _, _ = db_session
    cfg = _cfg(db, mode="PAPER")
    assert is_paper_shadow_tick_mode(cfg)
    cfg.mode = "SEMI_AUTO"
    assert is_paper_shadow_tick_mode(cfg)
    for m in ("OFF", "LIVE", "SEMI_AUTO_LIVE"):
        cfg.mode = m
        assert not is_paper_shadow_tick_mode(cfg)
    cfg.mode = "SEMI_AUTO"
    cfg.enabled = False
    assert not is_paper_shadow_tick_mode(cfg)
    assert not is_paper_shadow_tick_mode(None)


def test_dashboard_ws_tick_uses_paper_shadow_helper():
    src = (ROOT / "app/web/dashboard.py").read_text(encoding="utf-8")
    assert "if is_paper_shadow_tick_mode(p_cfg):" in src
    assert 'str(p_cfg.mode or "").upper() == "PAPER"' not in src


# ---------------------------------------------------------------- 3. R metrics, Go/No-Go, epoch


def test_r_stats_profit_factor_and_go_no_go():
    rs = [1.0, -1.0, -1.0, 2.0, -0.01]
    st = r_stats(rs)
    assert st["trades"] == 5 and st["wins"] == 2 and st["losses"] == 2 and st["breakeven"] == 1
    assert st["profit_factor_r"] == pytest.approx(3.0 / 2.01, abs=1e-3)
    assert st["max_drawdown_r"] == pytest.approx(2.0)
    assert st["max_losing_streak"] == 2
    assert profit_factor([1.0, 0.5]) is None  # no loss yet -> undefined
    assert profit_factor([]) == 0.0
    gate = go_no_go(st)
    assert gate["status"] == "NO-GO" and gate["trades_remaining"] == GO_MIN_CLOSED_TRADES - 5
    assert go_no_go(r_stats([1.3, -1.0] * 25))["go"] is True
    assert go_no_go(r_stats([1.1, -1.0] * 25))["go"] is False  # PF 1.1 <= 1.2


def _closed(db, symbol, pnl, risk, closed_at, filled=True):
    p = PaperPosition(
        symbol=symbol, direction="LONG", entry_type="LIMIT", leverage=5,
        initial_qty=Decimal("1"), remaining_qty=Decimal("0"), margin_usdt=Decimal("1"),
        risk_usdt=Decimal(str(risk)), requested_entry_price=Decimal("1"),
        avg_entry_price=Decimal("1") if filled else None, stop_loss=Decimal("0.9"),
        initial_stop_loss=Decimal("0.9"), take_profit=Decimal("1.2"),
        realized_pnl_usdt=Decimal(str(pnl)), status="CLOSED",
        close_reason="TP" if pnl > 0 else ("SL" if filled else "AI_CANCEL"),
        opened_at=closed_at - timedelta(hours=1) if filled else None, closed_at=closed_at,
        created_at=closed_at - timedelta(hours=2),
    )
    db.add(p)
    db.commit()
    return p


def test_shadow_readiness_uses_r_and_epoch_without_deleting_history(db_session):
    db, _, _ = db_session
    t0 = datetime(2026, 12, 10, 12, 0, 0)
    # Old period: big USDT win on large risk, losses on small risk -> USDT PF looks good, R PF does not
    _closed(db, "OLD1_USDT", 6.0, 3.0, t0)
    _closed(db, "OLD2_USDT", -1.0, 1.0, t0 + timedelta(hours=1))
    _closed(db, "OLD3_USDT", -1.0, 1.0, t0 + timedelta(hours=2))
    _closed(db, "OLD4_USDT", 0.0, 1.0, t0 + timedelta(hours=3), filled=False)
    # New period
    _closed(db, "NEW1_USDT", 2.0, 1.0, datetime(2026, 12, 12, 6, 0, 0))

    rd = compute_shadow_readiness(db)
    assert rd["since"] is None
    assert rd["paper"]["trades"] == 4  # cancelled-before-fill excluded
    assert rd["paper"]["cancelled_before_fill"] == 1
    assert rd["paper"]["sum_r"] == pytest.approx(2.0)

    set_paper_epoch(db, datetime(2026, 12, 12), "periode baru")
    assert get_paper_epoch(db)["note"] == "periode baru"
    rd2 = compute_shadow_readiness(db)
    assert rd2["since"].startswith("2026-12-12")
    assert rd2["paper"]["trades"] == 1 and rd2["paper"]["sum_r"] == pytest.approx(2.0)
    assert db.query(PaperPosition).count() == 5  # history kept

    set_paper_epoch(db, None)
    assert compute_shadow_readiness(db)["since"] is None


def test_readiness_and_epoch_api(api_client):
    r = api_client.post("/api/automation/paper/epoch", json={"start": "2026-12-12T00:00:00", "note": "uji"})
    assert r.status_code == 200, r.text
    assert r.json()["start"].startswith("2026-12-12")
    assert api_client.get("/api/automation/paper/epoch").json()["note"] == "uji"
    rd = api_client.get("/api/automation/paper/readiness")
    assert rd.status_code == 200, rd.text
    body = rd.json()
    assert body["go_no_go"]["status"] == "NO-GO"
    assert {"paper", "semi_auto", "llm_usage", "epoch"} <= set(body)
    r = api_client.post("/api/automation/paper/epoch", json={"use_now": True})
    assert r.json()["start"] is not None
    r = api_client.post("/api/automation/paper/epoch", json={"start": None})
    assert r.json()["start"] is None


# ---------------------------------------------------------------- 4. SEMI_AUTO approval rate


def test_semi_auto_approval_stats_counts_only_human_decisions(db_session):
    db, _, _ = db_session

    def log(dtype, action, status, passed=True, reason=None, mode="SEMI_AUTO"):
        record_ai_decision_log(
            db, decision_type=dtype, symbol="X_USDT", ai_action=action, mode=mode,
            risk_check_passed=passed, risk_reject_reason=reason, execution_status=status,
        )

    log("ENTRY", "OPEN_ORDER", "EXECUTED")
    log("ENTRY", "OPEN_ORDER", "EXECUTED")
    log("ENTRY", "OPEN_ORDER", "REJECTED", reason="Ditolak manual (telegram)")
    log("ENTRY", "OPEN_ORDER", "PENDING_APPROVAL")
    log("POSITION_MGMT", "CLOSE_NOW", "FAILED")
    log("ENTRY", "OPEN_ORDER", "REJECTED", passed=False, reason="Risk: max open")  # not a human decision
    log("ENTRY", "SKIP", "SKIPPED")
    log("POSITION_MGMT", "HOLD", "SKIPPED")
    log("ENTRY", "OPEN_ORDER", "EXECUTED", mode="PAPER")

    st = semi_auto_approval_stats(db)
    assert (st["approved"], st["rejected"], st["pending"]) == (3, 1, 1)
    assert st["approval_rate_pct"] == pytest.approx(75.0)
    assert st["by_type"]["ENTRY"] == {"approved": 2, "rejected": 1, "pending": 1}
    assert st["gate_ok"] is False


# ---------------------------------------------------------------- 5. LLM token logging


def test_extract_llm_usage_handles_openai_and_anthropic_shapes():
    assert extract_llm_usage({"usage": {"prompt_tokens": 1200, "completion_tokens": 80}}) == {
        "prompt_tokens": 1200,
        "completion_tokens": 80,
    }
    anthropic = {"usage": {"input_tokens": 100, "cache_read_input_tokens": 900, "output_tokens": 50}}
    assert extract_llm_usage(anthropic) == {"prompt_tokens": 1000, "completion_tokens": 50}
    assert extract_llm_usage({"choices": []}) == {}
    assert extract_llm_usage(None) == {}
    assert usage_columns({"prompt_tokens": "12", "completion_tokens": -3}) == {
        "prompt_tokens": 12,
        "completion_tokens": None,
    }


@pytest.mark.asyncio
async def test_position_manager_llm_tokens_are_stored_on_decision_log(db_session):
    import json as _json

    from app.automation import PositionTrigger, manage_paper_position
    from app.models import AppSetting

    db, _, _ = db_session
    for k, v in [("commandcode_api_key", "cc-key"), ("openrouter_api_key", "or-key")]:
        row = db.query(AppSetting).filter(AppSetting.key == k).first()
        if row:
            row.value = v
        else:
            db.add(AppSetting(key=k, value=v))
    db.commit()
    cfg = _cfg(db, min_hold_minutes=0, position_action_cooldown_minutes=0)
    now = datetime(2026, 12, 12, 9, 0, 0)
    pos, _ = PaperBroker.open_position(
        db, cfg, symbol="ARB_USDT", direction="LONG", entry_type="MARKET",
        entry_price=1.0, stop_loss=0.95, take_profit=1.10, risk_usdt=10.0,
        current_price=1.0, now=now - timedelta(minutes=60),
    )

    class _Resp:
        status_code = 200
        is_error = False
        text = ""

        def json(self):
            content = _json.dumps({"action": "HOLD", "confidence": 70, "reasoning": "uji", "key_risks": []})
            return {
                "choices": [{"message": {"content": content}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 2345, "completion_tokens": 67},
            }

    class _Client:
        async def post(self, url, headers=None, json=None):
            return _Resp()

    await manage_paper_position(
        db, pos.id, mark_price=1.06,
        trigger=PositionTrigger("MANUAL_TRIGGER", "uji token", is_critical=True), client=_Client(), now=now,
    )
    row = db.query(AIDecisionLog).filter(AIDecisionLog.decision_type == "POSITION_MGMT").order_by(AIDecisionLog.id.desc()).first()
    assert row is not None
    assert (row.prompt_tokens, row.completion_tokens) == (2345, 67)


# ---------------------------------------------------------------- 6. AI vs static & what-if


def test_ai_vs_static_comparison_excludes_unfilled_and_reports_r(db_session):
    db, _, _ = db_session
    t0 = datetime(2026, 12, 12, 1, 0, 0)
    _closed(db, "A_USDT", 3.0, 3.0, t0)
    _closed(db, "B_USDT", -1.0, 1.0, t0 + timedelta(hours=1))
    _closed(db, "C_USDT", 0.0, 1.0, t0 + timedelta(hours=2), filled=False)
    comp = compute_ai_vs_static_comparison(db)
    st = comp["static_rules"]
    assert comp["cancelled_before_fill"] == 1
    assert st["trades"] == 2
    assert st["sum_r"] == pytest.approx(0.0)
    assert st["profit_factor_r"] == pytest.approx(1.0)
    assert compute_ai_vs_static_comparison(db, since=t0 + timedelta(minutes=30))["static_rules"]["trades"] == 1


@pytest.mark.asyncio
async def test_counterfactual_caps_original_tp_at_2r_and_skips_unfilled(db_session):
    db, _, _ = db_session
    opened = datetime(2026, 12, 12, 1, 0, 0)
    p = PaperPosition(
        symbol="D_USDT", direction="LONG", entry_type="LIMIT", leverage=5,
        initial_qty=Decimal("10"), remaining_qty=Decimal("0"), margin_usdt=Decimal("20"),
        risk_usdt=Decimal("10"), requested_entry_price=Decimal("10"), avg_entry_price=Decimal("10"),
        stop_loss=Decimal("9"), initial_stop_loss=Decimal("9"), take_profit=Decimal("15"),  # 5R original TP
        realized_pnl_usdt=Decimal("5"), status="CLOSED", close_reason="AI_CLOSE",
        opened_at=opened, closed_at=opened + timedelta(hours=3), created_at=opened,
    )
    db.add(p)
    db.commit()
    _closed(db, "E_USDT", 0.0, 1.0, opened + timedelta(hours=4), filled=False)

    class _Client:
        async def get_kline(self, sym, interval, limit, start_ts, end_ts):
            base = int(opened.replace(tzinfo=timezone.utc).timestamp())
            return [
                {"time": base + 300, "open": 10, "high": 12.2, "low": 9.8, "close": 12.0},  # reaches 2R (12)
                {"time": base + 600, "open": 12, "high": 15.5, "low": 11.9, "close": 15.2},
            ]

        async def close(self):
            pass

    cf = await compute_counterfactual_comparison(db, mexc_client=_Client(), now=opened + timedelta(hours=6))
    assert cf["evaluated_trades"] == 1  # unfilled order skipped
    item = cf["items"][0]
    assert item["what_if_outcome"] == "HIT_TP"
    assert item["what_if_exit_price"] == pytest.approx(10 + 1 * COUNTERFACTUAL_TP_CAP_R)
    assert item["actual_r"] == pytest.approx(0.5)
    assert item["what_if_r"] == pytest.approx(2.0, abs=0.02)  # 2R minus fees
    assert cf["alpha_r"] == pytest.approx(item["alpha_r"], abs=1e-3)


# ---------------------------------------------------------------- migration


def test_paper_shadow_metrics_migration_scope():
    sql = (ROOT / "update_database/20261212_paper_shadow_metrics.sql").read_text(encoding="utf-8")
    assert "ADD COLUMN `prompt_tokens` INT NULL" in sql
    assert "ADD COLUMN `completion_tokens` INT NULL" in sql
    assert "automation_paper_epoch" in sql and "WHERE NOT EXISTS" in sql
    lowered = sql.lower()
    for forbidden in ("mexc_trading_enabled", "set mode", "`mode` =", "kill_switch", "drop "):
        assert forbidden not in lowered
    init_sql = (ROOT / "init_database.sql").read_text(encoding="utf-8")
    assert "`prompt_tokens` INT NULL" in init_sql and "`completion_tokens` INT NULL" in init_sql


def test_readiness_panel_frontend_functions_and_elements_exist():
    """Guard: removing other /automation sections must not drop the 🚦 panel helpers (regression 8b151d3)."""
    js = (ROOT / "frontend/automation.js").read_text(encoding="utf-8")
    html = (ROOT / "frontend/automation.html").read_text(encoding="utf-8")
    for fn in ("function fmtR(", "function fmtPfR(", "function fmtTokens(", "async function loadReadiness(", "function renderReadiness("):
        assert fn in js, fn
    assert "loadReadiness().catch" in js  # refreshed with live data
    for el in ("readinessPeriod", "readinessGoBadge", "readinessPaperBox", "readinessApprovalBadge", "readinessSemiBox", "btnEpochNew", "btnEpochClear"):
        assert f'id="{el}"' in html, el


def test_render_portfolio_summary_has_no_leftover_readiness_code():
    """Regression 8b151d3: a leftover tail of renderReadiness inside renderPortfolioAndSummary threw
    ReferenceError on every page load, so KPI/positions/decisions/🚦 never finished loading."""
    js = (ROOT / "frontend/automation.js").read_text(encoding="utf-8")
    start = js.index("function renderPortfolioAndSummary(")
    end = js.index("\nfunction ", start + 10)
    body = js[start:end]
    for leftover in ("readinessSemiBox", "byT", "fmtT", "sa.", "u.llm_calls"):
        assert leftover not in body, leftover
