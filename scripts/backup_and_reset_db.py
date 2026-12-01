"""Backup full MySQL database to backups/*.sql and optionally truncate transaction tables.

Usage:
    # Backup full DB + show table counts (no deletion):
    .venv/bin/python scripts/backup_and_reset_db.py

    # Backup full DB, verify backup, then TRUNCATE transaction tables only:
    .venv/bin/python scripts/backup_and_reset_db.py --truncate-transactions
"""

from __future__ import annotations

import argparse
from datetime import datetime
from decimal import Decimal
import json
from pathlib import Path
import shutil
import subprocess
import sys

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from sqlalchemy import inspect, text
from sqlalchemy.engine.url import make_url

from app.config import settings
from app.database import engine

# Transaction tables safe to TRUNCATE for a fresh start (Run #1 / Setup #1)
TRANSACTION_TABLES = [
    "order_executions",
    "scan_evaluations",
    "trade_setups",
    "scan_runs",
]

# Config/account tables that are NEVER truncated
PRESERVED_TABLES = [
    "users",
    "app_settings",
    "ai_models",
    "strategies",
]


def _sql_literal(val) -> str:
    if val is None:
        return "NULL"
    if isinstance(val, bool):
        return "1" if val else "0"
    if isinstance(val, (int, float, Decimal)):
        return str(val)
    if isinstance(val, (dict, list)):
        raw = json.dumps(val, ensure_ascii=False)
        escaped = raw.replace("\\", "\\\\").replace("'", "\\'")
        return f"'{escaped}'"
    raw = str(val)
    escaped = raw.replace("\\", "\\\\").replace("'", "\\'").replace("\n", "\\n").replace("\r", "\\r")
    return f"'{escaped}'"


def _dump_with_mysqldump(out_path: Path) -> bool:
    mysqldump_bin = shutil.which("mysqldump")
    if not mysqldump_bin:
        return False

    url = make_url(settings.database_url)
    if not url.drivername.startswith("mysql"):
        return False

    cmd = [
        mysqldump_bin,
        "--single-transaction",
        "--routines",
        "--triggers",
        "--default-character-set=utf8mb4",
        f"--host={url.host or '127.0.0.1'}",
        f"--port={url.port or 3306}",
        f"--user={url.username or 'root'}",
        url.database or "mexc_scanner",
    ]
    env = None
    if url.password:
        import os

        env = dict(os.environ)
        env["MYSQL_PWD"] = str(url.password)

    with out_path.open("wb") as fh:
        proc = subprocess.run(cmd, stdout=fh, stderr=subprocess.PIPE, env=env, check=False)
    if proc.returncode != 0 or out_path.stat().st_size == 0:
        out_path.unlink(missing_ok=True)
        return False
    return True


def _dump_with_python(out_path: Path, table_names: list[str]) -> None:
    lines: list[str] = [
        f"-- MEXC AI Setup Scanner Full SQL Backup ({datetime.now().isoformat()})",
        "SET NAMES utf8mb4;",
        "SET FOREIGN_KEY_CHECKS = 0;",
        "",
    ]
    with engine.connect() as conn:
        for tbl in table_names:
            create_row = conn.execute(text(f"SHOW CREATE TABLE `{tbl}`")).fetchone()
            if create_row and len(create_row) >= 2:
                lines.append(f"-- Table structure for `{tbl}`")
                lines.append(f"DROP TABLE IF EXISTS `{tbl}`;")
                lines.append(f"{create_row[1]};")
                lines.append("")

            result = conn.execute(text(f"SELECT * FROM `{tbl}`"))
            cols = list(result.keys())
            rows = result.fetchall()
            if rows:
                col_list = ", ".join(f"`{c}`" for c in cols)
                lines.append(f"-- Data for `{tbl}` ({len(rows)} rows)")
                for row in rows:
                    vals = ", ".join(_sql_literal(v) for v in row)
                    lines.append(f"INSERT INTO `{tbl}` ({col_list}) VALUES ({vals});")
                lines.append("")

    lines.append("SET FOREIGN_KEY_CHECKS = 1;")
    out_path.write_text("\n".join(lines), encoding="utf-8")


def _get_counts(table_names: list[str]) -> dict[str, int]:
    counts: dict[str, int] = {}
    with engine.connect() as conn:
        for tbl in table_names:
            counts[tbl] = int(conn.execute(text(f"SELECT COUNT(*) FROM `{tbl}`")).scalar() or 0)
    return counts


def main() -> None:
    parser = argparse.ArgumentParser(description="Backup MySQL DB and optionally truncate transaction tables.")
    parser.add_argument(
        "--truncate-transactions",
        action="store_true",
        help="Setelah backup sukses, TRUNCATE tabel transaksi (order_executions, scan_evaluations, trade_setups, scan_runs).",
    )
    args = parser.parse_args()

    insp = inspect(engine)
    table_names = sorted(insp.get_table_names())
    if not table_names:
        print("[FAIL] Tidak ada tabel ditemukan di database.")
        raise SystemExit(1)

    before_counts = _get_counts(table_names)
    print("=== Kondisi Tabel Sebelum Backup ===")
    for tbl in table_names:
        tag = "TRANSAKSI (akan di-truncate)" if tbl in TRANSACTION_TABLES else "KONFIGURASI (dipertahankan)"
        print(f"  - {tbl:<20}: {before_counts[tbl]:>6} baris  [{tag}]")

    backup_dir = PROJECT_ROOT / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_path = backup_dir / f"mexc_scanner_backup_{ts}.sql"

    used_tool = "mysqldump"
    if not _dump_with_mysqldump(out_path):
        used_tool = "python-sql-dump"
        _dump_with_python(out_path, table_names)

    size_bytes = out_path.stat().st_size
    if size_bytes <= 0:
        print("[FAIL] File backup kosong; proses dihentikan tanpa menghapus data.")
        raise SystemExit(1)

    print(f"\n[OK] Backup selesai ({used_tool}): {out_path} ({size_bytes:,} bytes)")

    if not args.truncate_transactions:
        print("\nMode --backup-only: tidak ada tabel yang dihapus.")
        return

    targets = [t for t in TRANSACTION_TABLES if t in table_names]
    print(f"\nMenjalankan TRUNCATE pada tabel transaksi: {', '.join(targets)} ...")
    with engine.begin() as conn:
        conn.execute(text("SET FOREIGN_KEY_CHECKS = 0"))
        for tbl in targets:
            conn.execute(text(f"TRUNCATE TABLE `{tbl}`"))
        conn.execute(text("SET FOREIGN_KEY_CHECKS = 1"))

    after_counts = _get_counts(table_names)
    print("\n=== Kondisi Tabel Setelah Reset ===")
    for tbl in table_names:
        print(f"  - {tbl:<20}: {after_counts[tbl]:>6} baris")
    print("\n[OK] Database transaksi sudah bersih dan siap mulai fresh dari Run #1 / Setup #1.")


if __name__ == "__main__":
    main()
