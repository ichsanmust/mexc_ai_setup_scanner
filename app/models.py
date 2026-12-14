"""SQLAlchemy ORM models for setups, scan runs, AI models, and provider settings."""

from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .database import Base


def utcnow() -> datetime:
    """Return naive UTC datetime compatible with both MySQL DATETIME and SQLite."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class AIModel(Base):
    """Selectable AI model registry stored in MySQL."""

    __tablename__ = "ai_models"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    model_id: Mapped[str] = mapped_column(String(150), nullable=False, index=True)
    provider: Mapped[str] = mapped_column(String(32), default="commandcode", nullable=False, index=True)
    description: Mapped[str | None] = mapped_column(String(255), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_custom: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=utcnow, onupdate=utcnow, server_default=func.now(), nullable=False
    )

    __table_args__ = (
        UniqueConstraint("provider", "model_id", name="uq_ai_models_provider_model_id"),
    )


class AppSetting(Base):
    """Persistent key-value settings (active LLM provider, URLs, API keys)."""

    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[str | None] = mapped_column(Text, nullable=True)
    description: Mapped[str | None] = mapped_column(String(255), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=utcnow, onupdate=utcnow, server_default=func.now(), nullable=False
    )


class User(Base):
    """Database-backed application user account for Bearer token authentication."""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=utcnow, onupdate=utcnow, server_default=func.now(), nullable=False
    )


class Strategy(Base):
    """AI trading strategy definition, prompt rules, min R:R, and active toggle stored in MySQL."""

    __tablename__ = "strategies"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    display_name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str | None] = mapped_column(String(255), nullable=True)
    trade_style: Mapped[str | None] = mapped_column(String(40), nullable=True)
    holding_period: Mapped[str | None] = mapped_column(String(80), nullable=True)
    suggested_htf: Mapped[str | None] = mapped_column(String(20), nullable=True)
    suggested_ltf: Mapped[str | None] = mapped_column(String(20), nullable=True)
    suggested_kline_limit: Mapped[int | None] = mapped_column(Integer, nullable=True)
    suggested_expiry_hours: Mapped[int | None] = mapped_column(Integer, nullable=True)
    prompt_text: Mapped[str] = mapped_column(Text, nullable=False)
    min_rr: Mapped[Decimal] = mapped_column(Numeric(6, 2), default=Decimal("1.50"), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    # Boleh dipilih Router AI (AI Hunter + Autopilot, Hybrid Event Radar, Pair Manual + Routing AI).
    # False = strategi hanya dipakai saat Pair Manual tanpa routing (semua strategi aktif).
    router_enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1", nullable=False)
    is_builtin: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=utcnow, onupdate=utcnow, server_default=func.now(), nullable=False
    )


class ScanRun(Base):
    """Execution log for each scanner cycle."""

    __tablename__ = "scan_runs"

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True)
    strategy: Mapped[str] = mapped_column(String(80), default="ALL", nullable=False)
    llm_provider: Mapped[str | None] = mapped_column(String(32), nullable=True)
    llm_model: Mapped[str | None] = mapped_column(String(150), nullable=True)
    total_contracts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    top_pairs_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    prefiltered_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    ai_analyzed_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    setups_created_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="RUNNING", nullable=False, index=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    settings_snapshot: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False, index=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    setups: Mapped[list["TradeSetup"]] = relationship("TradeSetup", back_populates="scan_run")
    evaluations: Mapped[list["ScanEvaluation"]] = relationship("ScanEvaluation", back_populates="scan_run")


class TradeSetup(Base):
    """Validated actionable trading setup persisted for manual execution and tracking."""

    __tablename__ = "trade_setups"

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True)
    scan_run_id: Mapped[int | None] = mapped_column(
        BigInteger().with_variant(Integer, "sqlite"),
        ForeignKey("scan_runs.id", ondelete="SET NULL"),
        nullable=True,
    )
    symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    strategy_used: Mapped[str] = mapped_column(String(64), nullable=False)
    decision: Mapped[str] = mapped_column(String(16), nullable=False)
    market_regime: Mapped[str] = mapped_column(String(32), nullable=False)
    entry_type: Mapped[str] = mapped_column(String(16), nullable=False)

    entry_price: Mapped[Decimal] = mapped_column(Numeric(20, 8), nullable=False)
    stop_loss: Mapped[Decimal] = mapped_column(Numeric(20, 8), nullable=False)
    take_profit: Mapped[Decimal] = mapped_column(Numeric(20, 8), nullable=False)
    risk_reward_ratio: Mapped[Decimal] = mapped_column(Numeric(10, 4), nullable=False)
    confidence: Mapped[int] = mapped_column(Integer, nullable=False)

    llm_provider: Mapped[str | None] = mapped_column(String(32), nullable=True)
    llm_model: Mapped[str | None] = mapped_column(String(150), nullable=True)
    invalidation_reason: Mapped[str] = mapped_column(Text, nullable=False)
    invalidation_price: Mapped[Decimal | None] = mapped_column(Numeric(20, 8), nullable=True)
    invalidation_status: Mapped[str | None] = mapped_column(String(24), nullable=True)
    invalidation_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    invalidation_source: Mapped[str | None] = mapped_column(String(16), nullable=True)
    invalidation_checked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    rationale: Mapped[str] = mapped_column(Text, nullable=False)

    status: Mapped[str] = mapped_column(String(24), default="OPEN", nullable=False)
    entry_hit_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    missed_tp_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    missed_tp_price: Mapped[Decimal | None] = mapped_column(Numeric(20, 8), nullable=True)
    manual_action_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    manual_entry_price: Mapped[Decimal | None] = mapped_column(Numeric(20, 8), nullable=True)
    sl_bep_price: Mapped[Decimal | None] = mapped_column(Numeric(20, 8), nullable=True)
    sl_bep_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    tp50_hit_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    tp50_hit_price: Mapped[Decimal | None] = mapped_column(Numeric(20, 8), nullable=True)
    tp50_hit_pct: Mapped[int | None] = mapped_column(Integer, nullable=True)
    manual_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    resolved_price: Mapped[Decimal | None] = mapped_column(Numeric(20, 8), nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    status_history: Mapped[list | None] = mapped_column(JSON, nullable=True)
    unrealized_pnl_pct: Mapped[float | None] = mapped_column(Numeric(10, 4), nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)

    features_snapshot: Mapped[dict] = mapped_column(JSON, nullable=False)
    ai_payload: Mapped[dict] = mapped_column(JSON, nullable=False)

    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    scan_run: Mapped[ScanRun | None] = relationship("ScanRun", back_populates="setups")
    order_executions: Mapped[list["OrderExecution"]] = relationship(
        "OrderExecution",
        back_populates="setup",
        order_by="desc(OrderExecution.created_at)",
    )

    __table_args__ = (
        Index("idx_trade_setups_symbol_status", "symbol", "status"),
        Index("idx_trade_setups_created_at", "created_at"),
        Index("idx_trade_setups_updated_at", "updated_at"),
        Index("idx_trade_setups_strategy_status", "strategy_used", "status"),
        Index("idx_trade_setups_dup_lookup", "symbol", "decision", "strategy_used", "status"),
    )


class ScanEvaluation(Base):
    """Audit log of pairs evaluated as NO_TRADE or rejected by the Risk & Math Guard."""

    __tablename__ = "scan_evaluations"

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True)
    scan_run_id: Mapped[int] = mapped_column(
        BigInteger().with_variant(Integer, "sqlite"),
        ForeignKey("scan_runs.id", ondelete="CASCADE"),
        nullable=False,
    )
    symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    strategy_used: Mapped[str] = mapped_column(String(64), nullable=False)
    raw_decision: Mapped[str] = mapped_column(String(16), nullable=False)
    rejection_reason: Mapped[str] = mapped_column(String(255), nullable=False)
    confidence: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False, index=True)

    scan_run: Mapped[ScanRun] = relationship("ScanRun", back_populates="evaluations")


class OrderExecution(Base):
    """Audit and lifecycle record for live MEXC Futures orders linked to a TradeSetup."""

    __tablename__ = "order_executions"

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True)
    setup_id: Mapped[int] = mapped_column(
        BigInteger().with_variant(Integer, "sqlite"),
        ForeignKey("trade_setups.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    external_oid: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    side: Mapped[str] = mapped_column(String(16), nullable=False)  # OPEN_LONG | OPEN_SHORT
    order_type: Mapped[str] = mapped_column(String(16), nullable=False)  # LIMIT | MARKET
    open_type: Mapped[str] = mapped_column(String(16), nullable=False)  # ISOLATED | CROSS
    leverage: Mapped[int] = mapped_column(Integer, nullable=False)
    vol: Mapped[Decimal] = mapped_column(Numeric(20, 8), nullable=False)
    margin_usdt: Mapped[Decimal] = mapped_column(Numeric(20, 8), nullable=False)
    risk_usdt: Mapped[Decimal] = mapped_column(Numeric(20, 8), nullable=False)

    entry_price: Mapped[Decimal] = mapped_column(Numeric(20, 8), nullable=False)
    avg_fill_price: Mapped[Decimal | None] = mapped_column(Numeric(20, 8), nullable=True)
    stop_loss: Mapped[Decimal] = mapped_column(Numeric(20, 8), nullable=False)
    take_profit: Mapped[Decimal] = mapped_column(Numeric(20, 8), nullable=False)

    avg_close_price: Mapped[Decimal | None] = mapped_column(Numeric(20, 8), nullable=True)
    realized_pnl_usdt: Mapped[Decimal | None] = mapped_column(Numeric(20, 8), nullable=True)
    fee_usdt: Mapped[Decimal | None] = mapped_column(Numeric(20, 8), nullable=True)
    close_reason: Mapped[str | None] = mapped_column(String(24), nullable=True)

    mexc_order_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    mexc_stop_order_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    auto_tp50_bep: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    auto_tp50_mode: Mapped[str] = mapped_column(String(24), default="NONE", nullable=False)
    tp50_order_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    tp50_target_price: Mapped[Decimal | None] = mapped_column(Numeric(20, 8), nullable=True)
    auto_tp50_executed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    status: Mapped[str] = mapped_column(String(24), default="LIMIT_PENDING", nullable=False, index=True)
    filled_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    raw_response: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    setup: Mapped[TradeSetup] = relationship("TradeSetup", back_populates="order_executions")

    __table_args__ = (
        Index("idx_order_executions_setup_status", "setup_id", "status"),
    )

    @property
    def remaining_vol(self) -> float | None:
        """Live remaining contract volume on MEXC (synced by tracker in raw_response)."""
        st = str(self.status or "").upper()
        if st in ("CLOSED", "CANCELED", "FAILED"):
            return 0.0
        if st not in ("FILLED", "PARTIAL"):
            return None
        raw = self.raw_response if isinstance(self.raw_response, dict) else {}
        synced = raw.get("synced_hold_vol")
        if synced is not None:
            try:
                return max(0.0, float(synced))
            except (TypeError, ValueError):
                pass
        return float(self.vol or 0.0)

    @property
    def remaining_pct(self) -> float | None:
        """Percentage of initial order contracts still open on MEXC (0..100)."""
        rem = self.remaining_vol
        if rem is None:
            return None
        orig = float(self.vol or 0.0)
        if orig <= 0:
            return None
        return round(min(100.0, max(0.0, (rem / orig) * 100.0)), 1)

    @property
    def contract_size(self) -> float | None:
        """Contract size (base coin per 1 contract) cached in raw_response."""
        raw = self.raw_response if isinstance(self.raw_response, dict) else {}
        val = raw.get("contract_size")
        if val is not None:
            try:
                f = float(val)
                return f if f > 0 else None
            except (TypeError, ValueError):
                pass
        return None

    @property
    def live_margin_usdt(self) -> float | None:
        """Live position margin in USDT synced from MEXC `im` (fallback to initial margin_usdt)."""
        st = str(self.status or "").upper()
        if st in ("CANCELED", "FAILED"):
            return None
        raw = self.raw_response if isinstance(self.raw_response, dict) else {}
        if st in ("FILLED", "PARTIAL"):
            synced = raw.get("synced_margin_usdt")
            if synced is not None:
                try:
                    f = float(synced)
                    if f > 0:
                        return f
                except (TypeError, ValueError):
                    pass
        try:
            m = float(self.margin_usdt)
            return m if m > 0 else None
        except (TypeError, ValueError):
            return None

    @property
    def live_unrealized_pnl_usdt(self) -> float | None:
        """Live unrealized PNL in USDT (Fair Price F) synced by tracker for open MEXC positions."""
        st = str(self.status or "").upper()
        if st not in ("FILLED", "PARTIAL"):
            return None
        raw = self.raw_response if isinstance(self.raw_response, dict) else {}
        val = raw.get("synced_unrealized_pnl_usdt")
        if val is not None:
            try:
                return float(val)
            except (TypeError, ValueError):
                pass
        return None

    @property
    def live_unrealized_roe_pct(self) -> float | None:
        """Live unrealized ROE % = (unrealized_pnl_usdt / live_margin_usdt) * 100."""
        st = str(self.status or "").upper()
        if st not in ("FILLED", "PARTIAL"):
            return None
        raw = self.raw_response if isinstance(self.raw_response, dict) else {}
        val = raw.get("synced_unrealized_roe_pct")
        if val is not None:
            try:
                return float(val)
            except (TypeError, ValueError):
                pass
        upnl = self.live_unrealized_pnl_usdt
        margin = self.live_margin_usdt
        if upnl is not None and margin is not None and margin > 0:
            return round((upnl / margin) * 100.0, 2)
        return None

    @property
    def live_realized_pnl_usdt(self) -> float | None:
        """Realized PNL in USDT: from MEXC open_positions.realised while open, or realized_pnl_usdt when closed."""
        st = str(self.status or "").upper()
        if st == "CLOSED":
            return float(self.realized_pnl_usdt) if self.realized_pnl_usdt is not None else None
        if st in ("FILLED", "PARTIAL"):
            raw = self.raw_response if isinstance(self.raw_response, dict) else {}
            val = raw.get("synced_realized_pnl_usdt")
            if val is not None:
                try:
                    return float(val)
                except (TypeError, ValueError):
                    pass
        return None

    @property
    def live_fair_price(self) -> float | None:
        """Latest MEXC fairPrice used for Unrealized PNL [F] calculation."""
        st = str(self.status or "").upper()
        if st not in ("FILLED", "PARTIAL"):
            return None
        raw = self.raw_response if isinstance(self.raw_response, dict) else {}
        val = raw.get("synced_fair_price")
        if val is not None:
            try:
                f = float(val)
                return f if f > 0 else None
            except (TypeError, ValueError):
                pass
        return None


class SpotTransaction(Base):
    """Manual Spot crypto buy/sell transaction ledger (multi-asset, IDR-denominated for Indodax DCA tracking)."""

    __tablename__ = "spot_transactions"

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True)
    user_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    symbol: Mapped[str] = mapped_column(String(24), nullable=False, index=True)  # e.g. BTCIDR, ETHIDR
    base_asset: Mapped[str] = mapped_column(String(16), nullable=False, index=True)  # e.g. BTC, ETH
    quote_asset: Mapped[str] = mapped_column(String(16), default="IDR", nullable=False)
    side: Mapped[str] = mapped_column(String(8), nullable=False)  # BUY | SELL
    executed_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, index=True)

    price_idr: Mapped[Decimal] = mapped_column(Numeric(24, 4), nullable=False)
    quantity: Mapped[Decimal] = mapped_column(Numeric(24, 10), nullable=False)
    total_idr: Mapped[Decimal] = mapped_column(Numeric(24, 2), nullable=False)
    fee_idr: Mapped[Decimal] = mapped_column(Numeric(20, 2), default=Decimal("0"), nullable=False)

    exchange: Mapped[str] = mapped_column(String(32), default="INDODAX", nullable=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    __table_args__ = (
        Index("idx_spot_tx_symbol_executed", "symbol", "executed_at"),
    )


class AutomationConfig(Base):
    """Persistent configuration and global guardrails for autonomous AI trading."""

    __tablename__ = "automation_config"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    mode: Mapped[str] = mapped_column(String(16), default="OFF", nullable=False)  # OFF | PAPER | SEMI_AUTO | LIVE
    kill_switch_active: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    kill_switch_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    kill_switch_triggered_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    max_open_positions: Mapped[int] = mapped_column(Integer, default=3, nullable=False)
    max_same_direction: Mapped[int] = mapped_column(Integer, default=2, nullable=False)
    max_daily_loss_pct: Mapped[Decimal] = mapped_column(Numeric(6, 2), default=Decimal("3.00"), nullable=False)
    max_risk_per_trade_pct: Mapped[Decimal] = mapped_column(Numeric(6, 2), default=Decimal("1.00"), nullable=False)
    max_spread_pct: Mapped[Decimal] = mapped_column(Numeric(6, 4), default=Decimal("0.1500"), nullable=False)
    losing_streak_limit: Mapped[int] = mapped_column(Integer, default=3, nullable=False)
    cooldown_minutes: Mapped[int] = mapped_column(Integer, default=240, nullable=False)
    symbol_sl_cooldown_minutes: Mapped[int] = mapped_column(Integer, default=90, nullable=False)
    min_entry_confidence: Mapped[int] = mapped_column(Integer, default=75, nullable=False)
    min_hold_minutes: Mapped[int] = mapped_column(Integer, default=15, nullable=False)
    position_action_cooldown_minutes: Mapped[int] = mapped_column(Integer, default=10, nullable=False)
    position_manager_poll_seconds: Mapped[int] = mapped_column(Integer, default=60, nullable=False)

    # Optional per-agent model overrides (blank/null = use Active Model; supports cross-provider via ai_models)
    entry_agent_model_id: Mapped[str | None] = mapped_column(String(150), nullable=True)
    position_manager_model_id: Mapped[str | None] = mapped_column(String(150), nullable=True)
    position_manager_routine_model_id: Mapped[str | None] = mapped_column(String(150), nullable=True)

    # Paper / Shadow Trading virtual account parameters
    paper_initial_balance_usdt: Mapped[Decimal] = mapped_column(Numeric(20, 2), default=Decimal("1000.00"), nullable=False)
    paper_maker_fee_pct: Mapped[Decimal] = mapped_column(Numeric(6, 4), default=Decimal("0.0000"), nullable=False)
    paper_taker_fee_pct: Mapped[Decimal] = mapped_column(Numeric(6, 4), default=Decimal("0.0200"), nullable=False)
    paper_slippage_pct: Mapped[Decimal] = mapped_column(Numeric(6, 4), default=Decimal("0.0300"), nullable=False)
    paper_default_leverage: Mapped[int] = mapped_column(Integer, default=5, nullable=False)

    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=utcnow, onupdate=utcnow, server_default=func.now(), nullable=False
    )


class AIDecisionLog(Base):
    """Immutable audit trail for every AI entry/position management decision and risk check outcome."""

    __tablename__ = "ai_decision_logs"

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True)
    decision_type: Mapped[str] = mapped_column(String(24), nullable=False, index=True)  # ENTRY | POSITION_MGMT
    symbol: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    setup_id: Mapped[int | None] = mapped_column(
        BigInteger().with_variant(Integer, "sqlite"),
        ForeignKey("trade_setups.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    position_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    mode: Mapped[str] = mapped_column(String(16), default="OFF", nullable=False)

    provider_used: Mapped[str | None] = mapped_column(String(32), nullable=True)
    model_used: Mapped[str | None] = mapped_column(String(150), nullable=True)
    input_snapshot_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    ai_action: Mapped[str] = mapped_column(String(24), nullable=False)
    confidence: Mapped[Decimal | None] = mapped_column(Numeric(5, 2), nullable=True)
    position_size_multiplier: Mapped[Decimal | None] = mapped_column(Numeric(5, 3), nullable=True)
    reasoning: Mapped[str | None] = mapped_column(Text, nullable=True)
    key_risks_json: Mapped[list | None] = mapped_column(JSON, nullable=True)

    risk_check_passed: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    risk_reject_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    execution_status: Mapped[str] = mapped_column(String(24), default="SKIPPED", nullable=False, index=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    # LLM token usage of the call behind this decision (NULL for deterministic / pre-LLM decisions)
    prompt_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    completion_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False, index=True)

    __table_args__ = (
        Index("idx_ai_decision_logs_type_created", "decision_type", "created_at"),
        Index("idx_ai_decision_logs_symbol_created", "symbol", "created_at"),
    )


class RiskCircuitEvent(Base):
    """Audit and active pause state for deterministic circuit breakers & emergency kill switches."""

    __tablename__ = "risk_circuit_events"

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True)
    event_type: Mapped[str] = mapped_column(
        String(32), nullable=False, index=True
    )  # DAILY_LOSS_HIT | LOSING_STREAK | MANUAL_KILL | API_ERROR_SPIKE
    trigger_value: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)
    threshold_value: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)
    paused_until: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False, index=True)

    __table_args__ = (
        Index("idx_risk_circuit_active", "event_type", "resolved_at", "paused_until"),
    )


class PaperPosition(Base):
    """Virtual position ledger for Paper / Shadow Trading mode (mirrors real MEXC lifecycle)."""

    __tablename__ = "paper_positions"

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True)
    setup_id: Mapped[int | None] = mapped_column(
        BigInteger().with_variant(Integer, "sqlite"),
        ForeignKey("trade_setups.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    idempotency_key: Mapped[str | None] = mapped_column(String(64), unique=True, nullable=True, index=True)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    direction: Mapped[str] = mapped_column(String(8), nullable=False)  # LONG | SHORT
    entry_type: Mapped[str] = mapped_column(String(16), default="LIMIT", nullable=False)  # LIMIT | MARKET
    leverage: Mapped[int] = mapped_column(Integer, default=5, nullable=False)

    initial_qty: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False)
    remaining_qty: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False)
    margin_usdt: Mapped[Decimal] = mapped_column(Numeric(20, 8), nullable=False)
    risk_usdt: Mapped[Decimal] = mapped_column(Numeric(20, 8), nullable=False)

    requested_entry_price: Mapped[Decimal] = mapped_column(Numeric(20, 8), nullable=False)
    avg_entry_price: Mapped[Decimal | None] = mapped_column(Numeric(20, 8), nullable=True)
    stop_loss: Mapped[Decimal] = mapped_column(Numeric(20, 8), nullable=False)
    initial_stop_loss: Mapped[Decimal] = mapped_column(Numeric(20, 8), nullable=False)
    take_profit: Mapped[Decimal] = mapped_column(Numeric(20, 8), nullable=False)

    last_mark_price: Mapped[Decimal | None] = mapped_column(Numeric(20, 8), nullable=True)
    unrealized_pnl_usdt: Mapped[Decimal] = mapped_column(Numeric(20, 8), default=Decimal("0"), nullable=False)
    realized_pnl_usdt: Mapped[Decimal] = mapped_column(Numeric(20, 8), default=Decimal("0"), nullable=False)
    total_fee_usdt: Mapped[Decimal] = mapped_column(Numeric(20, 8), default=Decimal("0"), nullable=False)

    status: Mapped[str] = mapped_column(
        String(24), default="PENDING", nullable=False, index=True
    )  # PENDING | OPEN | PARTIAL | CLOSED | CANCELED
    close_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    avg_close_price: Mapped[Decimal | None] = mapped_column(Numeric(20, 8), nullable=True)

    opened_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_action_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    orders: Mapped[list["PaperOrder"]] = relationship(
        "PaperOrder",
        back_populates="position",
        cascade="all, delete-orphan",
        order_by="asc(PaperOrder.created_at)",
    )

    __table_args__ = (
        Index("idx_paper_positions_symbol_status", "symbol", "status"),
    )


class PaperOrder(Base):
    """Virtual order fill & lifecycle audit trail for Paper / Shadow Trading mode."""

    __tablename__ = "paper_orders"

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True)
    position_id: Mapped[int] = mapped_column(
        BigInteger().with_variant(Integer, "sqlite"),
        ForeignKey("paper_positions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    setup_id: Mapped[int | None] = mapped_column(
        BigInteger().with_variant(Integer, "sqlite"),
        ForeignKey("trade_setups.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    idempotency_key: Mapped[str | None] = mapped_column(String(64), unique=True, nullable=True, index=True)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    action: Mapped[str] = mapped_column(String(24), nullable=False)
    order_type: Mapped[str] = mapped_column(String(16), default="MARKET", nullable=False)
    side: Mapped[str] = mapped_column(String(16), nullable=False)

    qty: Mapped[Decimal] = mapped_column(Numeric(24, 8), default=Decimal("0"), nullable=False)
    requested_price: Mapped[Decimal | None] = mapped_column(Numeric(20, 8), nullable=True)
    fill_price: Mapped[Decimal | None] = mapped_column(Numeric(20, 8), nullable=True)
    slippage_pct: Mapped[Decimal] = mapped_column(Numeric(8, 5), default=Decimal("0"), nullable=False)
    fee_usdt: Mapped[Decimal] = mapped_column(Numeric(20, 8), default=Decimal("0"), nullable=False)
    realized_pnl_usdt: Mapped[Decimal] = mapped_column(Numeric(20, 8), default=Decimal("0"), nullable=False)

    status: Mapped[str] = mapped_column(String(24), default="FILLED", nullable=False, index=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False, index=True)

    position: Mapped[PaperPosition] = relationship("PaperPosition", back_populates="orders")


class BtcRegimeSnapshot(Base):
    """BTC Desk Regime Engine: snapshot kondisi BTC_USDT per candle 15m ditutup (docs/btc_desk_plan.md, tahap B1)."""

    __tablename__ = "btc_regime_snapshots"

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True)
    computed_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, index=True)
    price: Mapped[Decimal | None] = mapped_column(Numeric(20, 2), nullable=True)
    regime: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    bias: Mapped[str | None] = mapped_column(String(16), nullable=True)
    volatility_state: Mapped[str | None] = mapped_column(String(16), nullable=True)
    vol_percentile: Mapped[Decimal | None] = mapped_column(Numeric(5, 1), nullable=True)
    session_key: Mapped[str | None] = mapped_column(String(16), nullable=True)
    funding_rate_pct: Mapped[Decimal | None] = mapped_column(Numeric(10, 5), nullable=True)
    open_interest: Mapped[Decimal | None] = mapped_column(Numeric(24, 4), nullable=True)
    payload: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)


class BtcReplayRun(Base):
    """BTC Desk B2: satu run replay historis Detektor Playbook (in-sample atau out-of-sample)."""

    __tablename__ = "btc_replay_runs"

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True)
    sample: Mapped[str] = mapped_column(String(8), nullable=False, index=True)  # IN | OUT
    period_start: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    period_end: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    param_version: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    params: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    summary: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    candidate_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    notes: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)


class BtcPlaybookCandidate(Base):
    """BTC Desk B2: kandidat Detektor Playbook (P1–P3) dan hasilnya di atas kertas. Tanpa order, tanpa AI."""

    __tablename__ = "btc_playbook_candidates"
    __table_args__ = (
        UniqueConstraint("source", "replay_run_id", "dedupe_key", name="uq_btc_playbook_candidates_dedupe"),
    )

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True)
    source: Mapped[str] = mapped_column(String(8), nullable=False, index=True)  # LIVE | REPLAY
    replay_run_id: Mapped[int | None] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), nullable=True, index=True)
    sample: Mapped[str] = mapped_column(String(8), nullable=False)  # LIVE | IN | OUT
    param_version: Mapped[str] = mapped_column(String(16), nullable=False)
    playbook: Mapped[str] = mapped_column(String(4), nullable=False, index=True)  # P1 | P2 | P3
    side: Mapped[str] = mapped_column(String(8), nullable=False)
    detected_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, index=True)
    regime: Mapped[str | None] = mapped_column(String(16), nullable=True)
    session_key: Mapped[str | None] = mapped_column(String(16), nullable=True)
    level_key: Mapped[str | None] = mapped_column(String(24), nullable=True)
    dedupe_key: Mapped[str] = mapped_column(String(64), nullable=False)
    entry: Mapped[Decimal] = mapped_column(Numeric(20, 2), nullable=False)
    sl: Mapped[Decimal] = mapped_column(Numeric(20, 2), nullable=False)
    tp1: Mapped[Decimal | None] = mapped_column(Numeric(20, 2), nullable=True)
    tp2: Mapped[Decimal | None] = mapped_column(Numeric(20, 2), nullable=True)
    sl_pct: Mapped[Decimal | None] = mapped_column(Numeric(8, 3), nullable=True)
    rr_planned: Mapped[Decimal | None] = mapped_column(Numeric(8, 2), nullable=True)
    status: Mapped[str] = mapped_column(String(8), default="PENDING", nullable=False, index=True)  # PENDING | OPEN | CLOSED | NO_FILL
    outcome: Mapped[str | None] = mapped_column(String(12), nullable=True)
    exit_price: Mapped[Decimal | None] = mapped_column(Numeric(20, 2), nullable=True)
    exit_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    r_net: Mapped[Decimal | None] = mapped_column(Numeric(8, 3), nullable=True)
    mfe_r: Mapped[Decimal | None] = mapped_column(Numeric(8, 3), nullable=True)
    mae_r: Mapped[Decimal | None] = mapped_column(Numeric(8, 3), nullable=True)
    bars_held: Mapped[int | None] = mapped_column(Integer, nullable=True)
    reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    payload: Mapped[dict | None] = mapped_column(JSON, nullable=True)  # kandidat lengkap + state pelacak (LIVE)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)


class BtcGateShadowLog(Base):
    """Perbandingan filter BTC lama (F4/F6) vs Gerbang Regime BTC per setup alt LONG/SHORT (mode bayangan)."""

    __tablename__ = "btc_gate_shadow_logs"

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True)
    scan_run_id: Mapped[int | None] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), nullable=True, index=True)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    strategy_used: Mapped[str] = mapped_column(String(64), nullable=False)
    decision: Mapped[str] = mapped_column(String(8), nullable=False)
    confidence: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    legacy_verdict: Mapped[str] = mapped_column(String(8), nullable=False)  # PASS | REJECT
    legacy_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    regime_verdict: Mapped[str] = mapped_column(String(8), nullable=False)  # PASS | REJECT | NO_DATA
    regime_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    regime: Mapped[str | None] = mapped_column(String(16), nullable=True)
    source_used: Mapped[str] = mapped_column(String(8), default="LEGACY", nullable=False)  # LEGACY | REGIME
    final_valid: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    final_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False, index=True)
