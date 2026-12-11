"""Spot Portfolio & DCA Tracker API routes (Indodax Public Chart/Ticker + Manual CRUD + CSV Export)."""

from __future__ import annotations

import csv
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import io
import logging
import re
import time
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import StreamingResponse
import httpx
from sqlalchemy import asc, desc
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import SpotTransaction, utcnow
from ..schemas import (
    CandlePoint,
    SpotAssetSummary,
    SpotChartResponse,
    SpotSummaryResponse,
    SpotTransactionCreate,
    SpotTransactionOut,
    SpotTransactionUpdate,
)

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/spot", tags=["spot"])

INDODAX_HISTORY_URL = "https://indodax.com/tradingview/history_v2"
INDODAX_SUMMARIES_URL = "https://indodax.com/api/summaries"
INDODAX_PAIRS_URL = "https://indodax.com/api/pairs"

DEFAULT_POPULAR_PAIRS = [
    {"symbol": "BTCIDR", "base_asset": "BTC", "quote_asset": "IDR", "description": "Bitcoin / IDR"},
    {"symbol": "ETHIDR", "base_asset": "ETH", "quote_asset": "IDR", "description": "Ethereum / IDR"},
    {"symbol": "SOLIDR", "base_asset": "SOL", "quote_asset": "IDR", "description": "Solana / IDR"},
    {"symbol": "BNBIDR", "base_asset": "BNB", "quote_asset": "IDR", "description": "BNB / IDR"},
    {"symbol": "XRPIDR", "base_asset": "XRP", "quote_asset": "IDR", "description": "XRP / IDR"},
    {"symbol": "DOGEIDR", "base_asset": "DOGE", "quote_asset": "IDR", "description": "Dogecoin / IDR"},
    {"symbol": "ADAIDR", "base_asset": "ADA", "quote_asset": "IDR", "description": "Cardano / IDR"},
    {"symbol": "SUIIDR", "base_asset": "SUI", "quote_asset": "IDR", "description": "Sui / IDR"},
    {"symbol": "LINKIDR", "base_asset": "LINK", "quote_asset": "IDR", "description": "Chainlink / IDR"},
    {"symbol": "AVAXIDR", "base_asset": "AVAX", "quote_asset": "IDR", "description": "Avalanche / IDR"},
    {"symbol": "USDTIDR", "base_asset": "USDT", "quote_asset": "IDR", "description": "Tether / IDR"},
]

ALLOWED_RESOLUTIONS = {"1", "15", "30", "60", "240", "1D", "3D", "1W"}
RESOLUTION_LOOKBACK_DAYS = {
    "1": 2,
    "15": 14,
    "30": 30,
    "60": 60,
    "240": 180,
    "1D": 730,
    "3D": 1460,
    "1W": 2190,
}

# Lightweight in-memory caches
_PAIRS_CACHE: dict[str, Any] = {"items": None, "fetched_at": 0.0}
_SUMMARIES_CACHE: dict[str, Any] = {"prices": {}, "usdt_idr": None, "fetched_at": 0.0}
_CHART_CACHE: dict[tuple[str, str, int], tuple[float, list[dict[str, Any]]]] = {}


def normalize_spot_symbol(raw: str) -> tuple[str, str, str]:
    """Normalize input like 'BTC', 'BTC/IDR', 'btc_idr', 'BTCIDR' -> ('BTCIDR', 'BTC', 'IDR')."""
    cleaned = re.sub(r"[^A-Za-z0-9]", "", (raw or "").strip().upper())
    if not cleaned:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Symbol aset tidak valid.")
    if cleaned.endswith("IDR") and len(cleaned) > 3:
        base = cleaned[:-3]
        return f"{base}IDR", base, "IDR"
    if cleaned.endswith("USDT") and len(cleaned) > 4:
        base = cleaned[:-4]
        return f"{base}IDR", base, "IDR"
    return f"{cleaned}IDR", cleaned, "IDR"


def _to_naive_utc(dt: datetime) -> datetime:
    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


async def fetch_indodax_summaries(force: bool = False) -> tuple[dict[str, float], Optional[float]]:
    """Fetch all Indodax IDR pair last prices in 1 lightweight call (cached 15s)."""
    now = time.monotonic()
    if not force and _SUMMARIES_CACHE["prices"] and (now - float(_SUMMARIES_CACHE["fetched_at"])) < 15.0:
        return dict(_SUMMARIES_CACHE["prices"]), _SUMMARIES_CACHE["usdt_idr"]

    prices: dict[str, float] = {}
    usdt_idr: Optional[float] = _SUMMARIES_CACHE["usdt_idr"]
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(6.0)) as http:
            resp = await http.get(INDODAX_SUMMARIES_URL)
            if resp.status_code == 200:
                payload = resp.json()
                tickers = payload.get("tickers") if isinstance(payload, dict) else None
                if isinstance(tickers, dict):
                    for pair_key, tk in tickers.items():
                        if not isinstance(tk, dict):
                            continue
                        norm_sym = pair_key.replace("_", "").upper()
                        try:
                            last_px = float(tk.get("last") or 0.0)
                        except (TypeError, ValueError):
                            last_px = 0.0
                        if last_px > 0:
                            prices[norm_sym] = last_px
                    if "USDTIDR" in prices:
                        usdt_idr = prices["USDTIDR"]
    except Exception as exc:
        log.debug("Indodax summaries fetch failed: %s", exc)

    if prices:
        _SUMMARIES_CACHE["prices"] = prices
        _SUMMARIES_CACHE["usdt_idr"] = usdt_idr
        _SUMMARIES_CACHE["fetched_at"] = now
        return prices, usdt_idr

    return dict(_SUMMARIES_CACHE["prices"]), _SUMMARIES_CACHE["usdt_idr"]


async def fetch_indodax_ohlcv(
    chart_symbol: str,
    resolution: str = "1D",
    days: Optional[int] = None,
) -> list[CandlePoint]:
    """Fetch OHLCV candles from Indodax public TradingView history_v2 endpoint (cached 20s)."""
    res = resolution if resolution in ALLOWED_RESOLUTIONS else "1D"
    lookback = days if (days is not None and days > 0) else RESOLUTION_LOOKBACK_DAYS.get(res, 365)
    now_mono = time.monotonic()
    cache_key = (chart_symbol.upper(), res, int(lookback))
    cached = _CHART_CACHE.get(cache_key)
    if cached and (now_mono - cached[0]) < 20.0:
        return [CandlePoint(**c) for c in cached[1]]

    to_ts = int(time.time())
    from_ts = max(1388534400, to_ts - int(lookback) * 86400)

    candles: list[dict[str, Any]] = []
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(10.0)) as http:
            resp = await http.get(
                INDODAX_HISTORY_URL,
                params={
                    "symbol": chart_symbol.upper(),
                    "tf": res,
                    "from": from_ts,
                    "to": to_ts,
                },
            )
            if resp.status_code == 200:
                data = resp.json()
                if isinstance(data, list):
                    for row in data:
                        if not isinstance(row, dict):
                            continue
                        try:
                            t = int(row.get("Time") or row.get("time") or 0)
                            o = float(row.get("Open") if row.get("Open") is not None else row.get("open", 0))
                            h = float(row.get("High") if row.get("High") is not None else row.get("high", 0))
                            l = float(row.get("Low") if row.get("Low") is not None else row.get("low", 0))
                            c = float(row.get("Close") if row.get("Close") is not None else row.get("close", 0))
                            v = float(row.get("Volume") if row.get("Volume") is not None else row.get("volume", 0))
                        except (TypeError, ValueError):
                            continue
                        if t > 0 and o > 0 and h > 0 and l > 0 and c > 0:
                            candles.append(
                                {"time": t, "open": o, "high": h, "low": l, "close": c, "volume": max(0.0, v)}
                            )
    except Exception as exc:
        log.warning("Indodax OHLCV fetch failed for %s (%s): %s", chart_symbol, res, exc)

    # Deduplicate by timestamp & sort ascending for TradingView Lightweight Charts
    dedup: dict[int, dict[str, Any]] = {c["time"]: c for c in candles}
    ordered = [dedup[k] for k in sorted(dedup.keys())]
    if ordered:
        _CHART_CACHE[cache_key] = (now_mono, ordered)
    return [CandlePoint(**c) for c in ordered]


def compute_spot_asset_summaries(
    rows: list[SpotTransaction],
    live_prices: dict[str, float],
    usdt_idr_rate: Optional[float],
) -> SpotSummaryResponse:
    """Compute weighted-average buy price, cost basis, unrealized & realized PNL per asset."""
    by_symbol: dict[str, list[SpotTransaction]] = {}
    for tx in rows:
        by_symbol.setdefault(tx.symbol.upper(), []).append(tx)

    assets: list[SpotAssetSummary] = []
    grand_cost = 0.0
    grand_val = 0.0
    grand_realized = 0.0
    grand_fee = 0.0

    for sym, txs in sorted(by_symbol.items()):
        txs_sorted = sorted(txs, key=lambda x: (x.executed_at, x.id))
        base_asset = txs_sorted[0].base_asset
        quote_asset = txs_sorted[0].quote_asset or "IDR"

        held_qty = 0.0
        cost_basis = 0.0
        realized_pnl = 0.0
        total_bought = 0.0
        total_sold = 0.0
        total_fee = 0.0
        buy_cnt = 0
        sell_cnt = 0

        for tx in txs_sorted:
            qty = float(tx.quantity or 0.0)
            tot = float(tx.total_idr or 0.0)
            fee = float(tx.fee_idr or 0.0)
            side = str(tx.side or "BUY").upper()
            total_fee += fee

            if side == "BUY":
                held_qty += qty
                cost_basis += tot + fee
                total_bought += tot
                buy_cnt += 1
            else:
                avg_cost = (cost_basis / held_qty) if held_qty > 0 else 0.0
                sell_qty = min(qty, held_qty) if held_qty > 0 else 0.0
                cost_removed = avg_cost * sell_qty
                proceeds_net = tot - fee
                realized_pnl += proceeds_net - cost_removed
                held_qty = max(0.0, held_qty - qty)
                cost_basis = max(0.0, cost_basis - cost_removed)
                if held_qty <= 1e-12:
                    held_qty = 0.0
                    cost_basis = 0.0
                total_sold += tot
                sell_cnt += 1

        avg_buy_idr = (cost_basis / held_qty) if held_qty > 1e-12 else None
        avg_buy_usdt = (
            (avg_buy_idr / usdt_idr_rate)
            if (avg_buy_idr is not None and usdt_idr_rate and usdt_idr_rate > 0)
            else None
        )
        live_px = live_prices.get(sym)
        curr_val = (held_qty * live_px) if (held_qty > 1e-12 and live_px and live_px > 0) else 0.0
        upnl_idr = (curr_val - cost_basis) if (held_qty > 1e-12 and live_px and live_px > 0) else None
        upnl_pct = ((upnl_idr / cost_basis) * 100.0) if (upnl_idr is not None and cost_basis > 0) else None

        grand_cost += cost_basis
        grand_val += curr_val if (live_px and live_px > 0) else cost_basis
        grand_realized += realized_pnl
        grand_fee += total_fee

        assets.append(
            SpotAssetSummary(
                symbol=sym,
                base_asset=base_asset,
                quote_asset=quote_asset,
                buy_count=buy_cnt,
                sell_count=sell_cnt,
                held_quantity=round(held_qty, 10),
                cost_basis_idr=round(cost_basis, 2),
                avg_buy_price_idr=round(avg_buy_idr, 2) if avg_buy_idr is not None else None,
                avg_buy_price_usdt=round(avg_buy_usdt, 4) if avg_buy_usdt is not None else None,
                live_price_idr=round(live_px, 4) if live_px is not None else None,
                current_value_idr=round(curr_val, 2),
                unrealized_pnl_idr=round(upnl_idr, 2) if upnl_idr is not None else None,
                unrealized_pnl_pct=round(upnl_pct, 2) if upnl_pct is not None else None,
                realized_pnl_idr=round(realized_pnl, 2),
                total_bought_idr=round(total_bought, 2),
                total_sold_idr=round(total_sold, 2),
                total_fee_idr=round(total_fee, 2),
            )
        )

    # Sort assets: BTCIDR first, then largest current value / cost basis
    assets.sort(key=lambda a: (0 if a.symbol == "BTCIDR" else 1, -(a.current_value_idr or a.cost_basis_idr), a.symbol))

    total_upnl = grand_val - grand_cost
    total_upnl_pct = ((total_upnl / grand_cost) * 100.0) if grand_cost > 0 else None
    
    # Combined PNL = Unrealized PNL + Realized PNL - Total Fee
    combined_pnl = total_upnl + grand_realized - grand_fee
    combined_pnl_pct = ((combined_pnl / grand_cost) * 100.0) if grand_cost > 0 else None

    return SpotSummaryResponse(
        usdt_idr_rate=round(usdt_idr_rate, 2) if usdt_idr_rate else None,
        total_cost_basis_idr=round(grand_cost, 2),
        total_current_value_idr=round(grand_val, 2),
        total_unrealized_pnl_idr=round(total_upnl, 2),
        total_unrealized_pnl_pct=round(total_upnl_pct, 2) if total_upnl_pct is not None else None,
        total_realized_pnl_idr=round(grand_realized, 2),
        total_fee_idr=round(grand_fee, 2),
        combined_pnl_idr=round(combined_pnl, 2),
        combined_pnl_pct=round(combined_pnl_pct, 2) if combined_pnl_pct is not None else None,
        assets=assets,
    )


@router.get("/pairs")
async def list_indodax_idr_pairs():
    """Return list of Indodax IDR spot pairs (cached 1h, fallback to popular pairs)."""
    now = time.monotonic()
    if _PAIRS_CACHE["items"] and (now - float(_PAIRS_CACHE["fetched_at"])) < 3600.0:
        return {"items": _PAIRS_CACHE["items"], "cached": True}

    items: list[dict[str, str]] = []
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(6.0)) as http:
            resp = await http.get(INDODAX_PAIRS_URL)
            if resp.status_code == 200:
                data = resp.json()
                if isinstance(data, list):
                    for p in data:
                        if not isinstance(p, dict):
                            continue
                        if str(p.get("base_currency") or "").lower() != "idr":
                            continue
                        traded = str(p.get("traded_currency") or "").upper()
                        if not traded:
                            continue
                        items.append(
                            {
                                "symbol": f"{traded}IDR",
                                "base_asset": traded,
                                "quote_asset": "IDR",
                                "description": str(p.get("description") or f"{traded}/IDR"),
                            }
                        )
    except Exception as exc:
        log.debug("Indodax pairs fetch failed: %s", exc)

    if items:
        priority = {"BTCIDR": 0, "ETHIDR": 1, "SOLIDR": 2, "BNBIDR": 3, "XRPIDR": 4, "DOGEIDR": 5, "ADAIDR": 6, "USDTIDR": 7}
        items.sort(key=lambda x: (priority.get(x["symbol"], 999), x["symbol"]))
        _PAIRS_CACHE["items"] = items
        _PAIRS_CACHE["fetched_at"] = now
        return {"items": items, "cached": False}

    return {"items": DEFAULT_POPULAR_PAIRS, "cached": False}


@router.get("/transactions", response_model=list[SpotTransactionOut])
def list_spot_transactions(
    symbol: Optional[str] = Query(default=None),
    side: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
):
    """List manual Spot transactions (newest executed_at first)."""
    q = db.query(SpotTransaction)
    if symbol and symbol.strip() and symbol.strip().upper() != "ALL":
        norm_sym, _, _ = normalize_spot_symbol(symbol)
        q = q.filter(SpotTransaction.symbol == norm_sym)
    if side and side.strip().upper() in ("BUY", "SELL"):
        q = q.filter(SpotTransaction.side == side.strip().upper())
    rows = q.order_by(desc(SpotTransaction.executed_at), desc(SpotTransaction.id)).all()
    return [SpotTransactionOut.model_validate(r) for r in rows]


@router.post("/transactions", response_model=SpotTransactionOut, status_code=status.HTTP_201_CREATED)
def create_spot_transaction(
    payload: SpotTransactionCreate,
    request: Request,
    db: Session = Depends(get_db),
):
    """Create a manual Spot BUY/SELL transaction."""
    norm_sym, base_asset, quote_asset = normalize_spot_symbol(payload.symbol)
    price = float(payload.price_idr)
    qty = float(payload.quantity) if payload.quantity is not None else None
    total = float(payload.total_idr) if payload.total_idr is not None else None

    if qty is None and total is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Isi minimal salah satu: Nominal IDR (total_idr) atau Jumlah Koin (quantity).",
        )
    if qty is None and total is not None:
        qty = total / price
    elif total is None and qty is not None:
        total = qty * price

    if qty <= 0 or total <= 0:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Quantity dan Total IDR harus > 0.")

    user_id = getattr(request.state, "current_user_id", None)
    now = utcnow()
    tx = SpotTransaction(
        user_id=user_id,
        symbol=norm_sym,
        base_asset=base_asset,
        quote_asset=quote_asset,
        side=payload.side.upper(),
        executed_at=_to_naive_utc(payload.executed_at),
        price_idr=Decimal(f"{price:.4f}"),
        quantity=Decimal(f"{qty:.10f}"),
        total_idr=Decimal(f"{total:.2f}"),
        fee_idr=Decimal(f"{float(payload.fee_idr):.2f}"),
        exchange=(payload.exchange or "INDODAX").strip().upper()[:32],
        notes=(payload.notes or "").strip() or None,
        created_at=now,
        updated_at=now,
    )
    db.add(tx)
    db.commit()
    db.refresh(tx)
    return SpotTransactionOut.model_validate(tx)


@router.put("/transactions/{tx_id}", response_model=SpotTransactionOut)
def update_spot_transaction(
    tx_id: int,
    payload: SpotTransactionUpdate,
    db: Session = Depends(get_db),
):
    """Edit an existing Spot transaction."""
    tx = db.query(SpotTransaction).filter(SpotTransaction.id == tx_id).first()
    if not tx:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Transaksi spot tidak ditemukan.")

    if payload.symbol is not None:
        norm_sym, base_asset, quote_asset = normalize_spot_symbol(payload.symbol)
        tx.symbol = norm_sym
        tx.base_asset = base_asset
        tx.quote_asset = quote_asset
    if payload.side is not None:
        tx.side = payload.side.upper()
    if payload.executed_at is not None:
        tx.executed_at = _to_naive_utc(payload.executed_at)

    price = float(payload.price_idr) if payload.price_idr is not None else float(tx.price_idr)
    qty = float(payload.quantity) if payload.quantity is not None else float(tx.quantity)
    total = float(payload.total_idr) if payload.total_idr is not None else float(tx.total_idr)

    if payload.total_idr is not None and payload.quantity is None:
        qty = total / price
    elif payload.quantity is not None and payload.total_idr is None:
        total = qty * price
    elif payload.price_idr is not None and payload.quantity is None and payload.total_idr is None:
        total = qty * price

    tx.price_idr = Decimal(f"{price:.4f}")
    tx.quantity = Decimal(f"{qty:.10f}")
    tx.total_idr = Decimal(f"{total:.2f}")

    if payload.fee_idr is not None:
        tx.fee_idr = Decimal(f"{float(payload.fee_idr):.2f}")
    if payload.exchange is not None:
        tx.exchange = payload.exchange.strip().upper()[:32] or "INDODAX"
    if payload.notes is not None:
        tx.notes = payload.notes.strip() or None

    tx.updated_at = utcnow()
    db.commit()
    db.refresh(tx)
    return SpotTransactionOut.model_validate(tx)


@router.delete("/transactions/{tx_id}")
def delete_spot_transaction(tx_id: int, db: Session = Depends(get_db)):
    """Delete a Spot transaction."""
    tx = db.query(SpotTransaction).filter(SpotTransaction.id == tx_id).first()
    if not tx:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Transaksi spot tidak ditemukan.")
    db.delete(tx)
    db.commit()
    return {"ok": True, "deleted_id": tx_id}


@router.get("/summary", response_model=SpotSummaryResponse)
async def get_spot_summary(db: Session = Depends(get_db)):
    """Return weighted-average buy price, holdings, unrealized & realized PNL across all Spot assets."""
    rows = db.query(SpotTransaction).order_by(asc(SpotTransaction.executed_at), asc(SpotTransaction.id)).all()
    live_prices, usdt_idr = await fetch_indodax_summaries()
    return compute_spot_asset_summaries(rows, live_prices, usdt_idr)


@router.get("/chart", response_model=SpotChartResponse)
async def get_spot_chart(
    symbol: str = Query(default="BTCIDR"),
    resolution: str = Query(default="1D"),
    quote_mode: str = Query(default="IDR"),
    days: Optional[int] = Query(default=None, ge=1, le=3650),
    db: Session = Depends(get_db),
):
    """Fetch Indodax OHLCV chart for a Spot asset + user's buy/sell transactions and avg buy line."""
    norm_sym, base_asset, _ = normalize_spot_symbol(symbol)
    q_mode = (quote_mode or "IDR").strip().upper()
    chart_sym = f"{base_asset}USDT" if (q_mode == "USDT" and base_asset != "USDT") else norm_sym

    tx_rows = (
        db.query(SpotTransaction)
        .filter(SpotTransaction.symbol == norm_sym)
        .order_by(asc(SpotTransaction.executed_at), asc(SpotTransaction.id))
        .all()
    )

    candles = await fetch_indodax_ohlcv(chart_sym, resolution=resolution, days=days)
    live_prices, usdt_idr = await fetch_indodax_summaries()
    # Fallback: if Indodax has no direct *USDT OHLCV (or returned empty), derive USDT candles from *IDR / usdt_idr
    if q_mode == "USDT" and base_asset != "USDT" and not candles and usdt_idr and usdt_idr > 0:
        idr_candles = await fetch_indodax_ohlcv(norm_sym, resolution=resolution, days=days)
        if idr_candles:
            candles = [
                CandlePoint(
                    time=c.time,
                    open=round(c.open / usdt_idr, 8),
                    high=round(c.high / usdt_idr, 8),
                    low=round(c.low / usdt_idr, 8),
                    close=round(c.close / usdt_idr, 8),
                    volume=c.volume,
                )
                for c in idr_candles
            ]
    summary = compute_spot_asset_summaries(tx_rows, live_prices, usdt_idr)
    asset_sum = summary.assets[0] if summary.assets else None

    if q_mode == "USDT" and base_asset != "USDT":
        idr_live = live_prices.get(norm_sym)
        live_px = (
            live_prices.get(chart_sym)
            or (round(idr_live / usdt_idr, 8) if (idr_live and usdt_idr and usdt_idr > 0) else None)
            or (candles[-1].close if candles else None)
        )
        avg_buy = asset_sum.avg_buy_price_usdt if asset_sum else None
    else:
        live_px = live_prices.get(norm_sym) or (candles[-1].close if candles else None)
        avg_buy = asset_sum.avg_buy_price_idr if asset_sum else None

    return SpotChartResponse(
        symbol=norm_sym,
        chart_symbol=chart_sym,
        resolution=resolution if resolution in ALLOWED_RESOLUTIONS else "1D",
        candles=candles,
        live_price=live_px,
        avg_buy_price=avg_buy,
        transactions=[SpotTransactionOut.model_validate(r) for r in tx_rows],
    )


@router.get("/transactions/export.csv")
def export_spot_transactions_csv(
    symbol: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
):
    """Export Spot transactions as UTF-8 BOM CSV."""
    q = db.query(SpotTransaction)
    fname_suffix = "all"
    if symbol and symbol.strip() and symbol.strip().upper() != "ALL":
        norm_sym, _, _ = normalize_spot_symbol(symbol)
        q = q.filter(SpotTransaction.symbol == norm_sym)
        fname_suffix = norm_sym.lower()

    rows = q.order_by(desc(SpotTransaction.executed_at), desc(SpotTransaction.id)).all()

    buf = io.StringIO()
    buf.write("\ufeff")  # UTF-8 BOM for Excel
    writer = csv.writer(buf)
    writer.writerow(
        [
            "id",
            "executed_at_wib",
            "symbol",
            "base_asset",
            "side",
            "price_idr",
            "quantity",
            "total_idr",
            "fee_idr",
            "net_idr",
            "exchange",
            "notes",
        ]
    )
    for tx in rows:
        wib_dt = tx.executed_at + timedelta(hours=7)
        tot = float(tx.total_idr or 0.0)
        fee = float(tx.fee_idr or 0.0)
        net = (tot + fee) if str(tx.side).upper() == "BUY" else (tot - fee)
        writer.writerow(
            [
                tx.id,
                wib_dt.strftime("%Y-%m-%d %H:%M:%S"),
                tx.symbol,
                tx.base_asset,
                tx.side,
                f"{float(tx.price_idr):.4f}",
                f"{float(tx.quantity):.10f}",
                f"{tot:.2f}",
                f"{fee:.2f}",
                f"{net:.2f}",
                tx.exchange,
                tx.notes or "",
            ]
        )

    buf.seek(0)
    ts_str = (utcnow() + timedelta(hours=7)).strftime("%Y%m%d_%H%M")
    filename = f"spot_transactions_{fname_suffix}_{ts_str}.csv"
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
