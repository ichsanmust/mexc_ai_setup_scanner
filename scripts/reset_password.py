#!/usr/bin/env python3
"""Interactive & flag-based CLI tool to reset (or create) a user's login password in the database.

Examples:
  .venv/bin/python scripts/reset_password.py
  .venv/bin/python scripts/reset_password.py --username <username>
  .venv/bin/python scripts/reset_password.py --username <username> --revoke-tokens
  .venv/bin/python scripts/reset_password.py --list
"""

from __future__ import annotations

import argparse
import getpass
from pathlib import Path
import secrets
import sys
from typing import Optional

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from sqlalchemy.orm import Session

from app.core.auth import AUTH_SECRET_SETTING_KEY, hash_password
from app.database import Base, SessionLocal, engine
from app.models import AppSetting, User

MIN_PASSWORD_LEN = 6


def reset_user_password(
    db: Session,
    username: str,
    new_password: str,
    *,
    create_if_missing: bool = False,
    revoke_tokens: bool = False,
) -> tuple[User, bool]:
    """Update (or create) a user's hashed password. Returns (user, created_flag)."""
    clean_user = (username or "").strip()
    if not clean_user:
        raise ValueError("Username tidak boleh kosong.")
    if not new_password or len(new_password) < MIN_PASSWORD_LEN:
        raise ValueError(f"Password baru minimal {MIN_PASSWORD_LEN} karakter.")

    user = db.query(User).filter(User.username == clean_user).first()
    created = False
    if user is None:
        if not create_if_missing:
            raise LookupError(
                f"User '{clean_user}' tidak ditemukan di database. Gunakan --create untuk membuat user baru."
            )
        user = User(
            username=clean_user,
            password_hash=hash_password(new_password),
            is_active=True,
        )
        db.add(user)
        created = True
    else:
        user.password_hash = hash_password(new_password)
        user.is_active = True

    if revoke_tokens:
        new_secret = secrets.token_urlsafe(48)
        row = db.query(AppSetting).filter(AppSetting.key == AUTH_SECRET_SETTING_KEY).first()
        if row:
            row.value = new_secret
        else:
            db.add(
                AppSetting(
                    key=AUTH_SECRET_SETTING_KEY,
                    value=new_secret,
                    description="Secret key otomatis untuk signing Bearer JWT token login",
                )
            )

    db.commit()
    db.refresh(user)
    return user, created


def _prompt_password() -> str:
    pw1 = getpass.getpass("Password baru: ")
    if len(pw1) < MIN_PASSWORD_LEN:
        raise ValueError(f"Password baru minimal {MIN_PASSWORD_LEN} karakter.")
    pw2 = getpass.getpass("Ulangi password baru: ")
    if pw1 != pw2:
        raise ValueError("Konfirmasi password tidak cocok.")
    return pw1


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="CLI reset password akun login MEXC AI Setup Scanner (database)."
    )
    parser.add_argument(
        "-u",
        "--username",
        default=None,
        help="Username yang akan direset (kosongkan untuk input interaktif).",
    )
    parser.add_argument(
        "-p",
        "--password",
        default=None,
        help="Password baru (kosongkan untuk input aman/tersembunyi via prompt).",
    )
    parser.add_argument(
        "--create",
        action="store_true",
        help="Buat user baru jika username belum ada di database.",
    )
    parser.add_argument(
        "--revoke-tokens",
        action="store_true",
        help="Putar JWT secret agar semua sesi login lama di perangkat lain otomatis logout.",
    )
    parser.add_argument(
        "--list",
        action="store_true",
        help="Tampilkan daftar user yang ada di database lalu keluar.",
    )
    args = parser.parse_args(argv)

    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        if args.list:
            users = db.query(User).order_by(User.id.asc()).all()
            if not users:
                print("Belum ada user di tabel users.")
                return 0
            print(f"{'ID':<4} {'USERNAME':<24} {'AKTIF':<8} {'LOGIN TERAKHIR'}")
            print("-" * 64)
            for u in users:
                last_login = u.last_login_at.isoformat(sep=" ", timespec="seconds") if u.last_login_at else "-"
                print(f"{u.id:<4} {u.username:<24} {'Ya' if u.is_active else 'Tidak':<8} {last_login}")
            return 0

        username = args.username
        if not username:
            username = input("Username: ").strip()

        password = args.password if args.password is not None else _prompt_password()

        user, created = reset_user_password(
            db,
            username=username,
            new_password=password,
            create_if_missing=args.create,
            revoke_tokens=args.revoke_tokens,
        )
        action = "dibuat" if created else "direset"
        print(f"Berhasil: password untuk user '{user.username}' telah {action}.")
        if args.revoke_tokens:
            print("Semua Bearer token lama telah dicabut (JWT secret dirotasi).")
        return 0
    except (ValueError, LookupError, KeyboardInterrupt) as exc:
        print(f"Gagal: {exc}", file=sys.stderr)
        return 1
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
