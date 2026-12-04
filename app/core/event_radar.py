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
        self._last_poll_at: Optional[str] = None
        self._last_trigger_at: Optional[str] = None
        self._last_triggered_pairs: list[dict[str, Any]] = []
        self._last_btc_shock: Optional[dict[str, Any]] = None
        self._tracked_symbols: int = 0
        self._total_triggers_fired: int = 0
        self._last_error: Optional[str] = None

    def reset(self) -> None:
        """Clear in-memory history and cooldowns (useful for tests)."""
        self._history.clear()
        self._cooldowns.clear()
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

    def get_status(self, active: bool = False) -> dict[str, Any]:
        now_s = time.time()
        self._prune_cooldowns(now_s)
        return {
            "active": active,
            "last_poll_at": self._last_poll_at,
            "tracked_symbols": self._tracked_symbols,
            "last_trigger_at": self._last_trigger_at,
            "last_triggered_pairs": list(self._last_triggered_pairs),
            "last_btc_shock": self._last_btc_shock,
            "active_cooldowns": len(self._cooldowns),
            "total_triggers_fired": self._total_triggers_fired,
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
