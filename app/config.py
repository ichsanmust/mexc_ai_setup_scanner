"""Application configuration and strategy constants."""

from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PROMPTS_DIR = PROJECT_ROOT / "prompts"
FRONTEND_DIR = PROJECT_ROOT / "frontend"

StrategyName = Literal[
    "TREND_PULLBACK",
    "BREAKOUT_MOMENTUM",
    "MEAN_REVERSION_SCALP",
]

STRATEGY_MIN_RR: dict[str, float] = {
    "TREND_PULLBACK": 1.8,
    "BREAKOUT_MOMENTUM": 2.0,
    "MEAN_REVERSION_SCALP": 1.5,
}

# Prompt layout (see prompts/README.md):
#   prompts/<strategy_lower>/strategy.json  -> metadata (name, display_name, trade_style, min_rr, ...)
#   prompts/<strategy_lower>/prompt.txt     -> system prompt text
#   prompts/ai_automation/entry_approval.txt, position_manager.txt -> automation agent prompts
AI_AUTOMATION_PROMPTS_DIR = PROMPTS_DIR / "ai_automation"
STRATEGY_META_FILENAME = "strategy.json"
STRATEGY_PROMPT_FILENAME = "prompt.txt"


def strategy_prompt_dir(name: str) -> Path:
    """Folder holding a strategy's metadata and prompt (folder name = lowercase strategy name)."""
    return PROMPTS_DIR / str(name or "").strip().lower()


def iter_strategy_prompt_dirs() -> list[Path]:
    """All strategy folders under prompts/ that contain a strategy.json, sorted by folder name."""
    return sorted(p.parent for p in PROMPTS_DIR.glob(f"*/{STRATEGY_META_FILENAME}"))

DEFAULT_COMMANDCODE_BASE_URL = "https://api.commandcode.ai/provider/v1/chat/completions"
DEFAULT_COMMANDCODE_MESSAGES_URL = "https://api.commandcode.ai/provider/v1/messages"
DEFAULT_COMMANDCODE_RESPONSES_URL = "https://api.commandcode.ai/provider/v1/responses"
DEFAULT_COMMANDCODE_API_FORMAT = "auto"
DEFAULT_OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1/chat/completions"


class Settings(BaseSettings):
    """Environment-backed runtime settings with safe defaults."""

    model_config = SettingsConfigDict(
        env_file=str(PROJECT_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # MySQL / Database
    database_url: str = "mysql+pymysql://root:password@127.0.0.1:3306/mexc_scanner?charset=utf8mb4"
    db_pool_size: int = 15
    db_max_overflow: int = 25
    db_pool_timeout: int = 30
    db_pool_recycle: int = 1800

    # LLM Initial Seed & Fallback
    llm_provider: str = "commandcode"
    llm_base_url: str = DEFAULT_COMMANDCODE_BASE_URL
    llm_api_key: str = ""
    llm_model: str = "google/gemini-2.5-flash"

    commandcode_base_url: str = DEFAULT_COMMANDCODE_BASE_URL
    commandcode_api_format: str = DEFAULT_COMMANDCODE_API_FORMAT
    commandcode_api_key: str = ""
    openrouter_base_url: str = DEFAULT_OPENROUTER_BASE_URL
    openrouter_api_key: str = ""
    custom_llm_base_url: str = ""
    custom_llm_api_key: str = ""

    llm_timeout_seconds: int = 45
    llm_max_concurrency: int = 3
    llm_max_tokens: int = 1500

    # MEXC Public Futures API
    mexc_base_url: str = "https://contract.mexc.com"
    mexc_proxy_url: str = ""
    mexc_max_concurrency: int = 5
    mexc_request_timeout_seconds: float = 15.0

    # MEXC Private Futures API & Safety Caps (.env only — never exposed to frontend/logs)
    mexc_api_key: str = ""
    mexc_api_secret: str = ""
    mexc_trading_enabled: bool = False
    mexc_max_risk_usdt: float = 25.0
    mexc_max_margin_usdt: float = 100.0
    mexc_max_leverage: int = 20
    mexc_recv_window_ms: int = 10000

    # Scanner & Scheduler
    pair_selection_mode: str = "AI_AUTOPILOT"  # AI_AUTOPILOT (+ Hybrid Event Radar) | CUSTOM (TOP_N = internal CLI/test)
    selected_pairs: str = ""
    top_n_pairs: int = 30
    htf_interval: str = "Min60"
    ltf_interval: str = "Min15"
    kline_limit: int = 250
    scan_interval_minutes: int = 15
    tracker_interval_seconds: int = 60
    invalidation_check_enabled: bool = True
    invalidation_check_interval_seconds: int = 300
    setup_expiry_hours: int = 12
    active_strategies: str = "TREND_PULLBACK,BREAKOUT_MOMENTUM,MEAN_REVERSION_SCALP"

    # Pre-Filter & Risk Guard
    min_24h_quote_volume: float = 5_000_000.0
    max_24h_quote_volume: float = 0.0
    auto_pair_min_volume: float = 2_000_000.0  # liquidity floor for AUTO (opportunity) pair mode
    auto_use_ai_ranking: bool = True  # use AI to pick final top_n among rule-scored candidates
    autopilot_pool_size: int = 40  # Stage-1 wide-net pool size for AI_AUTOPILOT mode
    autopilot_max_picks: int = 8  # Stage-2 max routed (pair -> 1 strategy) picks for deep AI analysis
    autopilot_auto_adapt_btc: bool = True  # adapt routing guidance to live BTC Market Mover regime
    # Mode Pilih Pair Manual: Stage-1 skor (0 token) + 1x triage AI -> tiap pair dianalisa dengan 1 strategi terbaik
    manual_ai_routing: bool = True
    autopilot_triage_model_id: str = ""  # optional lighter model for Stage-2 triage (empty = active model)
    # Event Radar (AI_EVENT_DRIVEN mode)
    event_radar_poll_seconds: int = 20
    event_price_burst_pct: float = 1.2
    event_oi_spike_pct: float = 1.5
    event_btc_shock_pct: float = 0.8
    event_cooldown_minutes: int = 30
    event_max_pairs_per_trigger: int = 5
    # Telegram Notifications (Bot Token stored encrypted in DB only)
    telegram_enabled: bool = False
    telegram_chat_id: str = ""
    telegram_notify_new_setup: bool = True
    telegram_notify_entry_hit: bool = True
    telegram_notify_tp50_bep: bool = True
    telegram_notify_tp_sl: bool = True
    min_atr_pct: float = 0.25
    max_atr_pct: float = 8.0
    min_confidence: int = 75
    risk_profile: str = "CONSERVATIVE"
    prescreen_enabled: bool = True
    # Routed modes (AI Autopilot / Event Radar): skip re-asking the LLM for the same pair+strategy
    # after a NO_TRADE until the strategy's LTF candle closes (snapshot is near-identical => same answer).
    no_trade_memo_enabled: bool = True
    sl_cooldown_minutes: int = 90
    sl_sr_buffer_atr: float = 0.4
    max_active_same_direction: int = 5
    ai_critic_enabled: bool = False
    # ADVISORY = setup tetap disimpan + label risiko Critic; BLOCK = setup ditolak bila Critic REJECT
    ai_critic_mode: str = "ADVISORY"
    btc_reversal_guard_enabled: bool = True
    btc_reversal_pct_threshold: float = 1.5
    # Gate setup baru (validator) lebih sensitif dari alarm posisi berjalan (replay 4-12 Des 2026).
    btc_reversal_gate_pct_threshold: float = 1.0
    btc_reversal_alert_ttl_minutes: int = 45
    btc_reversal_cooldown_minutes: int = 30
    btc_mover_auto_interval_minutes: int = 15
    btc_radar_poll_seconds: int = 60  # interval loop BTC Intraday Reversal Radar (15-300 detik)
    # BTC regime alignment gate (validator): OFF | SOFT (block counter-BTC-HTF, neutral BTC needs high conf) | STRICT
    btc_alignment_mode: str = "SOFT"
    btc_alignment_neutral_min_confidence: int = 85
    btc_filter_source: str = "LEGACY"  # LEGACY (F4/F6) | REGIME (Gerbang Regime BTC Desk)
    btc_playbook_detector_enabled: bool = True  # BTC Desk B2: detektor playbook mode sinyal (tanpa order/AI)
    # Cap take-profit distance at max(strategy min_rr, tp_max_rr) R (0 = off). Far TPs rarely fill in replays.
    tp_max_rr: float = 2.0

    # Web Server & Auth
    app_host: str = "0.0.0.0"
    app_port: int = 8001
    auto_start_scheduler: bool = True
    auth_secret_key: str = ""
    auth_token_expire_hours: int = 720  # 30 days default for convenient tablet/desktop login

    @property
    def active_strategy_list(self) -> list[str]:
        """Return validated list of configured active strategy names."""
        items = [s.strip().upper() for s in self.active_strategies.split(",") if s.strip()]
        valid = [s for s in items if s in STRATEGY_MIN_RR]
        return valid or list(STRATEGY_MIN_RR.keys())


settings = Settings()
