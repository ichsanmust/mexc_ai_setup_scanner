"""Lightweight in-memory real-time telemetry hub for Live AI Office (/live).

Zero DB queries, zero LLM tokens, and near-zero CPU/RAM overhead:
- Keeps latest state of all 8 trading-floor agents + 60-event ring buffer in RAM.
- Broadcasts compact JSON events over existing `ws_manager` ONLY when browser clients are connected.
- Phase 6 Live-ready: `risk_broker` and global snapshot expose `execution_venue` (`PAPER` | `MEXC_LIVE`)
  and `reconciler` heartbeat hooks so Live MEXC trading updates the visual office seamlessly.
"""

from __future__ import annotations

from collections import deque
from datetime import datetime, timedelta, timezone
import threading
from typing import Any, Optional

from ..web.ws_manager import ws_manager

AGENT_DEFINITIONS: list[dict[str, str]] = [
    {
        "id": "btc_radar",
        "name": "BTC Radar",
        "role": "Market Mover & Intraday Reversal",
        "zone": "scanner",
    },
    {
        "id": "event_radar",
        "name": "Event Radar",
        "role": "24/7 Anomaly & 15m Queue",
        "zone": "scanner",
    },
    {
        "id": "autopilot",
        "name": "Autopilot Hunter",
        "role": "Stage 1/2 Pair Triage & Auto Scan",
        "zone": "scanner",
    },
    {
        "id": "analyzer",
        "name": "Setup Analyzer",
        "role": "Stage 3 Deep Chart AI",
        "zone": "scanner",
    },
    {
        "id": "entry_agent",
        "name": "Entry Gatekeeper",
        "role": "Portfolio & Macro Approval AI",
        "zone": "automation",
    },
    {
        "id": "risk_broker",
        "name": "Risk & Broker",
        "role": "HardRiskEngine + Paper / MEXC Live",
        "zone": "automation",
    },
    {
        "id": "position_manager_routine",
        "name": "PM Routine",
        "role": "15m Candle & PnL Milestone AI",
        "zone": "automation",
    },
    {
        "id": "position_manager_critical",
        "name": "PM Critical",
        "role": "BTC Shock / Invalidation / Manual AI",
        "zone": "automation",
    },
    {
        "id": "telegram_bot",
        "name": "Telegram Courier",
        "role": "Scanner Alerts & 2-Way Approvals",
        "zone": "automation",
    },
]


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def iso_in_seconds(seconds: float) -> str:
    dt = datetime.now(timezone.utc) + timedelta(seconds=max(0.0, float(seconds)))
    return dt.isoformat().replace("+00:00", "Z")


class AgentActivityHub:
    """Thread-safe in-memory state store + WebSocket broadcaster for all trading agents."""

    def __init__(self, max_events: int = 60) -> None:
        self._lock = threading.Lock()
        self._event_seq = 0
        self._events: deque[dict[str, Any]] = deque(maxlen=max_events)
        now_iso = _iso_now()
        self._agents: dict[str, dict[str, Any]] = {}
        for meta in AGENT_DEFINITIONS:
            self._agents[meta["id"]] = {
                "id": meta["id"],
                "name": meta["name"],
                "role": meta["role"],
                "zone": meta["zone"],
                "state": "IDLE",  # IDLE | WORKING | SUCCESS | WARNING | ALERT | LOCKED | OFF
                "task": "Standby",
                "detail": "",
                "symbol": "",
                "model": "",
                "next_run_at": None,
                "updated_at": now_iso,
                "meta": {},
            }

    def emit(
        self,
        agent_id: str,
        state: str,
        task: str,
        *,
        detail: str = "",
        symbol: str = "",
        model: str = "",
        next_run_at: Optional[str] = None,
        clear_next_run: bool = False,
        handoff_to: Optional[str] = None,
        handoff_from: Optional[str] = None,
        handoff_label: str = "",
        meta: Optional[dict[str, Any]] = None,
        log_event: bool = True,
    ) -> dict[str, Any]:
        """Update agent state in RAM and push lightweight event to connected WS clients."""
        st = str(state or "IDLE").strip().upper()
        now_iso = _iso_now()
        with self._lock:
            agent = self._agents.get(agent_id)
            if agent is None:
                agent = {
                    "id": agent_id,
                    "name": agent_id,
                    "role": "Background Worker",
                    "zone": "automation",
                    "state": "IDLE",
                    "task": "Standby",
                    "detail": "",
                    "symbol": "",
                    "model": "",
                    "next_run_at": None,
                    "updated_at": now_iso,
                    "meta": {},
                }
                self._agents[agent_id] = agent

            agent["state"] = st
            agent["task"] = str(task or "")[:120]
            agent["detail"] = str(detail or "")[:240]
            if symbol is not None:
                agent["symbol"] = str(symbol).strip().upper()[:32]
            if model:
                agent["model"] = str(model).strip()[:120]
            if clear_next_run:
                agent["next_run_at"] = None
            elif next_run_at is not None:
                agent["next_run_at"] = next_run_at
            if meta is not None:
                merged = dict(agent.get("meta") or {})
                merged.update(meta)
                agent["meta"] = merged
            agent["updated_at"] = now_iso
            agent_copy = dict(agent)

            event_obj: Optional[dict[str, Any]] = None
            if log_event:
                self._event_seq += 1
                event_obj = {
                    "seq": self._event_seq,
                    "at": now_iso,
                    "agent_id": agent_id,
                    "agent_name": agent["name"],
                    "state": st,
                    "task": agent["task"],
                    "detail": agent["detail"],
                    "symbol": agent["symbol"],
                    "model": agent["model"],
                    "handoff_to": handoff_to,
                    "handoff_label": str(handoff_label or "")[:60],
                }
                self._events.appendleft(event_obj)

        payload: dict[str, Any] = {
            "agent": agent_copy,
            "handoff": (
                {
                    "from": handoff_from or agent_id,
                    "to": handoff_to or agent_id,
                    "label": str(handoff_label or "")[:60],
                    "symbol": agent_copy["symbol"],
                    "state": st,
                }
                if (handoff_to or handoff_from)
                else None
            ),
            "event": event_obj,
        }
        try:
            ws_manager.broadcast_from_sync("agent_activity", payload)
        except Exception:
            pass
        return agent_copy

    def set_next_run(
        self,
        agent_id: str,
        next_run_at: Optional[str],
        *,
        meta: Optional[dict[str, Any]] = None,
        reset_to_idle: bool = False,
    ) -> None:
        """Quietly update an agent's next scheduled timestamp without spamming the event log."""
        now_dt = datetime.now(timezone.utc)
        with self._lock:
            agent = self._agents.get(agent_id)
            if agent is None:
                return
            agent["next_run_at"] = next_run_at
            should_reset = bool(reset_to_idle)
            if not should_reset and str(agent.get("state") or "").upper() == "SUCCESS":
                upd_str = str(agent.get("updated_at") or "")
                if upd_str:
                    try:
                        upd_dt = datetime.fromisoformat(upd_str.replace("Z", "+00:00"))
                        if (now_dt - upd_dt).total_seconds() >= 8.0:
                            should_reset = True
                    except Exception:
                        pass
            if should_reset:
                agent["state"] = "IDLE"
                agent["task"] = "Standby"
                agent["detail"] = ""
                agent["symbol"] = ""
                agent["updated_at"] = _iso_now()
            if meta:
                merged = dict(agent.get("meta") or {})
                merged.update(meta)
                agent["meta"] = merged
            agent_copy = dict(agent)
        try:
            ws_manager.broadcast_from_sync("agent_activity", {"agent": agent_copy, "handoff": None, "event": None})
        except Exception:
            pass

    def snapshot(self) -> dict[str, Any]:
        self._decay_stale_states()
        with self._lock:
            ordered = [dict(self._agents[m["id"]]) for m in AGENT_DEFINITIONS if m["id"] in self._agents]
            events = list(self._events)
        return {
            "server_time": _iso_now(),
            "agents": ordered,
            "recent_events": events,
        }

    # Transient states must not linger: otherwise every snapshot refresh re-plays a stale event as "new activity".
    _TRANSIENT_TTL_SECONDS = 10.0
    # Agents whose WORKING state can only last a short LLM call; a long-lived WORKING means the task ended/crashed.
    _SHORT_WORKING_AGENTS = {"entry_agent", "position_manager_routine", "position_manager_critical"}
    _SHORT_WORKING_TTL_SECONDS = 150.0

    def _decay_stale_states(self) -> None:
        now_dt = datetime.now(timezone.utc)
        with self._lock:
            for agent_id, agent in self._agents.items():
                st = str(agent.get("state") or "").upper()
                if st not in ("SUCCESS", "WARNING", "WORKING"):
                    continue
                meta = agent.get("meta") or {}
                if st == "WARNING" and (int(meta.get("pending_count") or 0) > 0 or int(meta.get("pending_approvals") or 0) > 0):
                    continue  # persistent warning (queued radar items / pending approvals)
                try:
                    upd_dt = datetime.fromisoformat(str(agent.get("updated_at") or "").replace("Z", "+00:00"))
                except Exception:
                    continue
                age = (now_dt - upd_dt).total_seconds()
                stale = False
                if st in ("SUCCESS", "WARNING") and age >= self._TRANSIENT_TTL_SECONDS:
                    stale = True
                elif st == "WORKING" and agent_id in self._SHORT_WORKING_AGENTS and age >= self._SHORT_WORKING_TTL_SECONDS:
                    stale = True
                if stale:
                    agent["state"] = "IDLE"
                    agent["task"] = "Standby"
                    agent["detail"] = ""
                    agent["symbol"] = ""


agent_hub = AgentActivityHub()


def emit_agent_event(
    agent_id: str,
    state: str,
    task: str,
    **kwargs: Any,
) -> dict[str, Any]:
    """Convenience wrapper around singleton `agent_hub.emit(...)`."""
    return agent_hub.emit(agent_id, state, task, **kwargs)
