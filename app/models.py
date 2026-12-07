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
