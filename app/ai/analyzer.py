"""AI decision engine with MySQL-backed provider/model resolution and strict Pydantic parsing."""

import asyncio
import json
import logging
import re
import random
import time
from typing import Any, Optional

import httpx
from pydantic import ValidationError
from sqlalchemy.orm import Session

from ..config import (
    DEFAULT_COMMANDCODE_API_FORMAT,
    DEFAULT_COMMANDCODE_BASE_URL,
    DEFAULT_OPENROUTER_BASE_URL,
    PROMPTS_DIR,
    STRATEGY_PROMPT_FILES,
    settings,
)
from ..models import AIModel, AppSetting, Strategy
from ..schemas import AISetupDecision

log = logging.getLogger(__name__)

ANALYZER_PROMPT_VERSION = "v5"


def _get_setting_map(db: Session | None) -> dict[str, str]:
    """Fetch app_settings as a key->value dict."""
    if db is None:
        return {}
    rows = db.query(AppSetting).all()
    return {row.key: (row.value or "") for row in rows}


def resolve_active_llm_config(db: Session | None = None) -> dict[str, str]:
    """Resolve active LLM provider, base_url, api_key, and model_id from MySQL with .env fallback."""
    setting_map = _get_setting_map(db)

    active_model_obj: AIModel | None = None
    if db is not None:
        active_model_obj = db.query(AIModel).filter(AIModel.is_active.is_(True)).first()
        if not active_model_obj:
            active_model_obj = db.query(AIModel).order_by(AIModel.id.asc()).first()

    provider = (
        setting_map.get("llm_active_provider")
        or (active_model_obj.provider if active_model_obj else None)
        or settings.llm_provider
        or "commandcode"
    ).strip().lower()
    if provider not in {"commandcode", "openrouter", "custom"}:
        provider = "commandcode"

    model_id = (
        (active_model_obj.model_id if active_model_obj else None)
        or setting_map.get("active_model_id")
        or settings.llm_model
        or "google/gemini-2.5-flash"
    ).strip()
    model_name = active_model_obj.name if active_model_obj else model_id

    api_format = "openai_chat"
    if provider == "openrouter":
        base_url = (
            setting_map.get("openrouter_base_url")
            or settings.openrouter_base_url
            or DEFAULT_OPENROUTER_BASE_URL
        ).strip()
        api_key = (
            setting_map.get("openrouter_api_key")
            or settings.openrouter_api_key
            or (settings.llm_api_key if settings.llm_provider == "openrouter" else "")
        ).strip()
    elif provider == "custom":
        base_url = (
            setting_map.get("custom_llm_base_url")
            or settings.custom_llm_base_url
            or settings.llm_base_url
        ).strip()
        api_key = (
            setting_map.get("custom_llm_api_key")
            or settings.custom_llm_api_key
            or settings.llm_api_key
        ).strip()
    else:
        base_url = (
            setting_map.get("commandcode_base_url")
            or settings.commandcode_base_url
            or DEFAULT_COMMANDCODE_BASE_URL
        ).strip()
        api_key = (
            setting_map.get("commandcode_api_key")
            or settings.commandcode_api_key
            or (settings.llm_api_key if settings.llm_provider == "commandcode" else "")
        ).strip()
        api_format = normalize_commandcode_api_format(
            setting_map.get("commandcode_api_format")
            or settings.commandcode_api_format
            or DEFAULT_COMMANDCODE_API_FORMAT
        )

    # Final fallback if provider-specific key empty but generic LLM_API_KEY was provided
    if not api_key and settings.llm_api_key:
        api_key = settings.llm_api_key.strip()

    return {
        "provider": provider,
        "base_url": base_url,
        "api_format": api_format,
        "api_key": api_key,
        "model_id": model_id,
        "model_name": model_name,
    }


def resolve_llm_config_for_model(
    db: Session | None = None,
    model_id_override: Optional[str] = None,
) -> dict[str, str]:
    """Resolve LLM config for a specific model_id (for AI Autopilot triage tiering), or active model if empty."""
    clean_override = str(model_id_override or "").strip()
    if not clean_override:
        return resolve_active_llm_config(db)

    base_cfg = resolve_active_llm_config(db)
    setting_map = _get_setting_map(db)
    matched: AIModel | None = None
    if db is not None:
        all_models = db.query(AIModel).order_by(AIModel.id.asc()).all()
        low = clean_override.lower()
        for row in all_models:
            if (row.model_id or "").strip().lower() == low:
                matched = row
                break

    if matched is None:
        return {
            **base_cfg,
            "model_id": clean_override,
            "model_name": clean_override,
        }

    provider = (matched.provider or base_cfg["provider"] or "commandcode").strip().lower()
    if provider not in {"commandcode", "openrouter", "custom"}:
        provider = base_cfg["provider"]

    api_format = "openai_chat"
    if provider == "openrouter":
        base_url = (
            setting_map.get("openrouter_base_url")
            or settings.openrouter_base_url
            or DEFAULT_OPENROUTER_BASE_URL
        ).strip()
        api_key = (
            setting_map.get("openrouter_api_key")
            or settings.openrouter_api_key
            or (settings.llm_api_key if settings.llm_provider == "openrouter" else "")
        ).strip()
    elif provider == "custom":
        base_url = (
            setting_map.get("custom_llm_base_url")
            or settings.custom_llm_base_url
            or settings.llm_base_url
        ).strip()
        api_key = (
            setting_map.get("custom_llm_api_key")
            or settings.custom_llm_api_key
            or settings.llm_api_key
        ).strip()
    else:
        base_url = (
            setting_map.get("commandcode_base_url")
            or settings.commandcode_base_url
            or DEFAULT_COMMANDCODE_BASE_URL
        ).strip()
        api_key = (
            setting_map.get("commandcode_api_key")
            or settings.commandcode_api_key
            or (settings.llm_api_key if settings.llm_provider == "commandcode" else "")
        ).strip()
        api_format = normalize_commandcode_api_format(
            setting_map.get("commandcode_api_format")
            or settings.commandcode_api_format
            or DEFAULT_COMMANDCODE_API_FORMAT
        )

    if not api_key and settings.llm_api_key:
        api_key = settings.llm_api_key.strip()
    if not api_key or not base_url:
        return base_cfg

    return {
        "provider": provider,
        "base_url": base_url,
        "api_format": api_format,
        "api_key": api_key,
        "model_id": matched.model_id.strip(),
        "model_name": matched.name or matched.model_id.strip(),
    }


def load_strategy_prompt(strategy: str, db: Session | None = None) -> str:
    """Load system prompt text from DB `strategies` table first, falling back to prompts/ file."""
    strat_key = strategy.strip().upper()
    if db is not None:
        row = db.query(Strategy).filter(Strategy.name == strat_key).first()
        if row and row.prompt_text and row.prompt_text.strip():
            return row.prompt_text

    filename = STRATEGY_PROMPT_FILES.get(strat_key)
    if not filename:
        raise ValueError(f"Unsupported strategy: {strategy}")
    path = PROMPTS_DIR / filename
    return path.read_text(encoding="utf-8")


def load_strategy_prompts_map(db: Session | None, strategies: list[str]) -> dict[str, str]:
    """Batch load strategy prompt texts prior to concurrent async LLM calls."""
    prompts: dict[str, str] = {}
    for strat in strategies:
        key = strat.strip().upper()
        prompts[key] = load_strategy_prompt(key, db=db)
    return prompts


# Module-level caches: the decision schema is static, so build/serialize it once per process.
_CACHED_STRICT_SCHEMA: dict[str, Any] | None = None
_CACHED_RESPONSE_FORMAT: dict[str, Any] | None = None
_CACHED_SCHEMA_JSON: str | None = None


def _get_strict_schema() -> dict[str, Any]:
    global _CACHED_STRICT_SCHEMA
    if _CACHED_STRICT_SCHEMA is None:
        _CACHED_STRICT_SCHEMA = _build_strict_decision_json_schema()
    return _CACHED_STRICT_SCHEMA


def _get_schema_json_str() -> str:
    global _CACHED_SCHEMA_JSON
    if _CACHED_SCHEMA_JSON is None:
        _CACHED_SCHEMA_JSON = json.dumps(_get_strict_schema(), ensure_ascii=False)
    return _CACHED_SCHEMA_JSON


def _get_response_format() -> dict[str, Any]:
    global _CACHED_RESPONSE_FORMAT
    if _CACHED_RESPONSE_FORMAT is None:
        _CACHED_RESPONSE_FORMAT = {
            "type": "json_schema",
            "json_schema": {
                "name": "mexc_trade_setup_decision",
                "strict": True,
                "schema": _get_strict_schema(),
            },
        }
    return _CACHED_RESPONSE_FORMAT


def _build_strict_decision_json_schema() -> dict[str, Any]:
    """Build OpenAI-compatible strict JSON Schema with reasoning-first field order.

    Every property is listed in `required`, `additionalProperties` is false on all objects,
    and nullable fields use `["number", "null"]` without `default` so strict mode succeeds.
    """
    checklist_props = {
        "htf_trend_ok": {"type": "boolean"},
        "pullback_or_level_ok": {"type": "boolean"},
        "trigger_candle_ok": {"type": "boolean"},
        "volume_ok": {"type": "boolean"},
        "momentum_ok": {"type": "boolean"},
        "rr_ok": {"type": "boolean"},
    }
    properties: dict[str, Any] = {
        "symbol": {"type": "string"},
        "strategy_used": {"type": "string"},
        "htf_analysis": {"type": "string"},
        "ltf_trigger_analysis": {"type": "string"},
        "checklist": {
            "type": "object",
            "properties": checklist_props,
            "required": list(checklist_props.keys()),
            "additionalProperties": False,
        },
        "market_regime": {
            "type": "string",
            "enum": ["TRENDING_UP", "TRENDING_DOWN", "RANGING", "HIGH_VOLATILITY_CHOP"],
        },
        "decision": {
            "type": "string",
            "enum": ["LONG", "SHORT", "NO_TRADE"],
        },
        "entry_type": {
            "type": "string",
            "enum": ["MARKET", "LIMIT", "NONE"],
        },
        "entry_price": {"type": ["number", "null"]},
        "stop_loss": {"type": ["number", "null"]},
        "take_profit": {"type": ["number", "null"]},
        "risk_reward_ratio": {"type": ["number", "null"]},
        "confidence": {"type": "integer", "minimum": 0, "maximum": 100},
        "invalidation_reason": {
            "type": "string",
            "description": (
                "Untuk LONG/SHORT: jelaskan kondisi konkret yang membatalkan setup ini "
                "(mis. candle close menembus level SL/support/resistance kunci atau struktur tren patah sebelum entry). "
                "Untuk NO_TRADE: jelaskan alasan utama setup ditolak. Dilarang mengisi null, None, N/A, atau string kosong."
            ),
        },
        "invalidation_price": {
            "type": ["number", "null"],
            "description": (
                "Opsional: level harga invalidasi spesifik jika berbeda dari stop_loss "
                "(mis. support/resistance struktur yang membatalkan setup bila ditembus close candle); null jika sama dengan stop_loss atau NO_TRADE."
            ),
        },
        "rationale": {"type": "string"},
    }
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties.keys()),
        "additionalProperties": False,
    }


def _build_response_format_schema() -> dict[str, Any]:
    """Return OpenAI-compatible json_schema response_format (cached; schema is static)."""
    return _get_response_format()


def _extract_json_content(raw_content: str) -> str:
    """Extract JSON payload from LLM output (handles markdown fences and leading/trailing prose)."""
    cleaned = raw_content.strip()
    fence_match = re.search(r"```(?:json)?\s*([\s\S]*?)```", cleaned, re.IGNORECASE)
    if fence_match:
        cleaned = fence_match.group(1).strip()
    if not cleaned:
        return cleaned
    decoder = json.JSONDecoder()
    if cleaned[0] in "{[":
        try:
            _, end_idx = decoder.raw_decode(cleaned)
            return cleaned[:end_idx].strip()
        except ValueError:
            return cleaned
    for idx, ch in enumerate(cleaned):
        if ch in "{[":
            try:
                _, end_idx = decoder.raw_decode(cleaned, idx)
                return cleaned[idx:end_idx].strip()
            except ValueError:
                continue
    return cleaned


VALID_COMMANDCODE_API_FORMATS = {"auto", "openai_chat", "anthropic_messages", "openai_responses"}

_FORMAT_ENDPOINT_SUFFIXES = {
    "openai_chat": "/chat/completions",
    "anthropic_messages": "/messages",
    "openai_responses": "/responses",
}


def normalize_commandcode_api_format(raw: Optional[str]) -> str:
    """Normalize Command Code API compatibility mode to a supported value."""
    val = str(raw or "").strip().lower()
    return val if val in VALID_COMMANDCODE_API_FORMATS else DEFAULT_COMMANDCODE_API_FORMAT


def resolve_effective_api_format(
    provider: str,
    base_url: str,
    model_id: str,
    api_format: Optional[str] = None,
) -> str:
    """Resolve concrete wire protocol ('openai_chat', 'anthropic_messages', or 'openai_responses')."""
    prov = (provider or "commandcode").strip().lower()
    raw_fmt = str(api_format or "").strip().lower()
    if prov != "commandcode":
        if raw_fmt in {"anthropic_messages", "openai_responses"}:
            return raw_fmt
        return "openai_chat"

    fmt = normalize_commandcode_api_format(raw_fmt)
    if fmt != "auto":
        return fmt

    mid = (model_id or "").strip().lower()
    if mid.startswith("anthropic/") or "claude" in mid:
        return "anthropic_messages"

    clean_url = (base_url or "").strip().rstrip("/").lower()
    if clean_url.endswith("/responses"):
        return "openai_responses"
    return "openai_chat"


def resolve_effective_endpoint_url(
    base_url: str,
    effective_format: str,
    provider: str = "commandcode",
) -> str:
    """Map Command Code base URL path to match the effective API format when standard paths are used."""
    clean_url = (base_url or "").strip().rstrip("/")
    if not clean_url:
        return clean_url
    if (provider or "").strip().lower() != "commandcode":
        return clean_url

    target_suffix = _FORMAT_ENDPOINT_SUFFIXES.get(effective_format, "/chat/completions")
    lower_url = clean_url.lower()
    for suffix in ("/chat/completions", "/messages", "/responses"):
        if lower_url.endswith(suffix):
            return clean_url[: len(clean_url) - len(suffix)] + target_suffix
    if lower_url.endswith("/v1"):
        return clean_url + target_suffix
    if lower_url.endswith("/provider"):
        return clean_url + "/v1" + target_suffix
    return clean_url


def _build_headers(provider: str, api_key: str, effective_format: str = "openai_chat") -> dict[str, str]:
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    if provider == "openrouter":
        headers["HTTP-Referer"] = "http://localhost:8001"
        headers["X-Title"] = "MEXC AI Setup Scanner"
    if effective_format == "anthropic_messages":
        headers["anthropic-version"] = "2023-06-01"
    return headers


def _split_system_and_chat_messages(messages: list[dict[str, str]]) -> tuple[str, list[dict[str, str]]]:
    """Separate system prompts from user/assistant turns for Anthropic Messages & OpenAI Responses."""
    system_parts: list[str] = []
    chat_messages: list[dict[str, str]] = []
    for msg in messages:
        role = str(msg.get("role") or "user").strip().lower()
        content = str(msg.get("content") or "")
        if role == "system":
            if content.strip():
                system_parts.append(content)
        else:
            mapped_role = "assistant" if role == "assistant" else "user"
            chat_messages.append({"role": mapped_role, "content": content})
    return "\n\n".join(system_parts), chat_messages


def _model_deprecates_temperature(model_id: str) -> bool:
    """Return True for models known to reject/deprecate the `temperature` parameter."""
    mid = (model_id or "").strip().lower()
    return "claude" in mid and bool(re.search(r"claude-[a-z]+-5(\b|[-_.])", mid))


async def _post_llm_with_temp_fallback(
    client: httpx.AsyncClient,
    endpoint_url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
) -> httpx.Response:
    """POST to LLM endpoint and transparently retry without `temperature` if the model rejects it."""
    resp = await client.post(endpoint_url, headers=headers, json=payload)
    if resp.status_code in (400, 422) and "temperature" in payload:
        err_lower = resp.text.lower()
        if "temperature" in err_lower and any(
            kw in err_lower for kw in ("deprecated", "unsupported", "not supported", "not allowed", "invalid", "unknown")
        ):
            trimmed = {k: v for k, v in payload.items() if k != "temperature"}
            resp = await client.post(endpoint_url, headers=headers, json=trimmed)
    return resp


def _build_llm_request(
    *,
    provider: str,
    base_url: str,
    api_key: str,
    model_id: str,
    messages: list[dict[str, str]],
    max_tokens: int,
    temperature: float = 0.1,
    api_format: Optional[str] = None,
    response_format: Optional[dict[str, Any]] = None,
) -> tuple[str, dict[str, str], dict[str, Any], str]:
    """Build (endpoint_url, headers, payload, effective_format) for OpenAI Chat, Anthropic Messages, or OpenAI Responses."""
    effective_format = resolve_effective_api_format(
        provider=provider,
        base_url=base_url,
        model_id=model_id,
        api_format=api_format,
    )
    endpoint_url = resolve_effective_endpoint_url(
        base_url=base_url,
        effective_format=effective_format,
        provider=provider,
    )
    headers = _build_headers(provider, api_key, effective_format=effective_format)

    if effective_format == "anthropic_messages":
        system_text, chat_messages = _split_system_and_chat_messages(messages)
        req_model_id = model_id
        if (provider or "").strip().lower() == "commandcode" and req_model_id.lower().startswith("anthropic/"):
            req_model_id = req_model_id.split("/", 1)[1]
        payload: dict[str, Any] = {
            "model": req_model_id,
            "max_tokens": max_tokens,
            "stream": False,
            "messages": chat_messages or [{"role": "user", "content": ""}],
        }
        if not _model_deprecates_temperature(req_model_id):
            payload["temperature"] = temperature
        if system_text:
            payload["system"] = system_text
        return endpoint_url, headers, payload, effective_format

    if effective_format == "openai_responses":
        system_text, chat_messages = _split_system_and_chat_messages(messages)
        payload = {
            "model": model_id,
            "input": chat_messages or [{"role": "user", "content": ""}],
            "max_output_tokens": max_tokens,
            "stream": False,
        }
        if not _model_deprecates_temperature(model_id):
            payload["temperature"] = temperature
        if system_text:
            payload["instructions"] = system_text
        if response_format:
            rf_type = response_format.get("type")
            if rf_type == "json_schema" and isinstance(response_format.get("json_schema"), dict):
                js = response_format["json_schema"]
                payload["text"] = {
                    "format": {
                        "type": "json_schema",
                        "name": js.get("name", "response_schema"),
                        "strict": bool(js.get("strict", True)),
                        "schema": js.get("schema", {}),
                    }
                }
            elif rf_type == "json_object":
                payload["text"] = {"format": {"type": "json_object"}}
        return endpoint_url, headers, payload, effective_format

    payload = {
        "model": model_id,
        "max_tokens": max_tokens,
        "stream": False,
        "messages": messages,
    }
    if not _model_deprecates_temperature(model_id):
        payload["temperature"] = temperature
    if response_format:
        payload["response_format"] = response_format
    return endpoint_url, headers, payload, effective_format


def _is_llm_body_error(raw_resp: Any) -> Optional[str]:
    """Return error message string if HTTP 200 body carries an API-level error without valid output."""
    if not isinstance(raw_resp, dict):
        return None
    if raw_resp.get("type") == "error" and raw_resp.get("error"):
        return str(raw_resp["error"])
    has_output = bool(raw_resp.get("choices") or raw_resp.get("content") or raw_resp.get("output") or raw_resp.get("output_text"))
    if raw_resp.get("error") and not has_output:
        return str(raw_resp["error"])
    return None


def _extract_choice_fields(raw_response: dict[str, Any]) -> tuple[str, str, str]:
    """Extract (content, reasoning, finish_reason) from OpenAI Chat, Anthropic Messages, or OpenAI Responses."""
    if not isinstance(raw_response, dict):
        return "", "", ""

    # 1. OpenAI Chat Completions format
    if raw_response.get("choices"):
        choice = (raw_response.get("choices") or [{}])[0]
        msg = choice.get("message") or {}
        raw_content = msg.get("content")
        if isinstance(raw_content, list):
            parts = [
                str(block.get("text") or "")
                for block in raw_content
                if isinstance(block, dict) and block.get("text")
            ]
            content = "\n".join(p for p in parts if p).strip()
        else:
            content = str(raw_content or "").strip()
        reasoning = str(msg.get("reasoning") or msg.get("reasoning_content") or "").strip()
        finish_reason = str(choice.get("finish_reason") or "").strip().lower()
        return content, reasoning, finish_reason

    # 2. Anthropic Messages format
    if isinstance(raw_response.get("content"), list):
        text_parts: list[str] = []
        thinking_parts: list[str] = []
        for block in raw_response["content"]:
            if not isinstance(block, dict):
                continue
            btype = str(block.get("type") or "").strip().lower()
            if btype == "text" and block.get("text"):
                text_parts.append(str(block["text"]))
            elif btype == "thinking" and block.get("thinking"):
                thinking_parts.append(str(block["thinking"]))
        content = "\n".join(text_parts).strip()
        reasoning = "\n".join(thinking_parts).strip()
        finish_reason = str(raw_response.get("stop_reason") or "").strip().lower()
        return content, reasoning, finish_reason

    # 3. OpenAI Responses API format
    if "output_text" in raw_response or isinstance(raw_response.get("output"), list):
        text_parts = []
        reasoning_parts = []
        if isinstance(raw_response.get("output_text"), str) and raw_response["output_text"].strip():
            text_parts.append(raw_response["output_text"])
        else:
            for item in raw_response.get("output") or []:
                if not isinstance(item, dict):
                    continue
                itype = str(item.get("type") or "").strip().lower()
                if itype == "message":
                    for part in item.get("content") or []:
                        if isinstance(part, dict) and part.get("type") in {"output_text", "text"} and part.get("text"):
                            text_parts.append(str(part["text"]))
                elif itype == "reasoning":
                    for part in item.get("summary") or item.get("content") or []:
                        if isinstance(part, dict) and part.get("text"):
                            reasoning_parts.append(str(part["text"]))
        content = "\n".join(text_parts).strip()
        reasoning = "\n".join(reasoning_parts).strip()
        finish_reason = str(raw_response.get("status") or "").strip().lower()
        return content, reasoning, finish_reason

    return "", "", ""


async def analyze_market_snapshot(
    snapshot: dict[str, Any],
    strategy: str,
    llm_config: dict[str, str],
    client: Optional[httpx.AsyncClient] = None,
    timeout_seconds: Optional[int] = None,
    max_tokens: Optional[int] = None,
    min_confidence: Optional[int] = None,
    risk_profile: Optional[str] = None,
    system_prompt: Optional[str] = None,
    db: Optional[Session] = None,
) -> tuple[AISetupDecision, dict[str, Any]]:
    """Send structured snapshot to configured LLM and validate response into AISetupDecision."""
    api_key = llm_config.get("api_key", "").strip()
    base_url = llm_config.get("base_url", "").strip()
    model_id = llm_config.get("model_id", "").strip()
    provider = llm_config.get("provider", "commandcode").strip()
    api_format = llm_config.get("api_format")

    if not api_key:
        raise RuntimeError(f"API Key untuk provider '{provider}' belum diisi.")
    if not base_url:
        raise RuntimeError(f"Base URL untuk provider '{provider}' belum diisi.")

    resolved_prompt = system_prompt if system_prompt is not None else load_strategy_prompt(strategy, db=db)
    schema_json_str = _get_schema_json_str()
    htf_iv = (snapshot.get("htf_1h") or {}).get("interval", "HTF")
    ltf_iv = (snapshot.get("ltf_15m") or {}).get("interval", "LTF")
    eff_min_conf = max(0, min(100, int(min_confidence if min_confidence is not None else settings.min_confidence)))
    eff_risk_profile = (risk_profile or "CONSERVATIVE").strip().upper()
    if eff_risk_profile == "MODERATE":
        confidence_instruction = (
            f"Mode Risiko Aktif: MODERATE (mengesampingkan batas ketat < 70 dan syarat minor pada aturan strategi). "
            f"Nilai confidence (0-100) berdasarkan kualitas konfluensi: 80-95 (A-Grade lengkap), "
            f"{eff_min_conf}-79 (B/C-Grade: struktur utama, trigger candle, & R:R valid walau 1-2 konfluensi tambahan moderat/belum ekstrem -> "
            f"tetap keluarkan LONG/SHORT selama checklist.trigger_candle_ok=true dan checklist.rr_ok=true, utamakan LIMIT di level kunci), "
            f"<{eff_min_conf} (lemah/berkonflik berat -> NO_TRADE)."
        )
    elif eff_risk_profile == "AGGRESSIVE":
        confidence_instruction = (
            f"Mode Risiko Aktif: AGGRESSIVE (mengesampingkan batas ketat < 70 dan syarat volume/konfluensi sekunder pada aturan strategi). "
            f"Nilai confidence (0-100) untuk setup taktis/early entry: 75-95 (A-Grade), "
            f"{eff_min_conf}-74 (B/C-Grade: ada edge arah, sweep, atau pullback S/R yang layak dengan trigger candle & R:R masuk akal meski konfluensi parsial seperti volume moderat atau HTF MIXED -> "
            f"tetap keluarkan LONG/SHORT selama checklist.trigger_candle_ok=true dan checklist.rr_ok=true dan jelaskan risikonya di rationale), "
            f"<{eff_min_conf} (sangat lemah/berkonflik ekstrem -> NO_TRADE)."
        )
    else:
        b_grade_range = f"{eff_min_conf}-79" if eff_min_conf < 80 else "80+"
        confidence_instruction = (
            f"Nilai confidence (0-100) murni berdasarkan kualitas konfluensi "
            f"(80-95: A-Grade lengkap, {b_grade_range}: B-Grade struktur utama & R:R terpenuhi, <{eff_min_conf}: lemah/berkonflik -> NO_TRADE)."
        )
    user_message = (
        f"Evaluasi snapshot market MEXC Futures berikut untuk strategi {strategy}.\n"
        f"Catatan Struktur Snapshot: key 'htf_1h' berisi ringkasan Higher Timeframe aktual ({htf_iv}) "
        f"dan key 'ltf_15m' berisi ringkasan Lower Timeframe aktual ({ltf_iv}); selalu rujuk field 'interval' aktual tersebut. "
        f"Indikator & recent_candles dihitung murni dari candle yang sudah close (jika ada forming_candle, itu hanya konteks berjalan). "
        f"Potensi squeeze/crowding dinilai dari funding_rate + open_interest_hold_vol (tanpa feed likuidasi terpisah).\n"
        f"Kamus Field Tambahan:\n"
        f"- swept_prior_low / swept_prior_high + prior_swing_low / prior_swing_high: flag sweep & reclaim yang sudah dihitung kode; pakai sebagai sumber utama deteksi sweep.\n"
        f"- dss_cross_up / dss_cross_down: cross DSS terhadap dss_signal yang sudah dihitung kode.\n"
        f"- structure_bias (HH_HL / LH_LL / MIXED_RANGE), ema21_slope_pct, ema50_slope_pct: arah struktur & kemiringan EMA.\n"
        f"- compact_candles_15: 15 candle closed terakhir format {{o,h,l,c,vr}} (vr = volume_ratio).\n"
        f"- pivot_highs_recent / pivot_lows_recent (bars_ago), support_zones / resistance_zones (cluster S/R dengan jumlah sentuhan `touches`), nearest_support_touches / nearest_resistance_touches (level dengan touches >= 2 jauh lebih kuat dari pivot tunggal), support_is_fallback / resistance_is_fallback (true = fallback min/max, bukan pivot asli; jangan dijadikan level kuat).\n"
        f"- adx14, plus_di14, minus_di14, adx_state (STRONG_TREND >=25 / WEAK_TREND 18-25 / CHOPPY_NO_TREND <18), chop14 (>61.8 choppy/ranging, <38.2 trending kuat): gunakan untuk memastikan kekuatan tren dan menghindari whipsaw.\n"
        f"- daily_vwap, dist_to_vwap_pct, pdh (Previous Day High), pdl (Previous Day Low): level likuiditas institusional & magnet sweep/TP.\n"
        f"- level_candidates: kandidat SL/TP beserta R:R dari harga pasar yang sudah dihitung kode; prioritaskan memilih level dari sini dan jangan menghitung ulang secara bebas.\n"
        f"- market_context.btc & relative_strength_vs_btc (rs_1h_pct, rs_4h_pct, rs_bias: OUTPERFORMING/UNDERPERFORMING/NEUTRAL): untuk LONG altcoin utamakan yang OUTPERFORMING/searah BTC, untuk SHORT utamakan yang UNDERPERFORMING; jika melawan tren BTC KUAT (BTC HTF+LTF searah berlawanan), turunkan confidence. Namun saat BTC sedang RANGING/MIXED/tenang, altcoin yang memiliki struktur teknikal bersih, trigger candle valid, & RS kuat tetap layak dieksekusi secara independen tanpa harus menunggu BTC trending.\n"
        f"- market_ticker.open_interest_usdt, oi_to_volume_ratio, oi_delta_pct (perubahan OI antar-scan: harga naik + OI naik = fresh trend; harga naik + OI turun = short covering/rawan fakeout), funding_rate_pct, funding_extreme, mark_index_basis_pct, last_fair_diff_pct: normalisasi OI, status funding, & deviasi harga.\n"
        f"- session_context (session: ASIA/LONDON/NY_OVERLAP/NY_LATE, minutes_to_funding, funding_imminent): waspadai whipsaw sesi ASIA/NY_OVERLAP & hindari entry agresif saat funding_imminent=true dengan funding_extreme=true.\n"
        f"- orderbook (spread_pct, imbalance_ratio [-1..+1], book_bias: BID_HEAVY/ASK_HEAVY/BALANCED, bila tersedia): hindari eksekusi jika spread_pct terlalu lebar atau tembok orderbook berlawanan ekstrem.\n"
        f"- macro_tf (konteks timeframe makro 4H/1D bila tersedia: ema_bias, dist_to_ema200_pct, nearest_support/resistance, dist_to_support/resistance_pct): hindari LONG tepat di bawah resistance makro atau SHORT tepat di atas support makro.\n"
        f"- Disiplin Entry LIMIT vs MARKET: SELALU prioritaskan entry_type='LIMIT' di area pullback/retest/S&R kunci untuk mencegah chasing; gunakan 'MARKET' HANYA jika konfirmasi A-Grade baru saja close sangat dekat level kunci (<= 0.3x atr14 LTF).\n"
        f"Instruksi Evaluasi Berurutan: Isi terlebih dahulu htf_analysis, ltf_trigger_analysis, dan checklist secara objektif "
        f"berdasarkan aturan strategi, baru kemudian tentukan market_regime, decision, level harga, dan confidence. "
        f"Aturan Konsistensi Checklist (WAJIB): Jika checklist.trigger_candle_ok=false ATAU checklist.rr_ok=false, "
        f"WAJIB kembalikan decision='NO_TRADE', entry_type='NONE', dan entry_price/stop_loss/take_profit/risk_reward_ratio=null "
        f"(berlaku di semua mode risiko termasuk MODERATE/AGGRESSIVE maupun order LIMIT). "
        f"Jangan memaksa trigger_candle_ok=true jika candle closed terakhir LTF belum memberi konfirmasi trigger yang valid, "
        f"dan jangan mengisi checklist.volume_ok=true jika ltf_15m.volume_ratio < 0.95. "
        f"Tulis htf_analysis, ltf_trigger_analysis, invalidation_reason, dan rationale secara RINGKAS (maks 2-3 kalimat padat per field) agar output JSON tidak terpotong. "
        f"Aturan invalidation_reason: Untuk decision LONG/SHORT, WAJIB isi kondisi konkret yang membatalkan setup "
        f"(mis. candle close menembus level SL atau struktur kunci sebelum entry) dalam Bahasa Indonesia singkat; "
        f"JANGAN pernah mengisi 'null', 'None', 'N/A', '-', atau kosong. Untuk NO_TRADE, isi alasan utama penolakan. "
        f"{confidence_instruction}\n"
        f"Kembalikan HANYA JSON valid sesuai schema ini:\n{schema_json_str}\n\n"
        f"MARKET SNAPSHOT:\n{json.dumps(snapshot, ensure_ascii=False)}"
    )

    eff_max_tokens = max(512, min(8192, int(max_tokens if max_tokens is not None else settings.llm_max_tokens)))
    initial_messages = [
        {"role": "system", "content": resolved_prompt},
        {"role": "user", "content": user_message},
    ]

    own_client = False
    if client is None:
        eff_timeout = timeout_seconds or settings.llm_timeout_seconds
        client = httpx.AsyncClient(timeout=httpx.Timeout(eff_timeout))
        own_client = True

    try:
        async def _call_llm(
            messages_payload: list[dict[str, str]],
            max_tokens_override: Optional[int] = None,
            force_plain: bool = False,
            max_retries: int = 4,
        ) -> dict[str, Any]:
            req_max_tokens = max_tokens_override if max_tokens_override is not None else eff_max_tokens
            last_err_text = ""
            for attempt in range(max_retries):
                endpoint_url, req_headers, req_plain, eff_fmt = _build_llm_request(
                    provider=provider,
                    base_url=base_url,
                    api_key=api_key,
                    model_id=model_id,
                    messages=messages_payload,
                    max_tokens=req_max_tokens,
                    temperature=0.1,
                    api_format=api_format,
                    response_format=None,
                )
                if force_plain or eff_fmt == "anthropic_messages":
                    resp = await _post_llm_with_temp_fallback(client, endpoint_url, req_headers, req_plain)
                else:
                    _, _, payload_schema, _ = _build_llm_request(
                        provider=provider,
                        base_url=base_url,
                        api_key=api_key,
                        model_id=model_id,
                        messages=messages_payload,
                        max_tokens=req_max_tokens,
                        temperature=0.1,
                        api_format=api_format,
                        response_format=_build_response_format_schema(),
                    )
                    resp = await _post_llm_with_temp_fallback(client, endpoint_url, req_headers, payload_schema)

                    # Graceful fallback if provider rejects strict json_schema format
                    if resp.status_code in (400, 422):
                        log.warning(
                            "Provider %s (%s) returned %s for strict json_schema; falling back to json_object",
                            provider,
                            model_id,
                            resp.status_code,
                        )
                        _, _, payload_obj, _ = _build_llm_request(
                            provider=provider,
                            base_url=base_url,
                            api_key=api_key,
                            model_id=model_id,
                            messages=messages_payload,
                            max_tokens=req_max_tokens,
                            temperature=0.1,
                            api_format=api_format,
                            response_format={"type": "json_object"},
                        )
                        resp = await _post_llm_with_temp_fallback(client, endpoint_url, req_headers, payload_obj)
                        if resp.status_code in (400, 422):
                            log.warning(
                                "Provider %s (%s) returned %s for json_object; falling back to plain request",
                                provider,
                                model_id,
                                resp.status_code,
                            )
                            resp = await _post_llm_with_temp_fallback(client, endpoint_url, req_headers, req_plain)

                # Handle Rate Limit (429) or Server Errors (502, 503, 504) with exponential backoff + jitter
                if resp.status_code in (429, 502, 503, 504):
                    last_err_text = resp.text[:300]
                    if attempt < max_retries - 1:
                        wait_s = (2 ** attempt) * 1.5 + random.uniform(0.5, 2.0)
                        log.warning(
                            "LLM HTTP %s on %s (%s) [attempt %s/%s]; rate-limited or transient error, retrying in %.1fs...",
                            resp.status_code,
                            model_id,
                            snapshot.get("symbol"),
                            attempt + 1,
                            max_retries,
                            wait_s,
                        )
                        await asyncio.sleep(wait_s)
                        continue

                if resp.is_error:
                    raise RuntimeError(f"HTTP {resp.status_code} ({model_id}): {resp.text[:300]}")
                raw_resp = resp.json()
                err_msg = _is_llm_body_error(raw_resp)
                if err_msg:
                    if "rate_limit" in err_msg.lower() or "429" in err_msg:
                        last_err_text = err_msg
                        if attempt < max_retries - 1:
                            wait_s = (2 ** attempt) * 1.5 + random.uniform(0.5, 2.0)
                            log.warning(
                                "LLM body rate limit error on %s (%s) [attempt %s/%s], retrying in %.1fs...",
                                model_id,
                                snapshot.get("symbol"),
                                attempt + 1,
                                max_retries,
                                wait_s,
                            )
                            await asyncio.sleep(wait_s)
                            continue
                    raise RuntimeError(f"LLM API error: {err_msg}")
                return raw_resp
            raise RuntimeError(f"HTTP 429 / Rate limit exceeded after {max_retries} attempts ({model_id}): {last_err_text}")

        messages = list(initial_messages)
        raw_response = await _call_llm(messages)
        content, reasoning, finish_reason = _extract_choice_fields(raw_response)

        # Some thinking/reasoning models place the final JSON inside reasoning when content is empty
        decision: Optional[AISetupDecision] = None
        if not content and reasoning:
            try:
                decision = AISetupDecision.model_validate_json(_extract_json_content(reasoning))
            except (ValidationError, ValueError):
                decision = None

        # Retry once with higher max_tokens & plain mode if content is empty (e.g. thinking exhausted max_tokens)
        if decision is None and not content:
            retry_max_tokens = min(8192, max(eff_max_tokens * 2, 4096))
            log.warning(
                "Model '%s' (%s) returned empty content (finish_reason=%s); retrying once with max_tokens=%s in plain mode",
                model_id,
                snapshot.get("symbol"),
                finish_reason or "unknown",
                retry_max_tokens,
            )
            empty_retry_messages = [
                messages[0],
                {
                    "role": "user",
                    "content": (
                        f"{messages[1]['content']}\n\n"
                        "PENTING: Berpikir singkat saja dan langsung tulis JSON valid sesuai schema pada content utama (jangan sampai terpotong)."
                    ),
                },
            ]
            raw_response = await _call_llm(
                empty_retry_messages,
                max_tokens_override=retry_max_tokens,
                force_plain=True,
            )
            content, reasoning, finish_reason = _extract_choice_fields(raw_response)
            if not content and reasoning:
                try:
                    decision = AISetupDecision.model_validate_json(_extract_json_content(reasoning))
                except (ValidationError, ValueError):
                    decision = None

        if decision is None and not content:
            reason_hint = f" (finish_reason={finish_reason})" if finish_reason else ""
            raise RuntimeError(
                f"Model '{model_id}' mengembalikan content kosong/null{reason_hint}. "
                f"Jika memakai model :thinking, naikkan LLM Max Tokens (mis. 4000) atau pilih model non-thinking."
            )

        if decision is None:
            json_text = _extract_json_content(content)
            try:
                decision = AISetupDecision.model_validate_json(json_text)
            except (ValidationError, ValueError) as parse_err:
                err_lower = str(parse_err).lower()
                is_truncated = (
                    finish_reason in {"length", "max_tokens", "incomplete"}
                    or "eof while parsing" in err_lower
                    or "unterminated string" in err_lower
                    or "unexpected end of" in err_lower
                )
                if is_truncated:
                    retry_max_tokens = min(8192, max(eff_max_tokens * 2, 6144))
                    log.warning(
                        "Truncated JSON detected for %s (%s, finish_reason=%s); retrying once with max_tokens=%s and concise instruction: %s",
                        model_id,
                        snapshot.get("symbol"),
                        finish_reason or "unknown",
                        retry_max_tokens,
                        parse_err,
                    )
                    retry_messages = [
                        messages[0],
                        {
                            "role": "user",
                            "content": (
                                f"{messages[1]['content']}\n\n"
                                "PENTING: Output JSON sebelumnya terpotong karena terlalu panjang. "
                                "Berpikir singkat saja dan kembalikan HANYA 1 objek JSON valid yang LENGKAP sampai kurung tutup '}'. "
                                "Tulis htf_analysis, ltf_trigger_analysis, invalidation_reason, dan rationale SANGAT SINGKAT (maks 1-2 kalimat per field)."
                            ),
                        },
                    ]
                    raw_response = await _call_llm(retry_messages, max_tokens_override=retry_max_tokens)
                else:
                    log.warning(
                        "JSON/Schema validation failed for %s (%s); retrying once: %s",
                        model_id,
                        snapshot.get("symbol"),
                        parse_err,
                    )
                    retry_messages = [
                        *messages,
                        {"role": "assistant", "content": content},
                        {
                            "role": "user",
                            "content": (
                                f"Output JSON sebelumnya gagal validasi schema: {str(parse_err)[:400]}. "
                                f"Perbaiki dan kembalikan HANYA JSON valid sesuai schema tanpa teks lain."
                            ),
                        },
                    ]
                    raw_response = await _call_llm(retry_messages)
                content, _, _ = _extract_choice_fields(raw_response)
                if not content:
                    raise RuntimeError(
                        f"Model '{model_id}' mengembalikan content kosong pada retry validasi JSON."
                    ) from parse_err
                json_text = _extract_json_content(content)
                decision = AISetupDecision.model_validate_json(json_text)

        # Ensure symbol and strategy_used are normalized cleanly
        decision.symbol = snapshot["symbol"]
        decision.strategy_used = strategy.strip().upper()
        return decision, raw_response
    finally:
        if own_client:
            await client.aclose()


PAIR_RANKER_SYSTEM_PROMPT = (
    "Kamu adalah analis crypto futures yang memilih pair paling layak dipindai untuk setup trading "
    "intraday (LONG/SHORT) dari daftar kandidat MEXC Futures. Prioritaskan pair dengan peluang setup "
    "jelas: likuiditas memadai, volatilitas sehat, momentum/struktur berarah, dan funding yang "
    "mengindikasikan potensi squeeze/reversal. Hindari pair yang tampak sudah pump/dump ekstrem tanpa "
    "pola, terlalu sempit range-nya, atau bergerak acak. Jawab HANYA JSON valid."
)


CRITIC_SYSTEM_PROMPT = (
    "Kamu adalah Senior Risk Reviewer yang OBJEKTIF dan SEIMBANG untuk Crypto Futures MEXC. "
    "Ingat: tidak ada setup trading yang 100% sempurna di pasar nyata. JANGAN mencari-cari alasan untuk menolak; "
    "tugasmu membedakan CACAT FATAL (yang membuat setup rawan SL cepat) dari KEKURANGAN MINOR yang wajar.\n\n"
    "CACAT FATAL (alasan valid untuk REJECT):\n"
    "1. Entry (terutama MARKET) menabrak langsung resistance mayor HTF/macro_tf (untuk LONG) atau support mayor "
    "HTF/macro_tf (untuk SHORT) dengan ruang gerak sangat sempit (< 0.5% sebelum tembok S/R).\n"
    "2. Melawan tren HTF yang kuat (LONG saat HTF BEARISH_ALIGNED / SHORT saat HTF BULLISH_ALIGNED) pada strategi trend/breakout.\n"
    "3. Market sangat choppy (adx14 < 16 dan chop14 > 64) pada strategi tren/breakout sehingga rawan whipsaw.\n"
    "4. Red flag eksekusi berat: orderbook spread_pct > 0.25%, atau funding_extreme=true + funding_imminent=true melawan arah, "
    "atau altcoin sangat lemah vs BTC (rs_4h_pct < -2.0% untuk LONG / > +2.0% untuk SHORT).\n\n"
    "BUKAN ALASAN REJECT (tetap APPROVE bila struktur utama, S/R, dan R:R sehat):\n"
    "- relative_strength_vs_btc bernilai NEUTRAL atau hanya sedikit negatif/positif.\n"
    "- Volume moderat pada entry LIMIT pullback/retest.\n"
    "- ADX di zona 18-24 selama struktur EMA & S/R jelas.\n\n"
    "Kembalikan HANYA JSON valid: "
    '{"verdict":"APPROVE"|"REJECT","risk_flags":["<maks 4 poin singkat>"],"reason":"<ringkasan singkat Bahasa Indonesia maks 200 karakter>"}'
)


async def critique_trade_setup(
    snapshot: dict[str, Any],
    decision: AISetupDecision,
    llm_config: dict[str, str],
    client: Optional[httpx.AsyncClient] = None,
    timeout_seconds: Optional[int] = None,
    max_tokens: Optional[int] = None,
    risk_profile: str = "CONSERVATIVE",
) -> dict[str, Any]:
    """Run Stage-2 Devil's Advocate critique on a candidate LONG/SHORT setup.

    Returns {"verdict": "APPROVE"|"REJECT", "risk_flags": [...], "reason": "..."}.
    Fail-open on transient API/parse errors so a critic hiccup does not drop valid setups.
    """
    api_key = llm_config.get("api_key", "").strip()
    base_url = llm_config.get("base_url", "").strip()
    model_id = llm_config.get("model_id", "").strip()
    provider = llm_config.get("provider", "commandcode").strip()
    api_format = llm_config.get("api_format")
    if not api_key or not base_url:
        return {"verdict": "APPROVE", "risk_flags": [], "reason": "Critic dilewati (konfigurasi LLM tidak lengkap)", "skipped": True}

    compact_snap = {
        "symbol": snapshot.get("symbol"),
        "market_ticker": snapshot.get("market_ticker"),
        "session_context": snapshot.get("session_context"),
        "orderbook": snapshot.get("orderbook"),
        "market_context": snapshot.get("market_context"),
        "relative_strength_vs_btc": snapshot.get("relative_strength_vs_btc"),
        "macro_tf": snapshot.get("macro_tf"),
        "htf": {
            k: (snapshot.get("htf_1h") or {}).get(k)
            for k in (
                "interval", "close", "ema_bias", "adx14", "chop14", "rsi14",
                "structure_bias", "nearest_support", "nearest_resistance",
                "dist_to_support_pct", "dist_to_resistance_pct", "daily_vwap", "pdh", "pdl",
            )
        },
        "ltf": {
            k: (snapshot.get("ltf_15m") or {}).get(k)
            for k in (
                "interval", "close", "ema_bias", "adx14", "chop14", "rsi14", "dss",
                "atr14", "volume_ratio", "structure_bias", "swept_prior_low", "swept_prior_high",
                "nearest_support", "nearest_resistance", "nearest_support_touches", "nearest_resistance_touches",
            )
        },
    }
    candidate_plan = {
        "strategy_used": decision.strategy_used,
        "decision": decision.decision,
        "market_regime": decision.market_regime,
        "entry_type": decision.entry_type,
        "entry_price": decision.entry_price,
        "stop_loss": decision.stop_loss,
        "take_profit": decision.take_profit,
        "risk_reward_ratio": decision.risk_reward_ratio,
        "confidence": decision.confidence,
        "rationale": decision.rationale,
    }
    eff_profile = (risk_profile or "CONSERVATIVE").strip().upper()
    if eff_profile in {"MODERATE", "AGGRESSIVE"}:
        profile_rule = (
            f"Mode Risiko Aktif: {eff_profile}. Pilih 'REJECT' HANYA jika ada cacat fatal yang jelas "
            f"(biarkan setup B-Grade dengan 1-2 kekurangan minor tetap 'APPROVE')."
        )
    else:
        profile_rule = (
            "Mode Risiko Aktif: CONSERVATIVE. Pilih 'REJECT' jika ada minimal 1 cacat fatal atau >= 2 red flag serius; "
            "jika tidak ada cacat fatal dan struktur utama sehat, pilih 'APPROVE'."
        )
    user_msg = (
        f"Evaluasi secara objektif kandidat setup berikut untuk {snapshot.get('symbol')}.\n"
        f"{profile_rule}\n"
        f"KANDIDAT SETUP:\n{json.dumps(candidate_plan, ensure_ascii=False)}\n\n"
        f"RINGKASAN MARKET:\n{json.dumps(compact_snap, ensure_ascii=False)}"
    )
    eff_max_tokens = min(1024, max(512, int(max_tokens if max_tokens is not None else settings.llm_max_tokens)))
    critic_messages = [
        {"role": "system", "content": CRITIC_SYSTEM_PROMPT},
        {"role": "user", "content": user_msg},
    ]
    endpoint_url, headers, payload_plain, eff_fmt = _build_llm_request(
        provider=provider,
        base_url=base_url,
        api_key=api_key,
        model_id=model_id,
        messages=critic_messages,
        max_tokens=eff_max_tokens,
        temperature=0.0,
        api_format=api_format,
        response_format=None,
    )

    own_client = False
    if client is None:
        client = httpx.AsyncClient(timeout=httpx.Timeout(timeout_seconds or settings.llm_timeout_seconds))
        own_client = True
    try:
        if eff_fmt == "anthropic_messages":
            resp = await _post_llm_with_temp_fallback(client, endpoint_url, headers, payload_plain)
        else:
            _, _, payload_obj, _ = _build_llm_request(
                provider=provider,
                base_url=base_url,
                api_key=api_key,
                model_id=model_id,
                messages=critic_messages,
                max_tokens=eff_max_tokens,
                temperature=0.0,
                api_format=api_format,
                response_format={"type": "json_object"},
            )
            resp = await _post_llm_with_temp_fallback(client, endpoint_url, headers, payload_obj)
            if resp.status_code in (400, 422):
                resp = await _post_llm_with_temp_fallback(client, endpoint_url, headers, payload_plain)
        if resp.is_error:
            log.warning("AI Critic HTTP %s on %s; fail-open APPROVE", resp.status_code, snapshot.get("symbol"))
            return {"verdict": "APPROVE", "risk_flags": [], "reason": f"Critic error HTTP {resp.status_code}", "skipped": True}
        raw = resp.json()
        content, reasoning, _ = _extract_choice_fields(raw)
        text = content or reasoning
        if not text:
            return {"verdict": "APPROVE", "risk_flags": [], "reason": "Critic response kosong", "skipped": True}
        parsed = json.loads(_extract_json_content(text))
        if not isinstance(parsed, dict):
            return {"verdict": "APPROVE", "risk_flags": [], "reason": "Critic JSON bukan object", "skipped": True}
        verdict = str(parsed.get("verdict") or "APPROVE").strip().upper()
        if verdict not in {"APPROVE", "REJECT"}:
            verdict = "APPROVE"
        flags_raw = parsed.get("risk_flags")
        flags = [str(f).strip()[:120] for f in flags_raw[:4]] if isinstance(flags_raw, list) else []
        reason = str(parsed.get("reason") or "").strip()[:240]
        return {"verdict": verdict, "risk_flags": flags, "reason": reason, "skipped": False}
    except Exception as exc:
        log.warning("AI Critic failed on %s (%s); fail-open APPROVE", snapshot.get("symbol"), exc)
        return {"verdict": "APPROVE", "risk_flags": [], "reason": f"Critic error: {str(exc)[:120]}", "skipped": True}
    finally:
        if own_client:
            await client.aclose()


def _compact_candidate(c: dict[str, Any]) -> dict[str, Any]:
    t = c.get("ticker") or {}
    last = float(t.get("lastPrice") or 0.0)
    high = float(t.get("high24Price") or 0.0)
    low = float(t.get("lower24Price") or 0.0)
    span = high - low
    return {
        "symbol": c["symbol"],
        "rule_score": c.get("auto_score"),
        "price": last,
        "change_24h_pct": round(float(t.get("riseFallRate") or 0.0) * 100.0, 2),
        "range_24h_pct": round(span / last * 100.0, 2) if last > 0 else None,
        "pos_in_range_pct": round((last - low) / span * 100.0, 1) if span > 0 else None,
        "funding_rate_pct": round(float(t.get("fundingRate") or 0.0) * 100.0, 4),
        "volume_24h_usdt_m": round(float(t.get("amount24") or 0.0) / 1e6, 1),
    }


def _recover_picks_from_truncated_json(text: str) -> list[dict[str, Any]]:
    """Salvage complete `{"symbol": ..., "reason": ...}` objects from truncated JSON output."""
    decoder = json.JSONDecoder()
    recovered: list[dict[str, Any]] = []
    idx = 0
    n = len(text)
    while idx < n:
        pos = text.find("{", idx)
        if pos == -1:
            break
        try:
            obj, end = decoder.raw_decode(text, pos)
        except ValueError:
            idx = pos + 1
            continue
        if isinstance(obj, dict) and "symbol" in obj:
            recovered.append(obj)
            idx = end
        else:
            idx = pos + 1
    return recovered


async def rank_pairs_with_ai(
    candidates: list[dict[str, Any]],
    pick_n: int,
    llm_config: dict[str, str],
    btc_context: Optional[dict[str, Any]] = None,
    client: Optional[httpx.AsyncClient] = None,
    timeout_seconds: Optional[int] = None,
    max_tokens: Optional[int] = None,
) -> tuple[list[dict[str, str]], dict[str, Any]]:
    """Ask the LLM to pick the best `pick_n` pairs among rule-scored candidates.

    Returns ([{"symbol", "reason"}, ...] in ranked order, raw_response). Only symbols present in
    `candidates` are kept (hallucinated symbols are dropped). Raises RuntimeError on config/API/parse
    failure so callers can fall back to rule-based ranking.
    """
    api_key = llm_config.get("api_key", "").strip()
    base_url = llm_config.get("base_url", "").strip()
    model_id = llm_config.get("model_id", "").strip()
    provider = llm_config.get("provider", "commandcode").strip()
    api_format = llm_config.get("api_format")
    if not api_key:
        raise RuntimeError(f"API Key untuk provider '{provider}' belum diisi.")
    if not base_url:
        raise RuntimeError(f"Base URL untuk provider '{provider}' belum diisi.")
    if not candidates:
        return [], {}

    allowed = {c["symbol"] for c in candidates}
    pick_n = max(1, min(int(pick_n), len(candidates)))
    if btc_context:
        btc_section = (
            f"Konteks BTC_USDT (hasil scan Market Mover terakhir, cek 'scanned_at' untuk umurnya): "
            f"{json.dumps(btc_context, ensure_ascii=False)}\n"
            f"Gunakan konteks BTC: saat BTC TRENDING utamakan altcoin yang bergerak searah bias BTC; "
            f"saat RANGING utamakan pair dengan range jelas untuk mean reversion/scalp; saat volatilitas "
            f"tinggi atau funding ekstrem utamakan pair paling likuid dan hindari yang sudah pump/dump ekstrem.\n"
        )
    else:
        btc_section = "Konteks BTC_USDT tidak tersedia; nilai kandidat murni dari datanya sendiri.\n"
    user_message = (
        f"Pilih maksimal {pick_n} pair terbaik (urut dari paling menjanjikan) dari kandidat berikut.\n"
        f"'rule_score' adalah skor peluang berbasis rumus (0-100) sebagai referensi, bukan keharusan.\n"
        f"{btc_section}"
        f"Kembalikan HANYA JSON kompak (tanpa komentar/markdown): "
        f'{{"picks":[{{"symbol":"<SYMBOL dari kandidat>","reason":"<alasan singkat maks 100 karakter>"}}]}}\n\n'
        f"KANDIDAT:\n{json.dumps([_compact_candidate(c) for c in candidates], ensure_ascii=False)}"
    )
    configured_max = int(max_tokens if max_tokens is not None else settings.llm_max_tokens)
    needed_max = max(2048, pick_n * 120 + 1024)
    effective_max_tokens = min(8192, max(configured_max, needed_max))
    rank_messages = [
        {"role": "system", "content": PAIR_RANKER_SYSTEM_PROMPT},
        {"role": "user", "content": user_message},
    ]
    endpoint_url, headers, payload_plain, eff_fmt = _build_llm_request(
        provider=provider,
        base_url=base_url,
        api_key=api_key,
        model_id=model_id,
        messages=rank_messages,
        max_tokens=effective_max_tokens,
        temperature=0.2,
        api_format=api_format,
        response_format=None,
    )

    own_client = False
    if client is None:
        client = httpx.AsyncClient(timeout=httpx.Timeout(timeout_seconds or settings.llm_timeout_seconds))
        own_client = True
    try:
        if eff_fmt == "anthropic_messages":
            resp = await _post_llm_with_temp_fallback(client, endpoint_url, headers, payload_plain)
        else:
            _, _, payload_obj, _ = _build_llm_request(
                provider=provider,
                base_url=base_url,
                api_key=api_key,
                model_id=model_id,
                messages=rank_messages,
                max_tokens=effective_max_tokens,
                temperature=0.2,
                api_format=api_format,
                response_format={"type": "json_object"},
            )
            resp = await _post_llm_with_temp_fallback(client, endpoint_url, headers, payload_obj)
            if resp.status_code in (400, 422):
                resp = await _post_llm_with_temp_fallback(client, endpoint_url, headers, payload_plain)
        if resp.is_error:
            raise RuntimeError(f"HTTP {resp.status_code} ({model_id}): {resp.text[:300]}")
        raw = resp.json()
        content, reasoning, _ = _extract_choice_fields(raw)
        text = content or reasoning
        if not text:
            raise RuntimeError(f"Model '{model_id}' mengembalikan content kosong untuk ranking pair.")
        try:
            parsed = json.loads(_extract_json_content(text))
        except ValueError as exc:
            recovered = _recover_picks_from_truncated_json(text)
            if recovered:
                log.warning(
                    "AI pair ranking JSON truncated (%s); recovered %s complete picks.",
                    exc,
                    len(recovered),
                )
                parsed = {"picks": recovered}
            else:
                raise RuntimeError(f"Ranking pair AI bukan JSON valid: {exc}") from exc
    finally:
        if own_client:
            await client.aclose()

    raw_picks = parsed.get("picks") if isinstance(parsed, dict) else parsed
    if not isinstance(raw_picks, list):
        raise RuntimeError("Ranking pair AI tidak memuat daftar 'picks'.")

    picks: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in raw_picks:
        sym = str(item.get("symbol") if isinstance(item, dict) else item or "").strip().upper()
        if sym not in allowed or sym in seen:
            continue
        seen.add(sym)
        reason = str(item.get("reason") or "").strip()[:200] if isinstance(item, dict) else ""
        picks.append({"symbol": sym, "reason": reason})
        if len(picks) >= pick_n:
            break
    if not picks:
        raise RuntimeError("Ranking pair AI tidak menghasilkan simbol valid dari kandidat.")
    return picks, raw


AI_AUTOPILOT_TRIAGE_SYSTEM_PROMPT = (
    "Anda adalah AI Hunter & Strategy Router untuk MEXC USDT-M Perpetual Futures.\n"
    "Tugas Anda dalam 1 tahap triage cepat:\n"
    "1. Tinjau ringkasan teknikal Stage-1 (LTF) dari pool kandidat pair dan konteks BTC_USDT.\n"
    "2. Pilih maksimal `max_picks` pair yang PALING MATANG untuk dianalisa mendalam (Stage-3).\n"
    "3. Petakan SETIAP pair terpilih ke TEPAT 1 strategi paling cocok dari daftar strategi yang tersedia "
    "(agar tidak boros token menjalankan semua strategi di setiap pair).\n"
    "Panduan Routing:\n"
    "- Tren EMA selaras + ADX >= 20 + dekat EMA21/S&R -> utamakan strategi TREND/PULLBACK.\n"
    "- Kompresi rendah (compression <= 0.55) DENGAN vol_ratio >= 1.0 atau volume spike >= 1.5x dekat S&R -> utamakan strategi BREAKOUT/MOMENTUM (jangan pilih BREAKOUT jika vol_ratio < 0.95).\n"
    "- Liquidity sweep (swept_low/swept_high=true) atau market RANGING dekat S&R -> utamakan strategi SCALP/MEAN_REVERSION/SWEEP.\n"
    "- Selaraskan dengan konteks BTC: saat BTC trending kuat, utamakan pair searah bias BTC & RS searah; "
    "saat BTC sedang RANGING/MIXED/tenang, tetap pilih altcoin yang punya momentum/struktur bersih & RS kuat secara independen; "
    "hindari pair choppy (chop14 >= 64 tanpa sweep/squeeze) atau terlalu overextended.\n"
    "- Jika kandidat tidak layak, boleh mengembalikan jumlah lebih sedikit dari max_picks (bahkan list kosong).\n"
    "Kembalikan HANYA JSON valid tanpa markdown atau teks tambahan."
)


def _recover_routes_from_truncated_json(text: str) -> list[dict[str, Any]]:
    """Salvage complete route objects `{"symbol": ..., "strategy": ...}` from truncated JSON."""
    decoder = json.JSONDecoder()
    recovered: list[dict[str, Any]] = []
    idx = 0
    n = len(text)
    while idx < n:
        pos = text.find("{", idx)
        if pos == -1:
            break
        try:
            obj, end = decoder.raw_decode(text, pos)
        except ValueError:
            idx = pos + 1
            continue
        if isinstance(obj, dict) and "symbol" in obj and "strategy" in obj:
            recovered.append(obj)
            idx = end
        else:
            idx = pos + 1
    return recovered


async def triage_and_route_pairs_with_ai(
    candidates: list[dict[str, Any]],
    strategies: list[dict[str, Any]],
    max_picks: int,
    llm_config: dict[str, str],
    btc_context: Optional[dict[str, Any]] = None,
    risk_profile: str = "CONSERVATIVE",
    client: Optional[httpx.AsyncClient] = None,
    timeout_seconds: Optional[int] = None,
    max_tokens: Optional[int] = None,
) -> tuple[list[dict[str, str]], dict[str, Any]]:
    """Stage-2 AI Hunter + Autopilot batch triage: pick top pairs and route each to 1 best strategy.

    Returns ([{"symbol", "strategy", "bias", "reason"}, ...], raw_response).
    """
    api_key = llm_config.get("api_key", "").strip()
    base_url = llm_config.get("base_url", "").strip()
    model_id = llm_config.get("model_id", "").strip()
    provider = llm_config.get("provider", "commandcode").strip()
    api_format = llm_config.get("api_format")
    if not api_key:
        raise RuntimeError(f"API Key untuk provider '{provider}' belum diisi.")
    if not base_url:
        raise RuntimeError(f"Base URL untuk provider '{provider}' belum diisi.")
    if not candidates or not strategies:
        return [], {}

    allowed_symbols = {str(c.get("symbol") or "").strip().upper() for c in candidates if c.get("symbol")}
    allowed_strategies = {
        str(s.get("name") or "").strip().upper(): str(s.get("name") or "").strip().upper()
        for s in strategies
        if s.get("name")
    }
    if not allowed_symbols or not allowed_strategies:
        return [], {}

    pick_limit = max(1, min(int(max_picks), len(allowed_symbols)))
    strat_catalog = [
        {
            "name": str(s.get("name") or "").strip().upper(),
            "style": s.get("trade_style") or "INTRADAY",
            "tf": f"{s.get('htf', '-')}/{s.get('ltf', '-')}",
            "desc": str(s.get("description") or "")[:120],
        }
        for s in strategies
        if s.get("name")
    ]
    btc_section = (
        f"Konteks BTC_USDT Live: {json.dumps(btc_context, ensure_ascii=False)}\n"
        if btc_context
        else "Konteks BTC_USDT tidak tersedia; nilai kandidat dari struktur teknikal masing-masing.\n"
    )
    user_message = (
        f"Pilih maksimal {pick_limit} pair paling matang (urut dari prioritas tertinggi) "
        f"dan petakan masing-masing ke TEPAT 1 strategi dari daftar STRATEGI TERSEDIA.\n"
        f"Mode Risiko: {(risk_profile or 'CONSERVATIVE').strip().upper()}.\n"
        f"{btc_section}"
        f"STRATEGI TERSEDIA:\n{json.dumps(strat_catalog, ensure_ascii=False)}\n\n"
        f"Kembalikan HANYA JSON kompak (berpikir singkat saja, jangan bertele-tele):\n"
        f'{{"routes":[{{"symbol":"<SYMBOL>","strategy":"<STRATEGY_NAME>","bias":"LONG|SHORT","reason":"<alasan maks 50 karakter>"}}]}}\n\n'
        f"KANDIDAT STAGE-1 ({len(candidates)} pair):\n"
        f"{json.dumps(candidates, ensure_ascii=False)}"
    )

    configured_max = int(max_tokens if max_tokens is not None else settings.llm_max_tokens)
    needed_max = max(3072, pick_limit * 180 + 1600)
    effective_max_tokens = min(8192, max(configured_max, needed_max))
    triage_messages = [
        {"role": "system", "content": AI_AUTOPILOT_TRIAGE_SYSTEM_PROMPT},
        {"role": "user", "content": user_message},
    ]

    own_client = False
    if client is None:
        client = httpx.AsyncClient(timeout=httpx.Timeout(timeout_seconds or settings.llm_timeout_seconds))
        own_client = True

    async def _call_triage(
        msgs: list[dict[str, str]],
        req_max_tokens: int,
        force_plain: bool = False,
        max_retries: int = 3,
    ) -> dict[str, Any]:
        last_err = ""
        for attempt in range(max_retries):
            ep_url, req_headers, req_plain, eff_fmt = _build_llm_request(
                provider=provider,
                base_url=base_url,
                api_key=api_key,
                model_id=model_id,
                messages=msgs,
                max_tokens=req_max_tokens,
                temperature=0.15,
                api_format=api_format,
                response_format=None,
            )
            if force_plain or eff_fmt == "anthropic_messages":
                resp = await _post_llm_with_temp_fallback(client, ep_url, req_headers, req_plain)
            else:
                _, _, payload_obj, _ = _build_llm_request(
                    provider=provider,
                    base_url=base_url,
                    api_key=api_key,
                    model_id=model_id,
                    messages=msgs,
                    max_tokens=req_max_tokens,
                    temperature=0.15,
                    api_format=api_format,
                    response_format={"type": "json_object"},
                )
                resp = await _post_llm_with_temp_fallback(client, ep_url, req_headers, payload_obj)
                if resp.status_code in (400, 422):
                    resp = await _post_llm_with_temp_fallback(client, ep_url, req_headers, req_plain)

            if resp.status_code in (429, 502, 503, 504):
                last_err = resp.text[:300]
                if attempt < max_retries - 1:
                    wait_s = (2 ** attempt) * 1.2 + random.uniform(0.3, 1.0)
                    log.warning(
                        "AI Autopilot triage HTTP %s (%s) [attempt %s/%s], retrying in %.1fs...",
                        resp.status_code,
                        model_id,
                        attempt + 1,
                        max_retries,
                        wait_s,
                    )
                    await asyncio.sleep(wait_s)
                    continue
            if resp.is_error:
                raise RuntimeError(f"HTTP {resp.status_code} ({model_id}): {resp.text[:300]}")
            raw_resp = resp.json()
            err_msg = _is_llm_body_error(raw_resp)
            if err_msg:
                if ("rate_limit" in err_msg.lower() or "429" in err_msg) and attempt < max_retries - 1:
                    last_err = err_msg
                    await asyncio.sleep((2 ** attempt) * 1.2 + random.uniform(0.3, 1.0))
                    continue
                raise RuntimeError(f"LLM API error: {err_msg}")
            return raw_resp
        raise RuntimeError(f"AI Autopilot triage rate-limited ({model_id}): {last_err}")

    try:
        raw = await _call_triage(triage_messages, effective_max_tokens)
        content, reasoning, finish_reason = _extract_choice_fields(raw)
        text = content or reasoning

        # Retry once with higher max_tokens & plain mode if empty (e.g. thinking model exhausted max_tokens)
        if not text:
            retry_max = min(8192, max(effective_max_tokens * 2, 4096))
            log.warning(
                "AI Autopilot triage model '%s' returned empty content (finish_reason=%s, keys=%s); "
                "retrying once with max_tokens=%s",
                model_id,
                finish_reason or "unknown",
                list(raw.keys())[:8] if isinstance(raw, dict) else type(raw).__name__,
                retry_max,
            )
            retry_messages = [
                triage_messages[0],
                {
                    "role": "user",
                    "content": (
                        f"{triage_messages[1]['content']}\n\n"
                        "PENTING: Berpikir singkat saja dan langsung tulis JSON valid `{\"routes\":[...]}` "
                        "pada output utama tanpa teks tambahan."
                    ),
                },
            ]
            raw = await _call_triage(retry_messages, retry_max, force_plain=True)
            content, reasoning, finish_reason = _extract_choice_fields(raw)
            text = content or reasoning

        if not text:
            reason_hint = f" (finish_reason={finish_reason})" if finish_reason else ""
            raise RuntimeError(
                f"Model '{model_id}' mengembalikan content kosong untuk AI Autopilot triage{reason_hint}."
            )
        try:
            parsed = json.loads(_extract_json_content(text))
        except ValueError as exc:
            recovered_first = _recover_routes_from_truncated_json(text)
            # Retry once with higher max_tokens when JSON was truncated so we don't lose remaining candidates
            retry_max = min(8192, max(effective_max_tokens * 2, 6144))
            log.warning(
                "AI Autopilot triage JSON truncated (%s, finish_reason=%s, recovered=%s); "
                "retrying once with max_tokens=%s",
                exc,
                finish_reason or "unknown",
                len(recovered_first),
                retry_max,
            )
            trunc_retry_messages = [
                triage_messages[0],
                {
                    "role": "user",
                    "content": (
                        f"{triage_messages[1]['content']}\n\n"
                        "PENTING: Output sebelumnya terpotong. Berpikir sangat singkat dan langsung tulis "
                        'JSON LENGKAP `{"routes":[...]}` dengan reason maksimal 40 karakter per item.'
                    ),
                },
            ]
            parsed = None
            try:
                raw_retry = await _call_triage(trunc_retry_messages, retry_max, force_plain=True)
                c2, r2, _ = _extract_choice_fields(raw_retry)
                text2 = c2 or r2
                if text2:
                    try:
                        parsed = json.loads(_extract_json_content(text2))
                        raw = raw_retry
                    except ValueError:
                        recovered_retry = _recover_routes_from_truncated_json(text2)
                        best_recovered = (
                            recovered_retry if len(recovered_retry) >= len(recovered_first) else recovered_first
                        )
                        if best_recovered:
                            log.warning(
                                "AI Autopilot triage retry also truncated; recovered %s complete routes.",
                                len(best_recovered),
                            )
                            parsed = {"routes": best_recovered}
            except Exception as retry_exc:
                log.warning("AI Autopilot triage truncation retry failed: %s", retry_exc)

            if parsed is None:
                if recovered_first:
                    log.warning(
                        "AI Autopilot triage JSON truncated (%s); recovered %s complete routes.",
                        exc,
                        len(recovered_first),
                    )
                    parsed = {"routes": recovered_first}
                else:
                    raise RuntimeError(f"Triage AI Autopilot bukan JSON valid: {exc}") from exc
    finally:
        if own_client:
            await client.aclose()

    raw_routes = parsed.get("routes") if isinstance(parsed, dict) else parsed
    if not isinstance(raw_routes, list):
        raise RuntimeError("Triage AI Autopilot tidak memuat daftar 'routes'.")

    routes: list[dict[str, str]] = []
    seen_syms: set[str] = set()
    for item in raw_routes:
        if not isinstance(item, dict):
            continue
        sym = str(item.get("symbol") or "").strip().upper()
        strat = str(item.get("strategy") or "").strip().upper()
        if sym not in allowed_symbols or sym in seen_syms:
            continue
        if strat not in allowed_strategies:
            continue
        seen_syms.add(sym)
        raw_bias = str(item.get("bias") or "").strip().upper()
        bias = raw_bias if raw_bias in {"LONG", "SHORT"} else "NEUTRAL"
        reason = str(item.get("reason") or "").strip()[:180]
        routes.append({
            "symbol": sym,
            "strategy": allowed_strategies[strat],
            "bias": bias,
            "reason": reason,
        })
        if len(routes) >= pick_limit:
            break
    return routes, raw


async def test_llm_connection(
    provider: str,
    base_url: str,
    api_key: str,
    model_id: str,
    api_format: Optional[str] = None,
) -> dict[str, Any]:
    """Verify connectivity and measure latency to OpenRouter / Command Code AI / Custom LLM."""
    if not api_key or not api_key.strip():
        return {
            "success": False,
            "message": f"API Key untuk provider '{provider}' masih kosong.",
            "provider": provider,
            "model_id": model_id,
            "latency_ms": None,
        }
    if not base_url or not base_url.strip():
        return {
            "success": False,
            "message": f"Base URL untuk provider '{provider}' tidak boleh kosong.",
            "provider": provider,
            "model_id": model_id,
            "latency_ms": None,
        }

    endpoint_url, headers, payload, eff_fmt = _build_llm_request(
        provider=provider,
        base_url=base_url.strip(),
        api_key=api_key.strip(),
        model_id=model_id,
        messages=[{"role": "user", "content": "Reply with one word: OK"}],
        max_tokens=64,
        temperature=0,
        api_format=api_format,
        response_format=None,
    )

    start = time.perf_counter()
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(20.0)) as client:
            resp = await _post_llm_with_temp_fallback(client, endpoint_url, headers, payload)
            latency_ms = int((time.perf_counter() - start) * 1000)

            if resp.status_code == 200:
                try:
                    data = resp.json()
                except ValueError:
                    ctype = resp.headers.get("content-type", "-")
                    snippet = resp.text.strip()[:300] or "(response body kosong)"
                    return {
                        "success": False,
                        "message": f"HTTP 200 dari {provider}, tetapi respons bukan JSON ({ctype}): {snippet}",
                        "provider": provider,
                        "model_id": model_id,
                        "latency_ms": latency_ms,
                    }
                err_msg = _is_llm_body_error(data)
                if err_msg:
                    return {
                        "success": False,
                        "message": f"Error dari {provider}: {err_msg}",
                        "provider": provider,
                        "model_id": model_id,
                        "latency_ms": latency_ms,
                    }
                content, reasoning, _ = _extract_choice_fields(data)
                reply = (content or reasoning).strip()
                fmt_label = f" [{eff_fmt}]" if provider == "commandcode" else ""
                return {
                    "success": True,
                    "message": f"Koneksi berhasil ke {provider}{fmt_label} ({model_id}) dalam {latency_ms} ms: '{reply or 'OK'}'",
                    "provider": provider,
                    "model_id": model_id,
                    "latency_ms": latency_ms,
                }

            err_snippet = resp.text[:300]
            return {
                "success": False,
                "message": f"HTTP {resp.status_code} dari {provider}: {err_snippet}",
                "provider": provider,
                "model_id": model_id,
                "latency_ms": latency_ms,
            }
    except Exception as exc:
        return {
            "success": False,
            "message": f"Gagal menghubungi {provider}: {exc}",
            "provider": provider,
            "model_id": model_id,
            "latency_ms": None,
        }
