"""CLI verification script (Phase 0) for MEXC Futures Private API connectivity & permissions.

Usage:
    # Read-only test (balance + open positions):
    .venv/bin/python scripts/test_mexc_private.py

    # Also test 1x far-from-market minimum LIMIT order + immediate cancel:
    .venv/bin/python scripts/test_mexc_private.py --test-order --symbol DOGE_USDT
"""

from __future__ import annotations

import argparse
import asyncio
from decimal import Decimal, ROUND_DOWN
import sys
import time
from pathlib import Path
from typing import Any

# Ensure project root is importable when invoked as `python scripts/test_mexc_private.py`
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.config import settings
from app.scanner.mexc_private import MexcPrivateClient, MexcPrivateError, mask_api_key


def _resolve_mexc_network(cli_base_url: str | None, cli_proxy_url: str | None) -> tuple[str, str]:
    """Resolve MEXC base URL & proxy URL from CLI args -> DB app_settings -> .env defaults."""
    base_url = cli_base_url or settings.mexc_base_url
    proxy_url = cli_proxy_url if cli_proxy_url is not None else settings.mexc_proxy_url
    if cli_base_url and cli_proxy_url is not None:
        return base_url, proxy_url

    try:
        from app.core.runtime_settings import resolve_runtime_settings
        from app.database import SessionLocal

        db = SessionLocal()
        try:
            rt = resolve_runtime_settings(db)
            if not cli_base_url and rt.get("mexc_base_url"):
                base_url = str(rt["mexc_base_url"])
            if cli_proxy_url is None and rt.get("mexc_proxy_url") is not None:
                proxy_url = str(rt["mexc_proxy_url"])
        finally:
            db.close()
    except Exception:
        # Fallback silently to .env defaults if MySQL is offline during CLI test
        pass

    return base_url, proxy_url


def _round_to_step(value: float, step: float) -> float:
    d_val = Decimal(str(value))
    d_step = Decimal(str(step))
    if d_step <= 0:
        return float(d_val)
    units = (d_val / d_step).to_integral_value(rounding=ROUND_DOWN)
    return float(units * d_step)


async def run_check(args: argparse.Namespace) -> int:
    base_url, proxy_url = _resolve_mexc_network(args.base_url, args.proxy_url)

    print("=== MEXC Futures Private API Verification (Phase 0) ===")
    print(f"Base URL        : {base_url}")
    print(f"Proxy URL       : {proxy_url or '(none)'}")
    print(f"API Key         : {mask_api_key(settings.mexc_api_key) or '(NOT SET)'}")
    print(f"Trading Enabled : {settings.mexc_trading_enabled}")
    print(
        f"Safety Caps     : max_risk=${settings.mexc_max_risk_usdt:g}, "
        f"max_margin=${settings.mexc_max_margin_usdt:g}, max_lev={settings.mexc_max_leverage}x"
    )
    print()

    client = MexcPrivateClient(base_url=base_url, proxy_url=proxy_url)
    if not client.is_configured:
        print("[FAIL] MEXC_API_KEY dan MEXC_API_SECRET belum diisi di file .env.")
        print("       Tambahkan keduanya di .env (izin Read + Futures Trade, TANPA Withdraw).")
        return 1

    async with client:
        # 1. Account Assets
        print("[1/3] Menguji GET /api/v1/private/account/assets ...")
        try:
            assets = await client.get_account_assets()
        except MexcPrivateError as exc:
            print(f"[FAIL] Gagal membaca saldo: {exc} (code={exc.code})")
            return 1

        usdt: dict[str, Any] | None = next(
            (a for a in assets if isinstance(a, dict) and str(a.get("currency", "")).upper() == "USDT"),
            None,
        )
        if usdt:
            print(
                "[OK]   Saldo USDT Futures terbaca — "
                f"available={usdt.get('availableBalance')}, "
                f"equity={usdt.get('equity')}, "
                f"positionMargin={usdt.get('positionMargin')}, "
                f"frozen={usdt.get('frozenBalance')}"
            )
        else:
            print(f"[OK]   Endpoint assets terbaca ({len(assets)} aset), namun saldo USDT belum ditemukan / 0.")

        # 2. Open Positions
        print("\n[2/3] Menguji GET /api/v1/private/position/open_positions ...")
        try:
            positions = await client.get_open_positions()
        except MexcPrivateError as exc:
            print(f"[FAIL] Gagal membaca posisi terbuka: {exc} (code={exc.code})")
            return 1

        print(f"[OK]   Posisi terbuka saat ini: {len(positions)}")
        for pos in positions[:10]:
            print(
                f"       - {pos.get('symbol')} | side={pos.get('positionType')} | "
                f"vol={pos.get('holdVol')} | avg={pos.get('holdAvgPrice')} | lev={pos.get('leverage')}x"
            )

        # 3. Optional Submit + Cancel Order Test
        if not args.test_order:
            print("\n[3/3] Uji submit/cancel order dilewati (mode read-only).")
            print("      Jalankan ulang dengan `--test-order --symbol DOGE_USDT` untuk menguji izin order API.")
            return 0

        symbol = args.symbol.strip().upper()
        print(f"\n[3/3] Menguji izin LIMIT order + cancel pada {symbol} ...")
        try:
            detail = await client.get_contract_detail(symbol, use_cache=False)
            ticker = await client.get_ticker(symbol)
        except MexcPrivateError as exc:
            print(f"[FAIL] Gagal mengambil detail/ticker {symbol}: {exc}")
            return 1

        last_price = float(ticker.get("lastPrice") or 0.0)
        price_unit = float(detail.get("priceUnit") or 0.0001)
        min_vol = float(detail.get("minVol") or 1.0)
        contract_size = float(detail.get("contractSize") or 1.0)
        if last_price <= 0:
            print(f"[FAIL] Harga ticker {symbol} tidak valid: {last_price}")
            return 1

        # Place LIMIT LONG 40% below market price so it will not fill
        safe_limit_price = _round_to_step(last_price * 0.60, price_unit)
        ext_oid = f"scan_test_{int(time.time())}"
        est_notional = safe_limit_price * min_vol * contract_size
        print(
            f"       Detail: last={last_price:g}, limit_test={safe_limit_price:g} (-40%), "
            f"vol={min_vol:g} (contractSize={contract_size:g}, est_notional≈${est_notional:.4f})"
        )

        try:
            order_resp = await client.submit_order(
                symbol=symbol,
                price=safe_limit_price,
                vol=min_vol,
                side=1,          # Open Long
                order_type=1,    # Limit
                open_type=1,     # Isolated
                leverage=1,
                external_oid=ext_oid,
            )
        except MexcPrivateError as exc:
            print(f"[FAIL] Submit order ditolak MEXC: {exc} (code={exc.code})")
            print("       Jika pesan menyebut maintenance / not supported / permission, cek izin API Key di MEXC.")
            return 1

        order_id = str(order_resp) if not isinstance(order_resp, dict) else str(order_resp.get("orderId") or order_resp)
        print(f"[OK]   Limit order test diterima MEXC! order_id={order_id}")

        await asyncio.sleep(1.0)
        print(f"       Membatalkan order test {order_id} ...")
        try:
            cancel_resp = await client.cancel_order(order_id)
            print(f"[OK]   Order test berhasil dibatalkan: {cancel_resp}")
        except MexcPrivateError as exc:
            print(f"[WARN] Gagal membatalkan order {order_id} via API: {exc}")
            print("       Segera batalkan manual di aplikasi/web MEXC!")
            return 1

    print("\n=== VERIFIKASI SELESAI: API MEXC FUTURES SIAP ===")
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="Verifikasi koneksi & izin MEXC Futures Private API.")
    parser.add_argument("--base-url", default=None, help="Override MEXC Futures base URL (default dari DB/.env)")
    parser.add_argument("--proxy-url", default=None, help="Override MEXC proxy URL (default dari DB/.env)")
    parser.add_argument(
        "--test-order",
        action="store_true",
        help="Kirim 1x LIMIT order ukuran minimum (-40%% dari harga pasar) lalu langsung cancel.",
    )
    parser.add_argument(
        "--symbol",
        default="DOGE_USDT",
        help="Pair untuk --test-order (default: DOGE_USDT).",
    )
    args = parser.parse_args()
    raise SystemExit(asyncio.run(run_check(args)))


if __name__ == "__main__":
    main()
