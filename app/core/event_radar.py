"""Lightweight real-time Event Radar for AI_EVENT_DRIVEN scanning (0 LLM tokens while idle)."""

from collections import deque
from datetime import datetime, timezone
import logging
import time
from typing import Any, Optional

log = logging.getLogger(__name__)

# Rolling lookback window for anomaly comparison (60s..240s)
_MIN_LOOKBACK_S = 35.0
_MAX_LOOKBACK_S = 240.0
_MAX_HISTORY_SAMPLES = 20


class EventRadar:
    """Tracks short-term price/OI/range anomalies across liquid MEXC USDT contracts."""

    def __init__(self) -> None:
        # symbol -> deque of (ts_epoch, last_price, hold_vol, amount24)
        self._history: dict[str, deque[tuple[float, float, float, float]]] = {}
        # symbol -> cooldown expiry timestamp (epoch seconds)
        self._cooldowns: dict[str, float] = {}
        # symbol -> queued anomaly item waiting for LTF candle close confirmation
        self._pending_queue: dict[str, dict[str, Any]] = {}
        self._pending_btc_shock: Optional[dict[str, Any]] = None
        self._pending_total_contracts: int = 0
        self._active_candle_step_s: int = 900
        self._active_candle_label: str = "Min15"
        self._last_poll_at: Optional[str] = None
        self._last_trigger_at: Optional[str] = None
        self._last_triggered_pairs: list[dict[str, Any]] = []
        self._last_btc_shock: Optional[dict[str, Any]] = None
        self._tracked_symbols: int = 0
        self._total_triggers_fired: int = 0
        self._last_error: Optional[str] = None

    def reset(self) -> None:
        """Clear in-memory history, pending queue, and cooldowns (useful for tests)."""
        self._history.clear()
        self._cooldowns.clear()
        self._pending_queue.clear()
        self._pending_btc_shock = None
        self._pending_total_contracts = 0
        self._last_poll_at = None
        self._last_trigger_at = None
        self._last_triggered_pairs = []
        self._last_btc_shock = None
        self._tracked_symbols = 0
        self._total_triggers_fired = 0
        self._last_error = None

    def set_error(self, err: Optional[str]) -> None:
        self._last_error = err[:300] if err else None

    def _prune_cooldowns(self, now_s: float) -> None:
        expired = [sym for sym, exp in self._cooldowns.items() if exp <= now_s]
        for sym in expired:
            del self._cooldowns[sym]

    def record_triggered(
        self,
        triggered_items: list[dict[str, Any]],
        cooldown_minutes: int,
        now_s: Optional[float] = None,
    ) -> None:
        """Record cooldowns and update telemetry after firing an event-driven scan."""
        ts = float(now_s if now_s is not None else time.time())
        cd_sec = max(60.0, float(cooldown_minutes) * 60.0)
        for item in triggered_items:
            sym = str(item.get("symbol") or "").strip().upper()
            if sym:
                self._cooldowns[sym] = ts + cd_sec
        self._last_trigger_at = datetime.now(timezone.utc).isoformat()
        self._last_triggered_pairs = [
            {
                "symbol": item["symbol"],
                "score": item.get("anomaly_score"),
                "triggers": item.get("triggers") or [],
            }
            for item in triggered_items[:10]
        ]
        self._total_triggers_fired += 1

    def mark_scanned_elsewhere(
        self,
        symbols: list[str],
        cooldown_minutes: int,
        now_s: Optional[float] = None,
    ) -> int:
        """Drop pending pairs already analyzed by another scan (e.g. AI Autopilot) and cool them down.

        Unlike clearing the whole queue, anomalies on pairs the other scan did NOT analyze stay queued.
        Returns the number of pending entries removed.
        """
        ts = float(now_s if now_s is not None else time.time())
        cd_sec = max(60.0, float(cooldown_minutes) * 60.0)
        removed = 0
        for raw in symbols:
            sym = str(raw or "").strip().upper()
            if not sym:
                continue
            if self._pending_queue.pop(sym, None) is not None:
                removed += 1
            self._cooldowns[sym] = max(self._cooldowns.get(sym, 0.0), ts + cd_sec)
        if not self._pending_queue:
            self._pending_btc_shock = None
        return removed

    def enqueue_pending(
        self,
        triggered_items: list[dict[str, Any]],
        *,
        step_seconds: int = 900,
        interval_label: str = "Min15",
        btc_shock: Optional[dict[str, Any]] = None,
        total_contracts: int = 0,
        now_s: Optional[float] = None,
    ) -> int:
        """Queue anomaly-triggered pairs to be scanned right after the current LTF candle closes."""
        ts = float(now_s if now_s is not None else time.time())
        step = max(60, int(step_seconds))
        self._active_candle_step_s = step
        self._active_candle_label = interval_label or "Min15"
        if total_contracts > 0:
            self._pending_total_contracts = int(total_contracts)
        if btc_shock is not None:
            self._pending_btc_shock = btc_shock

        # Next candle close timestamp (+5s grace so MEXC kline API finalizes the closed bar)
        candle_close_ts = ((int(ts) // step) + 1) * step
        flush_after_ts = float(candle_close_ts + 5)

        for item in triggered_items:
            sym = str(item.get("symbol") or "").strip().upper()
            if not sym:
                continue
            existing = self._pending_queue.get(sym)
            if existing is None:
                queued = dict(item)
                queued["triggers"] = list(item.get("triggers") or [])
                queued["queued_at"] = ts
                queued["flush_after_ts"] = flush_after_ts
                self._pending_queue[sym] = queued
            else:
                # Merge triggers, keep highest anomaly score and latest ticker
                merged_triggers = list(existing.get("triggers") or [])
                for trig in item.get("triggers") or []:
                    if trig not in merged_triggers:
                        merged_triggers.append(trig)
                existing["triggers"] = merged_triggers[:6]
                existing["anomaly_score"] = max(
                    float(existing.get("anomaly_score") or 0.0),
                    float(item.get("anomaly_score") or 0.0),
                )
                existing["auto_score"] = min(100.0, round(existing["anomaly_score"], 2))
                if item.get("ticker"):
                    existing["ticker"] = item["ticker"]
                if item.get("oi_chg_pct") is not None:
                    existing["oi_chg_pct"] = item["oi_chg_pct"]
                if item.get("price_chg_pct") is not None:
                    existing["price_chg_pct"] = item["price_chg_pct"]
        return len(self._pending_queue)

    def pop_ready_for_close(
        self,
        *,
        max_pairs: int = 5,
        latest_tickers: Optional[dict[str, dict[str, Any]]] = None,
        now_s: Optional[float] = None,
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """Pop queued pairs whose LTF candle has closed (+5s grace), sorted by anomaly_score."""
        ts = float(now_s if now_s is not None else time.time())
        if not self._pending_queue:
            return [], {}

        ready_syms = [
            sym
            for sym, item in self._pending_queue.items()
            if ts >= float(item.get("flush_after_ts") or 0.0)
        ]
        if not ready_syms:
            return [], {}

        ready_items: list[dict[str, Any]] = []
        for sym in ready_syms:
            item = self._pending_queue.pop(sym)
            if latest_tickers and sym in latest_tickers:
                item["ticker"] = latest_tickers[sym]
            ready_items.append(item)

        ready_items.sort(
            key=lambda x: (float(x.get("anomaly_score") or 0.0), float(x.get("amount24") or 0.0)),
            reverse=True,
        )
        meta = {
            "total_contracts": self._pending_total_contracts,
            "btc_shock": self._pending_btc_shock,
            "candle_interval": self._active_candle_label,
        }
        if not self._pending_queue:
            self._pending_btc_shock = None
        limit = max(1, min(15, int(max_pairs)))
        return ready_items[:limit], meta

    def get_status(self, active: bool = False) -> dict[str, Any]:
        now_s = time.time()
        self._prune_cooldowns(now_s)
        next_close_iso: Optional[str] = None
        if self._pending_queue:
            earliest = min(float(v.get("flush_after_ts") or now_s) for v in self._pending_queue.values())
            next_close_iso = datetime.fromtimestamp(earliest, tz=timezone.utc).isoformat()
        return {
            "active": active,
            "last_poll_at": self._last_poll_at,
            "tracked_symbols": self._tracked_symbols,
            "last_trigger_at": self._last_trigger_at,
            "last_triggered_pairs": list(self._last_triggered_pairs),
            "last_btc_shock": self._last_btc_shock,
            "active_cooldowns": len(self._cooldowns),
            "total_triggers_fired": self._total_triggers_fired,
            "pending_count": len(self._pending_queue),
            "pending_symbols": list(self._pending_queue.keys())[:10],
            "candle_interval": self._active_candle_label,
            "next_close_at": next_close_iso,
            "last_error": self._last_error,
        }

    def _find_baseline(
        self,
        samples: deque[tuple[float, float, float, float]],
        now_s: float,
    ) -> Optional[tuple[float, float, float, float]]:
        """Pick the oldest sample within [_MIN_LOOKBACK_S, _MAX_LOOKBACK_S] before now_s."""
        best: Optional[tuple[float, float, float, float]] = None
        for sample in samples:
            age = now_s - sample[0]
            if _MIN_LOOKBACK_S <= age <= _MAX_LOOKBACK_S:
                best = sample
                break
        if best is None and len(samples) >= 2:
            # Fallback to oldest available sample if radar recently started (>= 15s elapsed)
            oldest = samples[0]
            if 15.0 <= (now_s - oldest[0]) <= _MAX_LOOKBACK_S:
                best = oldest
        return best

    def evaluate_tickers(
        self,
        contracts: list[dict[str, Any]],
        tickers: dict[str, dict[str, Any]],
        rt_cfg: dict[str, Any],
        *,
        now_s: Optional[float] = None,
        ignore_cooldown: bool = False,
    ) -> dict[str, Any]:
        """Ingest latest tickers and return anomaly-triggered pairs ready for AI scan."""
        ts = float(now_s if now_s is not None else time.time())
        self._prune_cooldowns(ts)
        self._last_poll_at = datetime.now(timezone.utc).isoformat()
        self._last_error = None

        min_vol = float(rt_cfg.get("auto_pair_min_volume", 2_000_000.0))
        price_burst_thr = float(rt_cfg.get("event_price_burst_pct", 1.2))
        oi_spike_thr = float(rt_cfg.get("event_oi_spike_pct", 1.5))
        btc_shock_thr = float(rt_cfg.get("event_btc_shock_pct", 0.8))
        max_pairs = max(1, min(15, int(rt_cfg.get("event_max_pairs_per_trigger", 5))))

        # 1. Check BTC_USDT shock first
        btc_shock: Optional[dict[str, Any]] = None
        btc_ticker = tickers.get("BTC_USDT")
        if btc_ticker:
            btc_price = float(btc_ticker.get("lastPrice") or 0.0)
            btc_oi = float(btc_ticker.get("holdVol") or 0.0)
            btc_amt = float(btc_ticker.get("amount24") or 0.0)
            if btc_price > 0:
                btc_hist = self._history.setdefault("BTC_USDT", deque(maxlen=_MAX_HISTORY_SAMPLES))
                btc_base = self._find_baseline(btc_hist, ts)
                btc_hist.append((ts, btc_price, btc_oi, btc_amt))
                if btc_base is not None and btc_base[1] > 0:
                    btc_chg = (btc_price - btc_base[1]) / btc_base[1] * 100.0
                    if abs(btc_chg) >= btc_shock_thr:
                        btc_shock = {
                            "pct": round(btc_chg, 2),
                            "direction": "UP" if btc_chg > 0 else "DOWN",
                            "window_s": round(ts - btc_base[0], 0),
                        }
        self._last_btc_shock = btc_shock

        # 2. Evaluate all active liquid crypto contracts
        tracked = 0
        triggered: list[dict[str, Any]] = []
        for contract in contracts:
            sym = str(contract.get("symbol") or "").strip().upper()
            if not sym or sym not in tickers:
                continue
            ticker = tickers[sym]
            last_price = float(ticker.get("lastPrice") or 0.0)
            amount_24 = float(ticker.get("amount24") or 0.0)
            if last_price <= 0 or amount_24 < min_vol:
                continue
            bid1 = float(ticker.get("bid1") or 0.0)
            ask1 = float(ticker.get("ask1") or 0.0)
            if bid1 > 0 and ask1 > 0:
                spread_pct = (ask1 - bid1) / last_price * 100.0
                if spread_pct > 0.35:
                    continue

            tracked += 1
            hold_vol = float(ticker.get("holdVol") or 0.0)

            # BTC_USDT was already appended above; read baseline before latest sample
            if sym == "BTC_USDT":
                hist = self._history.get("BTC_USDT")
                base = self._find_baseline(deque(list(hist)[:-1]), ts) if hist and len(hist) >= 2 else None
            else:
                hist = self._history.setdefault(sym, deque(maxlen=_MAX_HISTORY_SAMPLES))
                base = self._find_baseline(hist, ts)
                hist.append((ts, last_price, hold_vol, amount_24))

            if base is None or base[1] <= 0:
                continue

            if not ignore_cooldown and sym in self._cooldowns:
                continue

            price_chg_pct = (last_price - base[1]) / base[1] * 100.0
            oi_chg_pct = ((hold_vol - base[2]) / base[2] * 100.0) if (base[2] > 0 and hold_vol > 0) else 0.0

            high_24 = float(ticker.get("high24Price") or 0.0)
            low_24 = float(ticker.get("lower24Price") or 0.0)
            span_24 = high_24 - low_24
            pos_24 = ((last_price - low_24) / span_24 * 100.0) if span_24 > 0 else 50.0

            triggers: list[str] = []
            score = 0.0

            if abs(price_chg_pct) >= price_burst_thr:
                triggers.append(f"price_burst:{price_chg_pct:+.2f}%")
                score += 45.0 + min(30.0, (abs(price_chg_pct) - price_burst_thr) * 10.0)

            if oi_chg_pct >= oi_spike_thr:
                triggers.append(f"oi_spike:+{oi_chg_pct:.2f}%")
                score += 35.0 + min(25.0, (oi_chg_pct - oi_spike_thr) * 8.0)

            if pos_24 >= 97.0 and price_chg_pct >= price_burst_thr * 0.55:
                triggers.append("break_24h_high")
                score += 25.0
            elif pos_24 <= 3.0 and price_chg_pct <= -price_burst_thr * 0.55:
                triggers.append("break_24h_low")
                score += 25.0

            if btc_shock is not None and sym != "BTC_USDT" and abs(price_chg_pct) >= max(0.5, btc_shock_thr * 0.75):
                triggers.append(f"btc_shock:{btc_shock['pct']:+.2f}%")
                score += 25.0

            if not triggers:
                continue

            triggered.append(
                {
                    "symbol": sym,
                    "contract": contract,
                    "ticker": ticker,
                    "amount24": amount_24,
                    "auto_score": min(100.0, round(score, 2)),
                    "anomaly_score": round(score, 2),
                    "triggers": triggers,
                    "price_chg_pct": round(price_chg_pct, 2),
                    "oi_chg_pct": round(oi_chg_pct, 2),
                }
            )

        self._tracked_symbols = tracked
        triggered.sort(key=lambda x: (x["anomaly_score"], x["amount24"]), reverse=True)
        return {
            "total_contracts": len(contracts),
            "tracked_symbols": tracked,
            "btc_shock": btc_shock,
            "triggered": triggered[:max_pairs],
        }


event_radar = EventRadar()
