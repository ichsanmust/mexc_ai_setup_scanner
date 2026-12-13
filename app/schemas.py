"""Pydantic schemas for AI decisions, API responses, and settings management."""

from datetime import datetime
import re
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

StrategyType = str
DecisionType = Literal["LONG", "SHORT", "NO_TRADE"]
RegimeType = Literal["TRENDING_UP", "TRENDING_DOWN", "RANGING", "HIGH_VOLATILITY_CHOP"]
EntryType = Literal["MARKET", "LIMIT", "NONE"]
SetupStatusType = Literal[
    "OPEN",
    "ENTRY_HIT",
    "EXTENDED",
    "HIT_TP",
    "HIT_SL",
    "BEP",
    "EXPIRED",
    "MANUAL_TAKEN",
    "MANUAL_SKIPPED",
    "CLOSED_MANUAL_TP",
    "CLOSED_MANUAL_CL",
]
LLMProviderType = Literal["commandcode", "openrouter", "custom"]
CommandCodeAPIFormat = Literal["auto", "openai_chat", "anthropic_messages", "openai_responses"]


def normalize_strategy_code(raw: str) -> str:
    """Normalize strategy code to uppercase A-Z0-9_ identifier."""
    cleaned = re.sub(r"[^A-Z0-9_]+", "_", raw.strip().upper().replace("-", "_").replace(" ", "_"))
    cleaned = re.sub(r"_+", "_", cleaned).strip("_")
    if not cleaned:
        raise ValueError("Kode strategi tidak valid (gunakan huruf/angka/underscore).")
    return cleaned[:64]


class SetupChecklist(BaseModel):
    """Structured confluence checklist evaluated before final trade decision."""

    htf_trend_ok: bool = False
    pullback_or_level_ok: bool = False
    trigger_candle_ok: bool = False
    volume_ok: bool = False
    momentum_ok: bool = False
    rr_ok: bool = False


class AISetupDecision(BaseModel):
    """Strict structured JSON schema expected from the LLM decision engine."""

    symbol: str
    strategy_used: str = Field(..., min_length=1, max_length=64)
    htf_analysis: str = ""
    ltf_trigger_analysis: str = ""
    checklist: Optional[SetupChecklist] = None
    market_regime: RegimeType
    decision: DecisionType
    entry_type: EntryType
    entry_price: Optional[float] = None
    stop_loss: Optional[float] = None
    take_profit: Optional[float] = None
    risk_reward_ratio: Optional[float] = None
    confidence: int = Field(..., ge=0, le=100)
    invalidation_reason: str
    invalidation_price: Optional[float] = None
    rationale: str


class SetupOut(BaseModel):
    """Serialized trade setup returned to the dashboard."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    scan_run_id: Optional[int] = None
    symbol: str
    strategy_used: str
    decision: str
    market_regime: str
    entry_type: str
    entry_price: float
    stop_loss: float
    take_profit: float
    risk_reward_ratio: float
    confidence: int
    llm_provider: Optional[str] = None
    llm_model: Optional[str] = None
    invalidation_reason: str
    invalidation_price: Optional[float] = None
    invalidation_status: Optional[str] = None
    invalidation_detail: Optional[str] = None
    invalidation_source: Optional[str] = None
    invalidation_checked_at: Optional[datetime] = None
    rationale: str
    status: str
    entry_hit_at: Optional[datetime] = None
    missed_tp_at: Optional[datetime] = None
    missed_tp_price: Optional[float] = None
    manual_action_at: Optional[datetime] = None
    manual_entry_price: Optional[float] = None
    sl_bep_price: Optional[float] = None
    sl_bep_at: Optional[datetime] = None
    tp50_hit_at: Optional[datetime] = None
    tp50_hit_price: Optional[float] = None
    tp50_hit_pct: Optional[int] = None
    manual_notes: Optional[str] = None
    resolved_price: Optional[float] = None
    resolved_at: Optional[datetime] = None
    status_history: Optional[list[dict[str, Any]]] = None
    expires_at: datetime
    features_snapshot: dict[str, Any]
    ai_payload: dict[str, Any]
    created_at: datetime
    updated_at: datetime
    live_price: Optional[float] = None
    unrealized_pnl_pct: Optional[float] = None
    holding_period: Optional[str] = None
    strategy_profile: Optional[dict[str, Any]] = None
    scan_run_started_at: Optional[datetime] = None
    scan_run_settings: Optional[dict[str, Any]] = None
    latest_order: Optional["OrderExecutionOut"] = None


class RecentStatusChangeItem(BaseModel):
    """Latest status transition event surfaced in Daftar Setup recent activity strip."""

    setup_id: int
    symbol: str
    decision: str
    from_status: Optional[str] = None
    to_status: str
    event: str
    note: Optional[str] = None
    price: Optional[float] = None
    at: Optional[str] = None


class SetupListResponse(BaseModel):
    """Paginated list of trade setups."""

    items: list[SetupOut]
    total: int
    status_counts: dict[str, int] = {}
    recent_changes: list[RecentStatusChangeItem] = []


class SetupStatusUpdate(BaseModel):
    """Manual user status update request."""

    status: Literal[
        "OPEN",
        "ENTRY_HIT",
        "EXTENDED",
        "MANUAL_TAKEN",
        "MANUAL_SKIPPED",
        "CLOSED_MANUAL_TP",
        "CLOSED_MANUAL_CL",
        "BEP",
        "EXPIRED",
        "MOVE_SL_BEP",
    ]
    manual_entry_price: Optional[float] = Field(default=None, gt=0)
    sl_bep_price: Optional[float] = Field(default=None, gt=0)
    live_price: Optional[float] = Field(default=None, gt=0)
    stop_loss: Optional[float] = Field(default=None, gt=0)
    take_profit: Optional[float] = Field(default=None, gt=0)
    resolved_price: Optional[float] = Field(default=None, gt=0)
    extend_hours: Optional[int] = Field(default=None, ge=1, le=720)
    manual_notes: Optional[str] = Field(default=None, max_length=2000)


class StrategyAnalyticsItem(BaseModel):
    """Aggregated outcome performance per strategy."""

    strategy_used: str
    total_setups: int
    open_count: int
    open_waiting_count: int = 0
    entry_hit_active_count: int = 0
    extended_active_count: int = 0
    hit_tp_count: int
    hit_tp_auto_count: int = 0
    closed_manual_tp_count: int = 0
    hit_sl_count: int
    hit_sl_auto_count: int = 0
    closed_manual_cl_count: int = 0
    sl_no_entry_count: int = 0
    tp_no_entry_count: int = 0
    bep_count: int = 0
    expired_count: int
    expired_clean_count: int = 0
    expired_after_missed_tp_count: int = 0
    manual_taken_count: int
    manual_skipped_count: int
    decided_count: int
    win_rate_pct: float
    avg_rr: float


class AnalyticsSummaryResponse(BaseModel):
    """Overall & per-strategy analytics summary."""

    total_setups: int
    open_count: int
    total_open_waiting_count: int = 0
    total_entry_hit_active_count: int = 0
    total_extended_active_count: int = 0
    total_manual_taken_count: int = 0
    total_tp_count: int = 0
    total_hit_tp_auto_count: int = 0
    total_closed_manual_tp_count: int = 0
    total_sl_count: int = 0
    total_hit_sl_auto_count: int = 0
    total_closed_manual_cl_count: int = 0
    total_decided_count: int = 0
    total_sl_no_entry_count: int = 0
    total_tp_no_entry_count: int = 0
    total_bep_count: int = 0
    total_expired_count: int = 0
    total_expired_clean_count: int = 0
    total_expired_after_missed_tp_count: int = 0
    total_skipped_count: int = 0
    overall_win_rate_pct: float
    overall_avg_rr: float
    strategies: list[StrategyAnalyticsItem]


class CandlePoint(BaseModel):
    """Single OHLCV candle formatted for TradingView Lightweight Charts."""

    time: int
    open: float
    high: float
    low: float
    close: float
    volume: float


class EMAPoint(BaseModel):
    """Single timestamp/value point for EMA overlay."""

    time: int
    value: float


class ChartDataResponse(BaseModel):
    """Candlestick data with EMA overlays and DSS Bressert oscillator."""

    symbol: str
    interval: str
    candles: list[CandlePoint]
    ema21: list[EMAPoint]
    ema50: list[EMAPoint]
    ema200: list[EMAPoint]
    dss: list[EMAPoint] = []
    dss_signal: list[EMAPoint] = []


class ScanTriggerRequest(BaseModel):
    """Optional parameters for manual scan trigger."""

    strategies: Optional[list[StrategyType]] = None
    top_n: Optional[int] = Field(default=None, ge=1, le=100)


class ScanRunOut(BaseModel):
    """Serialized scan run history row."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    strategy: str
    llm_provider: Optional[str] = None
    llm_model: Optional[str] = None
    total_contracts: int
    top_pairs_count: int
    prefiltered_count: int
    ai_analyzed_count: int
    setups_created_count: int
    status: str
    error_message: Optional[str] = None
    settings_snapshot: Optional[dict[str, Any]] = None
    started_at: datetime
    finished_at: Optional[datetime] = None


class ScanRunListResponse(BaseModel):
    """Paginated list of scan runs."""

    items: list[ScanRunOut]
    total: int


class ScanRunsPruneRequest(BaseModel):
    """Smart prune request for deleting old ScanRun & ScanEvaluation history."""

    before_date: str = Field(..., min_length=10, max_length=10, description="Hapus dari tanggal ini ke belakang (YYYY-MM-DD)")
    tz_offset: int = Field(default=-420, ge=-840, le=840, description="Timezone offset JS getTimezoneOffset() dalam menit (-420 = WIB)")
    only_empty: bool = Field(default=True, description="Jika true, hanya hapus scan run dengan setups_created_count = 0 dan tanpa TradeSetup tertaut")
    dry_run: bool = Field(default=False, description="Jika true, hanya hitung jumlah data tanpa menghapus")


class ScanRunsPruneResponse(BaseModel):
    """Result or preview of smart ScanRun pruning."""

    dry_run: bool
    before_date: str
    only_empty: bool
    runs_matched: int
    evaluations_matched: int
    runs_deleted: int
    evaluations_deleted: int
    message: str


class ScanEvaluationOut(BaseModel):
    """Serialized scan evaluation row showing NO_TRADE / prefilter / rejection reasons."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    scan_run_id: int
    symbol: str
    strategy_used: str
    raw_decision: str
    rejection_reason: str
    confidence: Optional[int] = None
    created_at: datetime


class ScanRunEvaluationsResponse(BaseModel):
    """Full audit detail of a single scan run."""

    run: ScanRunOut
    evaluations: list[ScanEvaluationOut]
    setups: list[SetupOut]
    progress: Optional[dict[str, Any]] = None


class AIModelCreate(BaseModel):
    """Request schema to register a new AI model."""

    name: str = Field(..., min_length=1, max_length=100)
    model_id: str = Field(..., min_length=1, max_length=150)
    provider: LLMProviderType = "commandcode"
    description: Optional[str] = Field(default=None, max_length=255)


class AIModelUpdate(BaseModel):
    """Request schema to edit an existing AI model."""

    name: Optional[str] = Field(default=None, min_length=1, max_length=100)
    model_id: Optional[str] = Field(default=None, min_length=1, max_length=150)
    provider: Optional[LLMProviderType] = None
    description: Optional[str] = Field(default=None, max_length=255)


class AIModelOut(BaseModel):
    """Serialized AI model record."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    model_id: str
    provider: str
    description: Optional[str] = None
    is_active: bool
    is_custom: bool
    created_at: datetime
    updated_at: datetime


class AISettingsOut(BaseModel):
    """Active LLM provider settings with masked API keys."""

    active_provider: str
    active_model_id: str
    active_model_name: str
    active_base_url: str
    commandcode_base_url: str
    commandcode_api_format: CommandCodeAPIFormat = "auto"
    commandcode_api_key_masked: str
    has_commandcode_api_key: bool
    openrouter_base_url: str
    openrouter_api_key_masked: str
    has_openrouter_api_key: bool
    custom_llm_base_url: str
    custom_llm_api_key_masked: str
    has_custom_llm_api_key: bool


class AISettingsUpdate(BaseModel):
    """Update provider selection, base URLs, and API keys."""

    active_provider: Optional[LLMProviderType] = None
    commandcode_base_url: Optional[str] = Field(default=None, max_length=500)
    commandcode_api_format: Optional[CommandCodeAPIFormat] = None
    commandcode_api_key: Optional[str] = None
    openrouter_base_url: Optional[str] = Field(default=None, max_length=500)
    openrouter_api_key: Optional[str] = None
    custom_llm_base_url: Optional[str] = Field(default=None, max_length=500)
    custom_llm_api_key: Optional[str] = None


class AITestRequest(BaseModel):
    """Optional overrides to test connection before saving/activating."""

    provider: Optional[LLMProviderType] = None
    base_url: Optional[str] = None
    api_format: Optional[CommandCodeAPIFormat] = None
    api_key: Optional[str] = None
    model_id: Optional[str] = None


class AITestResponse(BaseModel):
    """Connection test result."""

    success: bool
    message: str
    provider: str
    model_id: str
    latency_ms: Optional[int] = None


class ScannerSettingsOut(BaseModel):
    """Persistent global scanner, MEXC API, LLM runtime, and risk-guard settings."""

    llm_timeout_seconds: int
    llm_max_concurrency: int
    llm_max_tokens: int = 1500
    mexc_base_url: str
    mexc_proxy_url: str
    mexc_max_concurrency: int
    mexc_api_key_masked: str = ""
    has_mexc_api_key: bool = False
    has_mexc_api_secret: bool = False
    mexc_private_enabled: bool = True
    mexc_trading_enabled: bool = False
    mexc_max_risk_usdt: float = 25.0
    mexc_max_margin_usdt: float = 100.0
    mexc_max_leverage: int = 20
    auto_scan_enabled: bool
    scan_mode: Literal["AUTO", "MANUAL"]
    pair_selection_mode: Literal["AI_AUTOPILOT", "CUSTOM", "TOP_N"] = "AI_AUTOPILOT"
    selected_pairs: list[str] = []
    top_n_pairs: int
    auto_pair_min_volume: float = 2_000_000.0
    auto_use_ai_ranking: bool = True
    autopilot_pool_size: int = 40
    autopilot_max_picks: int = 8
    autopilot_auto_adapt_btc: bool = True
    autopilot_event_radar_enabled: bool = False
    quiet_market_mode_enabled: bool = False
    quiet_market_preset: dict[str, Any] = Field(default_factory=dict)
    manual_ai_routing: bool = True
    autopilot_triage_model_id: str = ""
    event_radar_poll_seconds: int = 20
    event_price_burst_pct: float = 1.2
    event_oi_spike_pct: float = 1.5
    event_btc_shock_pct: float = 0.8
    event_cooldown_minutes: int = 30
    event_max_pairs_per_trigger: int = 5
    telegram_enabled: bool = False
    telegram_bot_token_masked: str = ""
    has_telegram_bot_token: bool = False
    telegram_chat_id: str = ""
    telegram_notify_new_setup: bool = True
    telegram_notify_entry_hit: bool = True
    telegram_notify_tp50_bep: bool = True
    telegram_notify_tp_sl: bool = True
    scan_interval_minutes: int
    tracker_mode: Literal["LIVE", "INTERVAL"] = "LIVE"
    tracker_interval_seconds: int
    invalidation_check_enabled: bool = True
    invalidation_check_interval_seconds: int = 300
    active_strategies: list[str]
    min_24h_quote_volume: float
    max_24h_quote_volume: float = 0.0
    min_atr_pct: float
    max_atr_pct: float
    min_confidence: int
    risk_profile: Literal["CONSERVATIVE", "MODERATE", "AGGRESSIVE"] = "CONSERVATIVE"
    sl_cooldown_minutes: int = 90
    sl_sr_buffer_atr: float = 0.4
    max_active_same_direction: int = 5
    ai_critic_enabled: bool = False
    ai_critic_mode: Literal["ADVISORY", "BLOCK"] = "ADVISORY"
    btc_reversal_guard_enabled: bool = True
    btc_reversal_pct_threshold: float = 1.5
    btc_reversal_gate_pct_threshold: float = 1.0
    btc_reversal_alert_ttl_minutes: int = 45
    btc_reversal_cooldown_minutes: int = 30
    btc_mover_auto_interval_minutes: int = 15
    btc_radar_poll_seconds: int = 60
    btc_alignment_mode: Literal["OFF", "SOFT", "STRICT"] = "SOFT"
    btc_alignment_neutral_min_confidence: int = 85
    btc_filter_source: Literal["LEGACY", "REGIME"] = "LEGACY"
    tp_max_rr: float = 2.0


class ScannerSettingsUpdate(BaseModel):
    """Update global scanner, MEXC API, LLM runtime, and risk-guard settings in MySQL."""

    llm_timeout_seconds: Optional[int] = Field(default=None, ge=5, le=300)
    llm_max_concurrency: Optional[int] = Field(default=None, ge=1, le=20)
    llm_max_tokens: Optional[int] = Field(default=None, ge=512, le=8192)
    mexc_base_url: Optional[str] = Field(default=None, min_length=8, max_length=300)
    mexc_proxy_url: Optional[str] = Field(default=None, max_length=300)
    mexc_max_concurrency: Optional[int] = Field(default=None, ge=1, le=20)
    mexc_api_key: Optional[str] = Field(default=None, max_length=256)
    mexc_api_secret: Optional[str] = Field(default=None, max_length=256)
    clear_mexc_api_key: Optional[bool] = None
    clear_mexc_api_secret: Optional[bool] = None
    mexc_private_enabled: Optional[bool] = None
    mexc_trading_enabled: Optional[bool] = None
    mexc_max_risk_usdt: Optional[float] = Field(default=None, ge=1.0, le=100000.0)
    mexc_max_margin_usdt: Optional[float] = Field(default=None, ge=1.0, le=1000000.0)
    mexc_max_leverage: Optional[int] = Field(default=None, ge=1, le=200)
    auto_scan_enabled: Optional[bool] = None
    pair_selection_mode: Optional[Literal["AI_AUTOPILOT", "CUSTOM"]] = None
    selected_pairs: Optional[list[str]] = None
    auto_pair_min_volume: Optional[float] = Field(default=None, ge=0.0)
    auto_use_ai_ranking: Optional[bool] = None
    autopilot_pool_size: Optional[int] = Field(default=None, ge=10, le=100)
    autopilot_max_picks: Optional[int] = Field(default=None, ge=1, le=30)
    autopilot_auto_adapt_btc: Optional[bool] = None
    autopilot_event_radar_enabled: Optional[bool] = None
    quiet_market_mode_enabled: Optional[bool] = None
    manual_ai_routing: Optional[bool] = None
    autopilot_triage_model_id: Optional[str] = Field(default=None, max_length=150)
    event_radar_poll_seconds: Optional[int] = Field(default=None, ge=10, le=120)
    event_price_burst_pct: Optional[float] = Field(default=None, ge=0.3, le=15.0)
    event_oi_spike_pct: Optional[float] = Field(default=None, ge=0.3, le=25.0)
    event_btc_shock_pct: Optional[float] = Field(default=None, ge=0.2, le=10.0)
    event_cooldown_minutes: Optional[int] = Field(default=None, ge=5, le=240)
    event_max_pairs_per_trigger: Optional[int] = Field(default=None, ge=1, le=15)
    telegram_enabled: Optional[bool] = None
    telegram_bot_token: Optional[str] = Field(default=None, max_length=256)
    clear_telegram_bot_token: Optional[bool] = None
    telegram_chat_id: Optional[str] = Field(default=None, max_length=128)
    telegram_notify_new_setup: Optional[bool] = None
    telegram_notify_entry_hit: Optional[bool] = None
    telegram_notify_tp50_bep: Optional[bool] = None
    telegram_notify_tp_sl: Optional[bool] = None
    top_n_pairs: Optional[int] = Field(default=None, ge=1, le=100)
    scan_interval_minutes: Optional[int] = Field(default=None, ge=1, le=1440)
    tracker_mode: Optional[Literal["LIVE", "INTERVAL"]] = None
    tracker_interval_seconds: Optional[int] = Field(default=None, ge=15, le=3600)
    invalidation_check_enabled: Optional[bool] = None
    invalidation_check_interval_seconds: Optional[int] = Field(default=None, ge=30, le=3600)
    active_strategies: Optional[list[str]] = None
    min_24h_quote_volume: Optional[float] = Field(default=None, ge=0.0)
    max_24h_quote_volume: Optional[float] = Field(default=None, ge=0.0)
    min_atr_pct: Optional[float] = Field(default=None, ge=0.0, le=50.0)
    max_atr_pct: Optional[float] = Field(default=None, ge=0.1, le=100.0)
    min_confidence: Optional[int] = Field(default=None, ge=0, le=100)
    risk_profile: Optional[Literal["CONSERVATIVE", "MODERATE", "AGGRESSIVE"]] = None
    sl_cooldown_minutes: Optional[int] = Field(default=None, ge=0, le=1440)
    sl_sr_buffer_atr: Optional[float] = Field(default=None, ge=0.0, le=2.0)
    max_active_same_direction: Optional[int] = Field(default=None, ge=0, le=50)
    ai_critic_enabled: Optional[bool] = None
    ai_critic_mode: Optional[Literal["ADVISORY", "BLOCK"]] = None
    btc_reversal_guard_enabled: Optional[bool] = None
    btc_reversal_pct_threshold: Optional[float] = Field(default=None, ge=0.3, le=5.0)
    btc_reversal_gate_pct_threshold: Optional[float] = Field(default=None, ge=0.3, le=5.0)
    btc_reversal_alert_ttl_minutes: Optional[int] = Field(default=None, ge=5, le=240)
    btc_reversal_cooldown_minutes: Optional[int] = Field(default=None, ge=5, le=240)
    btc_mover_auto_interval_minutes: Optional[int] = Field(default=None, ge=0, le=240)
    btc_radar_poll_seconds: Optional[int] = Field(default=None, ge=15, le=300)
    btc_alignment_mode: Optional[Literal["OFF", "SOFT", "STRICT"]] = None
    btc_alignment_neutral_min_confidence: Optional[int] = Field(default=None, ge=0, le=100)
    btc_filter_source: Optional[Literal["LEGACY", "REGIME"]] = None
    tp_max_rr: Optional[float] = Field(default=None, ge=0.0, le=10.0)


class TelegramTestRequest(BaseModel):
    """Optional override credentials for testing Telegram Bot delivery."""

    bot_token: Optional[str] = Field(default=None, max_length=256)
    chat_id: Optional[str] = Field(default=None, max_length=128)


class TelegramTestResponse(BaseModel):
    """Result of Telegram Bot test message."""

    success: bool
    message: str


class StrategyCreate(BaseModel):
    """Create a new AI trading strategy stored in MySQL."""

    name: str = Field(..., min_length=2, max_length=64)
    display_name: Optional[str] = Field(default=None, max_length=120)
    description: Optional[str] = Field(default=None, max_length=255)
    trade_style: Optional[str] = Field(default="INTRADAY", max_length=40)
    holding_period: Optional[str] = Field(default="4 - 24 Jam", max_length=80)
    suggested_htf: Optional[str] = Field(default="Min60", max_length=20)
    suggested_ltf: Optional[str] = Field(default="Min15", max_length=20)
    suggested_kline_limit: Optional[int] = Field(default=250, ge=60, le=500)
    suggested_expiry_hours: Optional[int] = Field(default=12, ge=1, le=168)
    prompt_text: str = Field(..., min_length=10, max_length=20000)
    min_rr: float = Field(default=1.5, ge=0.5, le=20.0)
    is_active: bool = True
    router_enabled: bool = True

    @field_validator("name")
    @classmethod
    def _clean_name(cls, v: str) -> str:
        return normalize_strategy_code(v)


class StrategyUpdate(BaseModel):
    """Update an existing strategy's code/name, metadata, suggestions, prompt rules, min R:R, or active status."""

    name: Optional[str] = Field(default=None, min_length=2, max_length=64)
    display_name: Optional[str] = Field(default=None, min_length=1, max_length=120)
    description: Optional[str] = Field(default=None, max_length=255)
    trade_style: Optional[str] = Field(default=None, max_length=40)
    holding_period: Optional[str] = Field(default=None, max_length=80)
    suggested_htf: Optional[str] = Field(default=None, max_length=20)
    suggested_ltf: Optional[str] = Field(default=None, max_length=20)
    suggested_kline_limit: Optional[int] = Field(default=None, ge=60, le=500)
    suggested_expiry_hours: Optional[int] = Field(default=None, ge=1, le=168)
    prompt_text: Optional[str] = Field(default=None, min_length=10, max_length=20000)
    min_rr: Optional[float] = Field(default=None, ge=0.5, le=20.0)
    is_active: Optional[bool] = None
    router_enabled: Optional[bool] = None

    @field_validator("name")
    @classmethod
    def _clean_name(cls, v: Optional[str]) -> Optional[str]:
        return normalize_strategy_code(v) if v is not None else None


class StrategyOut(BaseModel):
    """Serialized strategy record from MySQL."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    display_name: str
    description: Optional[str] = None
    trade_style: Optional[str] = None
    holding_period: Optional[str] = None
    suggested_htf: Optional[str] = None
    suggested_ltf: Optional[str] = None
    suggested_kline_limit: Optional[int] = None
    suggested_expiry_hours: Optional[int] = None
    prompt_text: str
    min_rr: float
    is_active: bool
    router_enabled: bool = True
    is_builtin: bool
    created_at: datetime
    updated_at: datetime


class LoginRequest(BaseModel):
    """Username/password login credentials."""

    username: str = Field(..., min_length=1, max_length=64)
    password: str = Field(..., min_length=1, max_length=128)


class LoginResponse(BaseModel):
    """Issued Bearer token payload upon successful login."""

    access_token: str
    token_type: str = "bearer"
    expires_in: int
    username: str


class AuthUserOut(BaseModel):
    """Current authenticated user info."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    username: str
    is_active: bool
    last_login_at: Optional[datetime] = None


class MexcAccountOut(BaseModel):
    """MEXC Futures private API connection status, balance summary, and safety caps."""

    configured: bool
    connected: bool
    trading_enabled: bool
    api_key_masked: str = ""
    base_url: str = ""
    usdt_available: Optional[float] = None
    usdt_equity: Optional[float] = None
    usdt_position_margin: Optional[float] = None
    usdt_frozen: Optional[float] = None
    open_positions_count: int = 0
    max_risk_usdt: float = 25.0
    max_margin_usdt: float = 100.0
    max_leverage: int = 20
    error: Optional[str] = None


class OrderPreviewRequest(BaseModel):
    """Request payload for MEXC Futures order sizing & slippage preview."""

    sizing_mode: Literal["RISK_USDT", "MARGIN_USDT"] = "RISK_USDT"
    amount_usdt: float = Field(..., gt=0, le=100000)
    leverage: int = Field(default=5, ge=1, le=200)
    open_type: Literal["ISOLATED", "CROSS"] = "ISOLATED"
    order_type: Literal["AUTO", "LIMIT", "MARKET"] = "AUTO"
    entry_price_override: Optional[float] = Field(default=None, gt=0)
    stop_loss_override: Optional[float] = Field(default=None, gt=0)
    take_profit_override: Optional[float] = Field(default=None, gt=0)
    max_slippage_pct: float = Field(default=0.5, ge=0.05, le=10.0)


class OrderPreviewOut(BaseModel):
    """Computed contract sizing, precision-rounded prices, fees, and guard checks."""

    setup_id: int
    setup_status: str
    trading_enabled: bool
    symbol: str
    decision: str
    order_type: str
    open_type: str
    sizing_mode: str
    leverage: int

    planned_entry_price: float
    last_price: float
    exec_entry_price: float
    stop_loss: float
    take_profit: float

    contract_size: float
    price_unit: float
    vol_unit: float
    min_vol: float
    max_vol: float
    contract_max_leverage: int

    vol: float
    qty_coin: float
    notional_usdt: float
    estimated_margin_usdt: float
    estimated_fee_usdt: float
    estimated_loss_usdt: float
    estimated_profit_usdt: float
    effective_rr: float
    slippage_pct: float
    estimated_liq_price: Optional[float] = None
    liq_before_sl: bool = False
    suggested_safe_leverage: Optional[int] = None

    available_balance_usdt: Optional[float] = None
    existing_positions_count: int = 0
    can_execute: bool
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class OrderExecuteRequest(OrderPreviewRequest):
    """Request payload to execute a live MEXC Futures order for a TradeSetup."""

    confirm_execute: bool = Field(
        default=False,
        description="Wajib true sebagai konfirmasi eksplisit pengiriman order asli ke MEXC.",
    )
    auto_tp50_bep: bool = Field(
        default=False,
        description="Legacy flag (setara auto_tp50_mode='TP50_AND_BEP').",
    )
    auto_tp50_mode: Literal["NONE", "TP50_AND_BEP"] = Field(
        default="NONE",
        description=(
            "NONE=manual (SL & TP awal), TP50_AND_BEP=Limit Close 50% di 50% menuju TP + auto SL->BEP sisa posisi. "
            "SL_BEP_ONLY dihapus untuk order baru (replay: SL->BEP tanpa partial menurunkan hasil); "
            "order lama dengan mode itu tetap dipantau tracker."
        ),
    )


class OrderExecutionOut(BaseModel):
    """Serialized MEXC Futures order execution audit record."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    setup_id: int
    external_oid: str
    symbol: str
    side: str
    order_type: str
    open_type: str
    leverage: int
    vol: float
    remaining_vol: Optional[float] = None
    remaining_pct: Optional[float] = None
    contract_size: Optional[float] = None
    margin_usdt: float
    live_margin_usdt: Optional[float] = None
    live_unrealized_pnl_usdt: Optional[float] = None
    live_unrealized_roe_pct: Optional[float] = None
    live_realized_pnl_usdt: Optional[float] = None
    live_fair_price: Optional[float] = None
    risk_usdt: float
    entry_price: float
    avg_fill_price: Optional[float] = None
    stop_loss: float
    take_profit: float
    avg_close_price: Optional[float] = None
    realized_pnl_usdt: Optional[float] = None
    fee_usdt: Optional[float] = None
    close_reason: Optional[str] = None
    mexc_order_id: Optional[str] = None
    mexc_stop_order_id: Optional[str] = None
    auto_tp50_bep: bool = False
    auto_tp50_mode: str = "NONE"
    tp50_order_id: Optional[str] = None
    tp50_target_price: Optional[float] = None
    auto_tp50_executed_at: Optional[datetime] = None
    status: str
    filled_at: Optional[datetime] = None
    closed_at: Optional[datetime] = None
    error_message: Optional[str] = None
    created_at: datetime
    updated_at: datetime


SetupOut.model_rebuild()


class SpotTransactionCreate(BaseModel):
    """Create a manual Spot BUY/SELL transaction (IDR)."""

    symbol: str = Field(..., min_length=3, max_length=24, description="Pair Indodax, misal BTCIDR, ETHIDR, SOLIDR")
    side: Literal["BUY", "SELL"] = "BUY"
    executed_at: datetime
    price_idr: float = Field(..., gt=0)
    quantity: Optional[float] = Field(default=None, gt=0)
    total_idr: Optional[float] = Field(default=None, gt=0)
    fee_idr: float = Field(default=0.0, ge=0)
    exchange: str = Field(default="INDODAX", max_length=32)
    notes: Optional[str] = Field(default=None, max_length=1000)


class SpotTransactionUpdate(BaseModel):
    """Update an existing manual Spot BUY/SELL transaction."""

    symbol: Optional[str] = Field(default=None, min_length=3, max_length=24)
    side: Optional[Literal["BUY", "SELL"]] = None
    executed_at: Optional[datetime] = None
    price_idr: Optional[float] = Field(default=None, gt=0)
    quantity: Optional[float] = Field(default=None, gt=0)
    total_idr: Optional[float] = Field(default=None, gt=0)
    fee_idr: Optional[float] = Field(default=None, ge=0)
    exchange: Optional[str] = Field(default=None, max_length=32)
    notes: Optional[str] = Field(default=None, max_length=1000)


class SpotTransactionOut(BaseModel):
    """Serialized Spot transaction record."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    user_id: Optional[int] = None
    symbol: str
    base_asset: str
    quote_asset: str
    side: str
    executed_at: datetime
    price_idr: float
    quantity: float
    total_idr: float
    fee_idr: float
    exchange: str
    notes: Optional[str] = None
    created_at: datetime
    updated_at: datetime


class SpotAssetSummary(BaseModel):
    """Aggregated Spot holdings, weighted average buy price, and PNL for one asset."""

    symbol: str
    base_asset: str
    quote_asset: str = "IDR"
    buy_count: int = 0
    sell_count: int = 0
    held_quantity: float = 0.0
    cost_basis_idr: float = 0.0
    avg_buy_price_idr: Optional[float] = None
    avg_buy_price_usdt: Optional[float] = None
    live_price_idr: Optional[float] = None
    current_value_idr: float = 0.0
    unrealized_pnl_idr: Optional[float] = None
    unrealized_pnl_pct: Optional[float] = None
    realized_pnl_idr: float = 0.0
    total_bought_idr: float = 0.0
    total_sold_idr: float = 0.0
    total_fee_idr: float = 0.0


class SpotSummaryResponse(BaseModel):
    """Overall Spot portfolio summary across all assets."""

    usdt_idr_rate: Optional[float] = None
    total_cost_basis_idr: float = 0.0
    total_current_value_idr: float = 0.0
    total_unrealized_pnl_idr: float = 0.0
    total_unrealized_pnl_pct: Optional[float] = None
    total_realized_pnl_idr: float = 0.0
    total_fee_idr: float = 0.0
    combined_pnl_idr: float = 0.0
    combined_pnl_pct: Optional[float] = None
    assets: list[SpotAssetSummary] = []


class SpotChartResponse(BaseModel):
    """Indodax OHLCV chart data with transaction markers and average buy price line."""

    symbol: str
    chart_symbol: str
    resolution: str
    candles: list[CandlePoint]
    live_price: Optional[float] = None
    avg_buy_price: Optional[float] = None
    transactions: list[SpotTransactionOut] = []


class ResolvedAgentModelOut(BaseModel):
    """Effective provider & model resolved for an automation AI role."""

    provider: str
    model_id: str
    model_name: str
    is_override: bool = False


class AutomationConfigOut(BaseModel):
    """Serialized autonomous AI trading configuration & guardrails."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    enabled: bool
    mode: str
    kill_switch_active: bool
    kill_switch_reason: Optional[str] = None
    kill_switch_triggered_at: Optional[datetime] = None

    max_open_positions: int
    max_same_direction: int
    max_daily_loss_pct: float
    max_risk_per_trade_pct: float
    max_spread_pct: float
    losing_streak_limit: int
    losing_streak_reduce_after: int = 3
    losing_streak_size_multiplier: float = 0.60
    cooldown_minutes: int
    symbol_sl_cooldown_minutes: int
    min_entry_confidence: int
    min_hold_minutes: int
    position_action_cooldown_minutes: int
    semi_auto_reject_cooldown_minutes: int = 30
    position_manager_poll_seconds: int = 60

    entry_agent_model_id: Optional[str] = None
    position_manager_model_id: Optional[str] = None
    position_manager_routine_model_id: Optional[str] = None
    paper_initial_balance_usdt: float = 1000.0
    paper_maker_fee_pct: float = 0.0
    paper_taker_fee_pct: float = 0.02
    paper_slippage_pct: float = 0.03
    paper_default_leverage: int = 5
    resolved_models: dict[str, ResolvedAgentModelOut] = Field(default_factory=dict)
    updated_at: datetime


class AutomationConfigUpdate(BaseModel):
    """Partial update payload for automation_config."""

    enabled: Optional[bool] = None
    mode: Optional[Literal["OFF", "PAPER", "SEMI_AUTO", "SEMI_AUTO_LIVE", "LIVE"]] = None
    max_open_positions: Optional[int] = Field(default=None, ge=1, le=20)
    max_same_direction: Optional[int] = Field(default=None, ge=1, le=20)
    max_daily_loss_pct: Optional[float] = Field(default=None, ge=0.0, le=50.0)
    max_risk_per_trade_pct: Optional[float] = Field(default=None, ge=0.1, le=20.0)
    max_spread_pct: Optional[float] = Field(default=None, ge=0.0, le=5.0)
    losing_streak_limit: Optional[int] = Field(default=None, ge=0, le=20)
    losing_streak_reduce_after: Optional[int] = Field(default=None, ge=0, le=20)
    losing_streak_size_multiplier: Optional[float] = Field(default=None, ge=0.5, le=1.0)
    cooldown_minutes: Optional[int] = Field(default=None, ge=0, le=1440)
    symbol_sl_cooldown_minutes: Optional[int] = Field(default=None, ge=0, le=1440)
    min_entry_confidence: Optional[int] = Field(default=None, ge=0, le=100)
    min_hold_minutes: Optional[int] = Field(default=None, ge=0, le=240)
    position_action_cooldown_minutes: Optional[int] = Field(default=None, ge=0, le=240)
    semi_auto_reject_cooldown_minutes: Optional[int] = Field(default=None, ge=0, le=1440)
    position_manager_poll_seconds: Optional[int] = Field(default=None, ge=15, le=600)
    entry_agent_model_id: Optional[str] = Field(default=None, max_length=150)
    position_manager_model_id: Optional[str] = Field(default=None, max_length=150)
    position_manager_routine_model_id: Optional[str] = Field(default=None, max_length=150)
    paper_initial_balance_usdt: Optional[float] = Field(default=None, ge=10.0, le=10000000.0)
    paper_maker_fee_pct: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    paper_taker_fee_pct: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    paper_slippage_pct: Optional[float] = Field(default=None, ge=0.0, le=5.0)
    paper_default_leverage: Optional[int] = Field(default=None, ge=1, le=100)


class KillSwitchRequest(BaseModel):
    """Toggle global emergency kill switch."""

    active: bool
    reason: Optional[str] = Field(default=None, max_length=255)


class AIDecisionLogOut(BaseModel):
    """Serialized immutable AI decision audit log entry."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    decision_type: str
    symbol: str
    setup_id: Optional[int] = None
    position_id: Optional[str] = None
    mode: str
    provider_used: Optional[str] = None
    model_used: Optional[str] = None
    input_snapshot_json: Optional[dict[str, Any]] = None
    ai_action: str
    confidence: Optional[float] = None
    position_size_multiplier: Optional[float] = None
    reasoning: Optional[str] = None
    key_risks_json: Optional[list[str]] = None
    risk_check_passed: bool
    risk_reject_reason: Optional[str] = None
    execution_status: str
    idempotency_key: Optional[str] = None
    created_at: datetime


class AIDecisionLogListResponse(BaseModel):
    total: int
    items: list[AIDecisionLogOut]


class RiskCircuitEventOut(BaseModel):
    """Serialized risk circuit breaker event."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    event_type: str
    trigger_value: Optional[float] = None
    threshold_value: Optional[float] = None
    paused_until: Optional[datetime] = None
    resolved_at: Optional[datetime] = None
    notes: Optional[str] = None
    created_at: datetime


class RiskCircuitEventListResponse(BaseModel):
    total: int
    items: list[RiskCircuitEventOut]


class PaperPositionOut(BaseModel):
    """Serialized virtual PaperPosition record."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    setup_id: Optional[int] = None
    idempotency_key: Optional[str] = None
    symbol: str
    direction: str
    entry_type: str
    leverage: int
    initial_qty: float
    remaining_qty: float
    margin_usdt: float
    risk_usdt: float
    requested_entry_price: float
    avg_entry_price: Optional[float] = None
    stop_loss: float
    initial_stop_loss: float
    take_profit: float
    last_mark_price: Optional[float] = None
    unrealized_pnl_usdt: float
    realized_pnl_usdt: float
    total_fee_usdt: float
    status: str
    close_reason: Optional[str] = None
    avg_close_price: Optional[float] = None
    opened_at: Optional[datetime] = None
    last_action_at: Optional[datetime] = None
    closed_at: Optional[datetime] = None
    notes: Optional[str] = None
    created_at: datetime
    updated_at: datetime


class PaperPositionListResponse(BaseModel):
    total: int
    items: list[PaperPositionOut]


class PaperOrderOut(BaseModel):
    """Serialized virtual PaperOrder audit record."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    position_id: int
    setup_id: Optional[int] = None
    idempotency_key: Optional[str] = None
    symbol: str
    action: str
    order_type: str
    side: str
    qty: float
    requested_price: Optional[float] = None
    fill_price: Optional[float] = None
    slippage_pct: float
    fee_usdt: float
    realized_pnl_usdt: float
    status: str
    notes: Optional[str] = None
    created_at: datetime


class PaperOrderListResponse(BaseModel):
    total: int
    items: list[PaperOrderOut]


class PaperTickRequest(BaseModel):
    """Feed a price/candle tick into PaperBroker for SL/TP/Limit fill evaluation."""

    symbol: str = Field(..., min_length=3, max_length=32)
    price: float = Field(..., gt=0)
    high: Optional[float] = Field(default=None, gt=0)
    low: Optional[float] = Field(default=None, gt=0)


class PaperPositionActionRequest(BaseModel):
    """Execute a position management action on a PaperPosition through ExecutionRouter."""

    action: Literal["HOLD", "PARTIAL_CLOSE", "MOVE_SL", "CLOSE_NOW"]
    mark_price: float = Field(..., gt=0)
    new_stop_loss: Optional[float] = Field(default=None, gt=0)
    partial_close_pct: Optional[float] = Field(default=None, gt=0, lt=100)
    severe_invalidation: bool = False
    reasoning: Optional[str] = Field(default=None, max_length=1000)
