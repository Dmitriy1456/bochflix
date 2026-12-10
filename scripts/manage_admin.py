#!/usr/bin/env python3
"""Серверная CLI-утилита для управления отдельной БД админ-паролей (data/admin.db).

Примеры использования:
    .venv/bin/python scripts/manage_admin.py init Dima
    .venv/bin/python scripts/manage_admin.py status Dima
    .venv/bin/python scripts/manage_admin.py reactivate Dima
    .venv/bin/python scripts/manage_admin.py change-password Dima
    .venv/bin/python scripts/manage_admin.py deactivate Dima
"""

from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path
from typing import Any, Dict, Optional

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from auth.admin_db import (
    compute_admin_uid_hmac,
    deactivate_admin_credentials,
    get_admin_credentials,
    init_admin_db,
    upsert_admin_credentials,
)
from auth.config import AuthSettings, get_settings
from auth.db import get_user_by_login
from auth.security import MAX_PASSWORD_LENGTH, hash_password, verify_password


class AdminCLIError(ValueError):
    """Ошибка бизнес-валидации или состояния при работе CLI админ-учёток."""


def _validate_new_admin_password(
    password: str,
    user_password_hash: str,
    previous_admin_hash: Optional[str] = None,
) -> str:
    if not isinstance(password, str) or len(password) < 8 or len(password) > MAX_PASSWORD_LENGTH:
        raise AdminCLIError(f"Пароль админ-панели должен содержать от 8 до {MAX_PASSWORD_LENGTH} символов.")
    if "\x00" in password:
        raise AdminCLIError("Пароль содержит недопустимые нулевые байты.")
    if verify_password(user_password_hash, password):
        raise AdminCLIError("Пароль админ-панели не должен совпадать с основным паролем входа.")
    if previous_admin_hash and verify_password(previous_admin_hash, password):
        raise AdminCLIError("Новый пароль админ-панели должен отличаться от предыдущего.")
    return password


def _require_admin_user(settings: AuthSettings, login: str):
    settings.require_admin_jwt_secret()
    settings.require_admin_uid_pepper()
    user = get_user_by_login(settings, login)
    if user is None:
        raise AdminCLIError(f"Пользователь '{login}' не найден в users.db.")
    if str(user["Role"]) != "Admin":
        raise AdminCLIError(
            f"У пользователя '{user['Login']}' роль '{user['Role']}' вместо 'Admin' в users.db."
        )
    return user


def _read_password_input(explicit_password: Optional[str], prompt_label: str) -> str:
    if explicit_password is not None:
        return explicit_password
    first = getpass.getpass(f"{prompt_label}: ")
    second = getpass.getpass("Повторите админ-пароль: ")
    if first != second:
        raise AdminCLIError("Введённые пароли не совпадают.")
    return first


def cmd_init(settings: AuthSettings, login: str, password: str) -> Dict[str, Any]:
    """Создаёт первичную запись админ-пароля для пользователя с Role='Admin'."""
    init_admin_db(settings)
    user = _require_admin_user(settings, login)
    uid = str(user["UID"])
    uid_hmac = compute_admin_uid_hmac(uid, settings)

    if get_admin_credentials(settings, uid_hmac) is not None:
        raise AdminCLIError(
            "Запись админ-пароля уже существует. Используйте 'change-password' или 'reactivate'."
        )

    _validate_new_admin_password(password, str(user["Password"]))
    pw_hash = hash_password(password)
    return upsert_admin_credentials(
        settings,
        uid_hmac,
        pw_hash,
        is_active="activated",
        password_reset_required=0,
        bump_version=True,
    )


def cmd_reactivate(settings: AuthSettings, login: str, new_password: str) -> Dict[str, Any]:
    """Восстанавливает доступ (is_active='activated') с обязательной сменой админ-пароля."""
    init_admin_db(settings)
    user = _require_admin_user(settings, login)
    uid = str(user["UID"])
    uid_hmac = compute_admin_uid_hmac(uid, settings)

    existing = get_admin_credentials(settings, uid_hmac)
    if existing is None:
        raise AdminCLIError("Запись не найдена. Используйте команду 'init'.")

    _validate_new_admin_password(
        new_password,
        str(user["Password"]),
        previous_admin_hash=existing["admin_password_hash"],
    )
    pw_hash = hash_password(new_password)
    return upsert_admin_credentials(
        settings,
        uid_hmac,
        pw_hash,
        is_active="activated",
        password_reset_required=0,
        bump_version=True,
    )


def cmd_change_password(settings: AuthSettings, login: str, new_password: str) -> Dict[str, Any]:
    """Меняет пароль активного администратора и отзывает старые админ-сессии."""
    init_admin_db(settings)
    user = _require_admin_user(settings, login)
    uid = str(user["UID"])
    uid_hmac = compute_admin_uid_hmac(uid, settings)

    existing = get_admin_credentials(settings, uid_hmac)
    if existing is None:
        raise AdminCLIError("Запись не найдена. Используйте команду 'init'.")
    if existing["is_active"] != "activated" or existing["password_reset_required"] != 0:
        raise AdminCLIError("Доступ деактивирован. Используйте 'reactivate' с новым паролем.")

    _validate_new_admin_password(
        new_password,
        str(user["Password"]),
        previous_admin_hash=existing["admin_password_hash"],
    )
    pw_hash = hash_password(new_password)
    return upsert_admin_credentials(
        settings,
        uid_hmac,
        pw_hash,
        is_active="activated",
        password_reset_required=0,
        bump_version=True,
    )


def cmd_deactivate(settings: AuthSettings, login: str) -> bool:
    """Принудительно деактивирует админ-доступ и требует смены пароля через CLI."""
    init_admin_db(settings)
    user = _require_admin_user(settings, login)
    uid_hmac = compute_admin_uid_hmac(str(user["UID"]), settings)
    ok = deactivate_admin_credentials(settings, uid_hmac)
    if not ok:
        raise AdminCLIError("Запись админ-доступа ещё не инициализирована.")
    return True


def cmd_status(settings: AuthSettings, login: str) -> Dict[str, Any]:
    """Возвращает безопасную сводку статуса (без секретов и хэшей)."""
    init_admin_db(settings)
    settings.require_admin_uid_pepper()
    user = get_user_by_login(settings, login)
    if user is None:
        raise AdminCLIError(f"Пользователь '{login}' не найден в users.db.")
    uid_hmac = compute_admin_uid_hmac(str(user["UID"]), settings)
    cred = get_admin_credentials(settings, uid_hmac)
    return {
        "login": str(user["Login"]),
        "users_role": str(user["Role"]),
        "configured": cred is not None,
        "is_active": cred["is_active"] if cred else None,
        "failed_attempts": cred["failed_attempts"] if cred else 0,
        "password_reset_required": bool(cred["password_reset_required"]) if cred else False,
        "updated_at": cred["updated_at"] if cred else None,
    }


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Управление админ-паролями BOCHFLIX (data/admin.db)")
    sub = parser.add_subparsers(dest="command", required=True)

    for cmd_name, need_pw in (
        ("init", True),
        ("reactivate", True),
        ("change-password", True),
        ("deactivate", False),
        ("status", False),
    ):
        sp = sub.add_parser(cmd_name)
        sp.add_argument("login", help="Логин пользователя из users.db")
        if need_pw:
            sp.add_argument("--password", default=None, help="Новый админ-пароль (опционально, иначе интерактивно)")

    args = parser.parse_args(argv)
    settings = get_settings()

    try:
        if args.command == "init":
            pw = _read_password_input(args.password, "Новый админ-пароль")
            res = cmd_init(settings, args.login, pw)
            print(f"OK: админ-пароль создан для '{args.login}' (status={res['is_active']}).")
        elif args.command == "reactivate":
            pw = _read_password_input(args.password, "Новый админ-пароль для реактивации")
            res = cmd_reactivate(settings, args.login, pw)
            print(f"OK: доступ '{args.login}' активирован с новым паролем (status={res['is_active']}).")
        elif args.command == "change-password":
            pw = _read_password_input(args.password, "Новый админ-пароль")
            res = cmd_change_password(settings, args.login, pw)
            print(f"OK: админ-пароль для '{args.login}' обновлён (status={res['is_active']}).")
        elif args.command == "deactivate":
            cmd_deactivate(settings, args.login)
            print(f"OK: админ-доступ '{args.login}' деактивирован.")
        elif args.command == "status":
            info = cmd_status(settings, args.login)
            print(
                f"login={info['login']} role={info['users_role']} "
                f"configured={info['configured']} is_active={info['is_active']} "
                f"failed_attempts={info['failed_attempts']} "
                f"password_reset_required={info['password_reset_required']} "
                f"updated_at={info['updated_at']}"
            )
    except AdminCLIError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
