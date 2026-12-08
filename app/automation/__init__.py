"""Autonomous AI trading foundation: config, portfolio state, and deterministic hard risk engine."""

from .config import (
    AUTOMATION_MODES,
    get_or_create_automation_config,
    resolve_agent_llm_config,
    set_kill_switch,
    update_automation_config,
)
from .entry_agent import (
    EntryAgentDecision,
    approve_and_route_setup,
    evaluate_entry_with_ai,
    load_entry_approval_prompt,
)
from .execution_router import ExecutionOutcome, ExecutionRouter, build_idempotency_key
from .paper_broker import PaperBroker
from .portfolio_state import (
    OpenPositionSnapshot,
    PortfolioStateSnapshot,
    build_portfolio_state,
)
from .position_manager import (
    PositionManagerDecision,
    PositionTrigger,
    compute_ai_vs_static_comparison,
    compute_counterfactual_comparison,
    compute_position_progress,
    detect_pending_order_trigger,
    detect_position_trigger,
    evaluate_position_with_ai,
    load_position_manager_prompt,
    manage_paper_position,
)
from .reconciler import ReconciliationReport, reconcile_mexc_positions
from .scheduler import (
    clear_scheduler_trigger_cache,
    position_manager_background_loop,
    run_position_manager_cycle,
)
from .setup_sync import sync_setup_from_paper_position, sync_setup_skipped_by_ai
from .risk_engine import (
    EntryRiskRequest,
    HardRiskEngine,
    PositionActionRiskRequest,
    RiskCheckResult,
    persist_circuit_event_if_needed,
    record_ai_decision_log,
)
from .telegram_bot import (
    approve_pending_decision,
    emergency_close_all_positions,
    format_status_message,
    handle_telegram_update,
    notify_pending_approval_if_enabled,
    process_telegram_polling_updates,
    reject_pending_decision,
    send_semi_auto_approval_prompt,
    telegram_bot_polling_loop,
)

__all__ = [
    "AUTOMATION_MODES",
    "EntryRiskRequest",
    "ExecutionOutcome",
    "ExecutionRouter",
    "HardRiskEngine",
    "OpenPositionSnapshot",
    "PaperBroker",
    "PortfolioStateSnapshot",
    "PositionActionRiskRequest",
    "RiskCheckResult",
    "build_idempotency_key",
    "build_portfolio_state",
    "get_or_create_automation_config",
    "persist_circuit_event_if_needed",
    "record_ai_decision_log",
    "resolve_agent_llm_config",
    "set_kill_switch",
    "update_automation_config",
]
