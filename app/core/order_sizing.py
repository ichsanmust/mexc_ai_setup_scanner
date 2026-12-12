"""Deterministic position sizing, contract step rounding, and slippage guard for MEXC Futures."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP
from typing import Any

# Conservative fallback fee rates if contract detail omits them
DEFAULT_MAKER_FEE_RATE = 0.0001  # 0.01%
DEFAULT_TAKER_FEE_RATE = 0.0004  # 0.04%
DEFAULT_MAINTENANCE_MARGIN_RATE = 0.004  # 0.4% fallback MMR
DEFAULT_MAX_SLIPPAGE_PCT = 0.5
DEFAULT_MIN_EFFECTIVE_RR = 1.2
# Paper shadow fallback MMR when the contract is not in the cache: 0.02 is the most common (and highest typical)
# MEXC USDT-M maintenance margin rate, so the clamp errs on the safe side.
PAPER_FALLBACK_MMR = 0.02
LIQ_SAFETY_CUSHION = 0.002  # 0.2% beyond SL, same cushion as the Liquidation Guard below

# Per-symbol contract risk params (maintenanceMarginRate / maxLeverage) remembered from public /contract/detail.
_CONTRACT_RISK_CACHE: dict[str, dict[str, float]] = {}


def remember_contract_risk(contracts: list[dict[str, Any]]) -> int:
    """Cache maintenanceMarginRate & maxLeverage per symbol from a /contract/detail list (no network here)."""
    n = 0
    for c in contracts or []:
        sym = str(c.get("symbol") or "").strip().upper()
        if not sym:
            continue
        entry: dict[str, float] = {}
        try:
            if c.get("maintenanceMarginRate") is not None:
                entry["mmr"] = float(c["maintenanceMarginRate"])
            if c.get("maxLeverage") is not None:
                entry["max_leverage"] = float(c["maxLeverage"])
        except (TypeError, ValueError):
            continue
        if entry:
            _CONTRACT_RISK_CACHE[sym] = entry
            n += 1
    return n


def get_contract_risk(symbol: str) -> dict[str, float]:
    return dict(_CONTRACT_RISK_CACHE.get(str(symbol or "").strip().upper(), {}))


def clear_contract_risk_cache() -> None:
    _CONTRACT_RISK_CACHE.clear()


def max_safe_isolated_leverage(
    entry_price: float,
    stop_loss: float,
    *,
    mmr: float = PAPER_FALLBACK_MMR,
    cushion: float = LIQ_SAFETY_CUSHION,
    max_leverage: float | None = None,
) -> int:
    """Highest isolated leverage whose liquidation price stays beyond the SL (plus cushion). >= 1."""
    if entry_price <= 0 or stop_loss <= 0:
        return 1
    sl_pct = abs(float(entry_price) - float(stop_loss)) / float(entry_price)
    denom = sl_pct + max(0.0, float(mmr)) + max(0.0, float(cushion))
    lev = int(1.0 / denom) if denom > 0 else 1
    if max_leverage is not None and max_leverage > 0:
        lev = min(lev, int(max_leverage))
    return max(1, lev)


def effective_paper_leverage(configured: int | None, symbol: str, entry_price: float, stop_loss: float) -> int:
    """Paper leverage = min(configured, contract max, liquidation-safe leverage), like the planned live clamp."""
    conf = max(1, min(100, int(configured or 5)))
    risk = get_contract_risk(symbol)
    safe = max_safe_isolated_leverage(
        entry_price,
        stop_loss,
        mmr=risk.get("mmr", PAPER_FALLBACK_MMR),
        max_leverage=risk.get("max_leverage"),
    )
    return max(1, min(conf, safe))


def round_price_to_step(price: float, price_unit: float) -> float:
    """Round a price to the nearest valid MEXC contract priceUnit using Decimal."""
    d_price = Decimal(str(price))
    d_step = Decimal(str(price_unit))
    if d_step <= 0:
        return float(d_price)
    units = (d_price / d_step).to_integral_value(rounding=ROUND_HALF_UP)
    return float(units * d_step)


def floor_vol_to_step(vol: float, vol_unit: float) -> float:
    """Floor contract volume to a valid MEXC contract volUnit (never rounds up risk)."""
    d_vol = Decimal(str(max(vol, 0.0)))
    d_step = Decimal(str(vol_unit))
    if d_step <= 0:
        return float(d_vol)
    units = (d_vol / d_step).to_integral_value(rounding=ROUND_DOWN)
    return float(units * d_step)


def compute_tp50_price(
    entry_price: float,
    take_profit: float,
    price_unit: float,
    tp_pct: float = 50.0,
) -> float:
    """Compute rounded price for the partial TP milestone (default 50% of Entry -> TP)."""
    ratio = max(0.05, min(0.95, float(tp_pct) / 100.0))
    raw_px = entry_price + (take_profit - entry_price) * ratio
    return round_price_to_step(raw_px, price_unit)


def compute_bep_price_with_buffer(
    decision: str,
    entry_price: float,
    price_unit: float,
    fee_buffer_pct: float = 0.1,
) -> float:
    """Compute Break-Even SL price including a small fee buffer (+0.1% LONG / -0.1% SHORT)."""
    buf = max(0.0, float(fee_buffer_pct)) / 100.0
    is_long = decision.strip().upper() != "SHORT"
    raw_bep = entry_price * (1.0 + buf) if is_long else entry_price * (1.0 - buf)
    return round_price_to_step(raw_bep, price_unit)


def compute_partial_close_vol(
    total_vol: float,
    vol_unit: float,
    min_vol: float,
    close_fraction: float = 0.5,
) -> float:
    """Compute half-position contract volume for partial TP; returns 0.0 if total_vol cannot be split."""
    half = floor_vol_to_step(total_vol * close_fraction, vol_unit)
    if half < min_vol or half >= total_vol:
        return 0.0
    return half


@dataclass
class OrderPreviewResult:
    """Computed order sizing, precision-rounded levels, fees, and guard validations."""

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
    estimated_liq_price: float | None = None
    liq_before_sl: bool = False
    suggested_safe_leverage: int | None = None

    available_balance_usdt: float | None = None
    existing_positions_count: int = 0
    can_execute: bool = False
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def resolve_order_type(
    requested_order_type: str,
    setup_status: str,
    decision: str,
    planned_entry: float,
    last_price: float,
) -> str:
    """Resolve AUTO order type into LIMIT or MARKET based on setup status and live price."""
    req = (requested_order_type or "AUTO").strip().upper()
    if req in ("LIMIT", "MARKET"):
        return req

    st = (setup_status or "OPEN").strip().upper()
    if st == "ENTRY_HIT":
        return "MARKET"
    if st == "EXTENDED":
        # If price already reached/crossed entry zone, default to MARKET; otherwise LIMIT
        if decision == "SHORT":
            return "MARKET" if last_price >= planned_entry else "LIMIT"
        return "MARKET" if last_price <= planned_entry else "LIMIT"
    return "LIMIT"


def compute_order_preview(
    *,
    symbol: str,
    decision: str,
    setup_status: str,
    setup_entry_price: float,
    setup_stop_loss: float,
    setup_take_profit: float,
    last_price: float,
    contract_detail: dict[str, Any],
    sizing_mode: str,
    amount_usdt: float,
    leverage: int,
    open_type: str = "ISOLATED",
    order_type: str = "AUTO",
    atr14_ltf: float | None = None,
    available_balance_usdt: float | None = None,
    existing_positions: list[dict[str, Any]] | None = None,
    max_risk_usdt: float = 25.0,
    max_margin_usdt: float = 100.0,
    max_leverage_cap: int = 20,
    max_slippage_pct: float = DEFAULT_MAX_SLIPPAGE_PCT,
    min_effective_rr: float = DEFAULT_MIN_EFFECTIVE_RR,
) -> OrderPreviewResult:
    """Compute contract volume, rounded levels, estimated PnL/fees, and risk/slippage guards."""
    errors: list[str] = []
    warnings: list[str] = []

    sym = symbol.strip().upper()
    side = decision.strip().upper()
    mode = sizing_mode.strip().upper()
    margin_mode = open_type.strip().upper()

    contract_size = float(contract_detail.get("contractSize") or 1.0)
    price_unit = float(contract_detail.get("priceUnit") or 0.0001)
    vol_unit = float(contract_detail.get("volUnit") or 1.0)
    min_vol = float(contract_detail.get("minVol") or 1.0)
    max_vol = float(contract_detail.get("maxVol") or 1_000_000.0)
    contract_max_lev = int(contract_detail.get("maxLeverage") or 125)
    maker_fee_rate = float(contract_detail.get("makerFeeRate") or DEFAULT_MAKER_FEE_RATE)
    taker_fee_rate = float(contract_detail.get("takerFeeRate") or DEFAULT_TAKER_FEE_RATE)
    mmr = float(contract_detail.get("maintenanceMarginRate") or DEFAULT_MAINTENANCE_MARGIN_RATE)
    if mmr <= 0 or mmr >= 0.5:
        mmr = DEFAULT_MAINTENANCE_MARGIN_RATE

    if last_price <= 0:
        errors.append("Harga live MEXC (lastPrice) tidak valid.")
    if amount_usdt <= 0:
        errors.append("Nominal Risk/Margin USDT harus lebih besar dari 0.")

    resolved_type = resolve_order_type(order_type, setup_status, side, setup_entry_price, last_price)

    raw_exec_entry = setup_entry_price if resolved_type == "LIMIT" else last_price
    exec_entry = round_price_to_step(raw_exec_entry, price_unit)
    sl_rounded = round_price_to_step(setup_stop_loss, price_unit)
    tp_rounded = round_price_to_step(setup_take_profit, price_unit)

    # Leverage validation
    effective_max_lev = min(int(max_leverage_cap), contract_max_lev)
    if leverage < 1:
        errors.append("Leverage minimal 1x.")
    elif leverage > contract_max_lev:
        errors.append(f"Leverage {leverage}x melebihi batas maksimal kontrak {sym} ({contract_max_lev}x).")
    elif leverage > max_leverage_cap:
        errors.append(f"Leverage {leverage}x melebihi batas aman MEXC_MAX_LEVERAGE ({max_leverage_cap}x).")

    # Price geometry validation
    if side == "LONG":
        if not (sl_rounded < exec_entry < tp_rounded):
            errors.append(
                f"Level harga LONG tidak valid (harus SL < Entry < TP): "
                f"SL={sl_rounded:g}, Entry={exec_entry:g}, TP={tp_rounded:g}."
            )
        if resolved_type == "LIMIT" and last_price > 0:
            if last_price <= sl_rounded:
                errors.append(f"Harga saat ini ({last_price:g}) sudah melewati Stop Loss ({sl_rounded:g}).")
            elif exec_entry > last_price:
                warnings.append(
                    f"Limit LONG ({exec_entry:g}) lebih tinggi dari harga pasar ({last_price:g}); "
                    "order bisa langsung tereksekusi seperti Market."
                )
    elif side == "SHORT":
        if not (tp_rounded < exec_entry < sl_rounded):
            errors.append(
                f"Level harga SHORT tidak valid (harus TP < Entry < SL): "
                f"TP={tp_rounded:g}, Entry={exec_entry:g}, SL={sl_rounded:g}."
            )
        if resolved_type == "LIMIT" and last_price > 0:
            if last_price >= sl_rounded:
                errors.append(f"Harga saat ini ({last_price:g}) sudah melewati Stop Loss ({sl_rounded:g}).")
            elif exec_entry < last_price:
                warnings.append(
                    f"Limit SHORT ({exec_entry:g}) lebih rendah dari harga pasar ({last_price:g}); "
                    "order bisa langsung tereksekusi seperti Market."
                )
    else:
        errors.append(f"Arah setup tidak valid untuk order: {side}.")

    # Slippage calculation & guard
    slippage_pct = (
        abs(last_price - setup_entry_price) / setup_entry_price * 100.0
        if setup_entry_price > 0 and last_price > 0
        else 0.0
    )
    if resolved_type == "MARKET":
        if slippage_pct > max_slippage_pct:
            errors.append(
                f"Slippage Guard: harga saat ini menyimpang {slippage_pct:.2f}% dari Entry rencana "
                f"(batas maks {max_slippage_pct:.2f}%)."
            )
        if atr14_ltf and atr14_ltf > 0 and abs(last_price - setup_entry_price) > 0.5 * atr14_ltf:
            errors.append(
                f"Slippage Guard: deviasi harga ({abs(last_price - setup_entry_price):g}) "
                f"melebihi 0.5x ATR14 LTF ({0.5 * atr14_ltf:g})."
            )

    # Existing open positions warning
    existing_count = len(existing_positions or [])
    if existing_count > 0:
        warnings.append(
            f"Terdeteksi {existing_count} posisi terbuka pada {sym} di akun MEXC. "
            "Pastikan tidak bertabrakan dengan posisi eksisting."
        )

    # Position sizing calculation
    sl_dist = abs(exec_entry - sl_rounded)
    tp_dist = abs(tp_rounded - exec_entry)
    vol = 0.0
    qty_coin = 0.0
    notional_usdt = 0.0
    est_margin = 0.0
    est_fee = 0.0
    est_loss = 0.0
    est_profit = 0.0
    eff_rr = 0.0

    if sl_dist > 0 and exec_entry > 0 and contract_size > 0 and amount_usdt > 0 and leverage >= 1:
        if mode == "RISK_USDT":
            raw_qty_coin = amount_usdt / sl_dist
        elif mode == "MARGIN_USDT":
            raw_qty_coin = (amount_usdt * leverage) / exec_entry
        else:
            errors.append(f"Mode sizing tidak dikenali: {mode}. Gunakan RISK_USDT atau MARGIN_USDT.")
            raw_qty_coin = 0.0

        vol = floor_vol_to_step(raw_qty_coin / contract_size, vol_unit)
        if vol < min_vol:
            min_notional = min_vol * contract_size * exec_entry
            min_risk = min_vol * contract_size * sl_dist
            errors.append(
                f"Ukuran kontrak terhitung ({vol:g}) di bawah batas minimum {sym} ({min_vol:g} kontrak, "
                f"min notional ≈ ${min_notional:.2f}, min risk SL ≈ ${min_risk:.2f})."
            )
        elif vol > max_vol:
            errors.append(f"Ukuran kontrak ({vol:g}) melebihi batas maksimal {sym} ({max_vol:g}).")

        qty_coin = vol * contract_size
        notional_usdt = qty_coin * exec_entry
        est_margin = notional_usdt / leverage if leverage > 0 else 0.0

        entry_fee = maker_fee_rate if resolved_type == "LIMIT" else taker_fee_rate
        exit_fee = taker_fee_rate
        est_fee = notional_usdt * (entry_fee + exit_fee)

        raw_loss = qty_coin * sl_dist
        raw_profit = qty_coin * tp_dist
        est_loss = raw_loss + est_fee
        est_profit = max(0.0, raw_profit - est_fee)
        eff_rr = (est_profit / est_loss) if est_loss > 0 else 0.0

        if vol >= min_vol and eff_rr < min_effective_rr:
            errors.append(
                f"R:R aktual setelah fee ({eff_rr:.2f}) turun di bawah batas minimal ({min_effective_rr:.2f})."
            )

        # Hard safety caps
        if raw_loss > max_risk_usdt * 1.005:
            errors.append(
                f"Estimasi risiko SL (${raw_loss:.2f}) melebihi batas aman MEXC_MAX_RISK_USDT (${max_risk_usdt:g})."
            )
        if est_margin > max_margin_usdt * 1.005:
            errors.append(
                f"Estimasi margin (${est_margin:.2f}) melebihi batas aman MEXC_MAX_MARGIN_USDT (${max_margin_usdt:g})."
            )

        # Balance check
        if available_balance_usdt is not None:
            needed = est_margin + est_fee
            if needed > available_balance_usdt:
                errors.append(
                    f"Saldo USDT Futures tersedia (${available_balance_usdt:.2f}) tidak cukup "
                    f"untuk margin + fee (${needed:.2f})."
                )

    if effective_max_lev > 0 and margin_mode not in ("ISOLATED", "CROSS"):
        errors.append(f"Tipe margin tidak valid: {margin_mode}. Gunakan ISOLATED atau CROSS.")

    # Estimated Isolated Liquidation Price & Liq-before-SL Guard
    est_liq_price: float | None = None
    liq_before_sl = False
    suggested_safe_lev: int | None = None
    if margin_mode == "ISOLATED" and exec_entry > 0 and leverage >= 1:
        if side == "LONG":
            raw_liq = max(0.0, exec_entry * (1.0 - (1.0 / leverage) + mmr))
            est_liq_price = round_price_to_step(raw_liq, price_unit)
            if sl_rounded > 0 and est_liq_price >= sl_rounded:
                liq_before_sl = True
        elif side == "SHORT":
            raw_liq = exec_entry * (1.0 + (1.0 / leverage) - mmr)
            est_liq_price = round_price_to_step(raw_liq, price_unit)
            if sl_rounded > 0 and est_liq_price <= sl_rounded:
                liq_before_sl = True

        if liq_before_sl and sl_dist > 0:
            sl_pct = sl_dist / exec_entry
            denom = sl_pct + mmr + 0.002  # 0.2% safety cushion beyond SL
            suggested_safe_lev = max(1, min(effective_max_lev, int(1.0 / denom))) if denom > 0 else 1
            errors.append(
                f"Liquidation Guard: Est. Liq Price ({est_liq_price:g}) lebih dekat dari Stop Loss ({sl_rounded:g}) "
                f"pada {leverage}x Isolated. Turunkan leverage ke ≤ {suggested_safe_lev}x agar SL terpicu sebelum likuidasi."
            )

    return OrderPreviewResult(
        symbol=sym,
        decision=side,
        order_type=resolved_type,
        open_type=margin_mode,
        sizing_mode=mode,
        leverage=int(leverage),
        planned_entry_price=round(setup_entry_price, 10),
        last_price=round(last_price, 10),
        exec_entry_price=round(exec_entry, 10),
        stop_loss=round(sl_rounded, 10),
        take_profit=round(tp_rounded, 10),
        contract_size=contract_size,
        price_unit=price_unit,
        vol_unit=vol_unit,
        min_vol=min_vol,
        max_vol=max_vol,
        contract_max_leverage=contract_max_lev,
        vol=vol,
        qty_coin=round(qty_coin, 10),
        notional_usdt=round(notional_usdt, 4),
        estimated_margin_usdt=round(est_margin, 4),
        estimated_fee_usdt=round(est_fee, 4),
        estimated_loss_usdt=round(est_loss, 4),
        estimated_profit_usdt=round(est_profit, 4),
        effective_rr=round(eff_rr, 3),
        slippage_pct=round(slippage_pct, 4),
        estimated_liq_price=round(est_liq_price, 10) if est_liq_price is not None else None,
        liq_before_sl=liq_before_sl,
        suggested_safe_leverage=suggested_safe_lev,
        available_balance_usdt=round(available_balance_usdt, 4) if available_balance_usdt is not None else None,
        existing_positions_count=existing_count,
        can_execute=len(errors) == 0 and vol >= min_vol,
        errors=errors,
        warnings=warnings,
    )
