#!/usr/bin/env python3
"""Идемпотентная инициализация двух изолированных контуров (Staging и Production).

Создаёт вне репозитория (~/.bochflix-deploy/):
  - staging/.env    (chmod 0600, уникальные секреты, порты 18080/18000, своя папка data/)
  - production/.env (chmod 0600, уникальные секреты, порты 28080/28000, своя папка data/)
  - artifacts/      (хранилище версионированных релизов tar.gz + SHA256)
  - monitoring/     (журнал метрик и проверок доступности)
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import secrets
import shutil
import sqlite3


REPO_ROOT = Path(__file__).resolve().parent.parent

ENV_SPECS = {
    "staging": {
        "nginx_port": 18080,
        "app_port": 18000,
    },
    "production": {
        "nginx_port": 28080,
        "app_port": 28000,
    },
}


def _backup_sqlite(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(str(src)) as src_conn, sqlite3.connect(str(dst)) as dst_conn:
        src_conn.backup(dst_conn)


def init_env(deploy_root: Path, env_name: str, seed_cinema_db: Path | None, media_src: Path | None) -> None:
    spec = ENV_SPECS[env_name]
    env_dir = deploy_root / env_name
    data_dir = env_dir / "data"
    logs_dir = env_dir / "logs"
    run_dir = env_dir / "run"
    releases_dir = env_dir / "releases"
    backups_dir = env_dir / "backups"

    for d in (env_dir, data_dir, logs_dir, run_dir, releases_dir, backups_dir):
        d.mkdir(parents=True, exist_ok=True)

    # Изолированное медиахранилище (симлинк на локальную медиатеку, чтобы не дублировать гигабайты видео)
    media_link = env_dir / "media"
    if media_src and media_src.exists() and not media_link.exists():
        media_link.symlink_to(media_src.resolve())
    elif not media_link.exists():
        media_link.mkdir(parents=True, exist_ok=True)

    # Начальная копия каталога cinema.db для контура (изолированный файл, не связанный с рабочей копией!)
    target_cinema = data_dir / "cinema.db"
    if seed_cinema_db and seed_cinema_db.is_file() and not target_cinema.exists():
        _backup_sqlite(seed_cinema_db, target_cinema)

    # Отдельный файл конфигурации и секретов контура (вне репозитория, chmod 0600)
    env_file = env_dir / ".env"
    if not env_file.exists():
        jwt_secret = secrets.token_urlsafe(48)
        admin_jwt_secret = secrets.token_urlsafe(48)
        admin_pepper = secrets.token_urlsafe(32)
        rec_admin_token = secrets.token_urlsafe(32)
        nginx_port = spec["nginx_port"]
        app_port = spec["app_port"]

        content = "\n".join(
            [
                f"# Изолированная конфигурация контура {env_name.upper()} (вне Git-репозитория)",
                f"APP_ENV={env_name}",
                "DEBUG=false",
                "HOST=127.0.0.1",
                f"PORT={app_port}",
                f"NGINX_PORT={nginx_port}",
                f"DB_PATH={data_dir / 'cinema.db'}",
                f"MOVIES_DB_PATH={data_dir / 'cinema.db'}",
                f"USERS_DB_PATH={data_dir / 'users.db'}",
                f"ADMIN_DB_PATH={data_dir / 'admin.db'}",
                f"REC_DB_PATH={data_dir / 'recommendations.db'}",
                f"MEDIA_DIR={media_link}",
                f"JWT_SECRET_KEY={jwt_secret}",
                f"ADMIN_JWT_SECRET_KEY={admin_jwt_secret}",
                f"ADMIN_UID_PEPPER={admin_pepper}",
                f"REC_ADMIN_TOKEN={rec_admin_token}",
                "COOKIE_SECURE=false",
                "RATING_SYNC_ENABLED=false",
                "REC_SCHEDULER_ENABLED=1",
                f"ALLOWED_ORIGINS=http://127.0.0.1:{nginx_port},http://localhost:{nginx_port},http://127.0.0.1:{app_port},http://localhost:{app_port}",
                "",
            ]
        )
        env_file.write_text(content, encoding="utf-8")
        os.chmod(env_file, 0o600)
        print(f"[+] Создан изолированный .env для {env_name}: {env_file} (chmod 0600)")
    else:
        os.chmod(env_file, 0o600)
        print(f"[=] Конфигурация {env_name} уже существует: {env_file}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Инициализация контуров Staging и Production")
    parser.add_argument(
        "--deploy-root",
        default=os.getenv("BOCHFLIX_DEPLOY_ROOT", str(Path.home() / ".bochflix-deploy")),
    )
    parser.add_argument("--seed-cinema-db", default=str(REPO_ROOT / "data" / "cinema.db"))
    parser.add_argument("--media-dir", default=str(REPO_ROOT / "media"))
    args = parser.parse_args()

    deploy_root = Path(args.deploy_root).expanduser().resolve()
    (deploy_root / "artifacts").mkdir(parents=True, exist_ok=True)
    (deploy_root / "monitoring").mkdir(parents=True, exist_ok=True)

    seed_db = Path(args.seed_cinema_db).expanduser()
    media_dir = Path(args.media_dir).expanduser()

    for env_name in ("staging", "production"):
        init_env(
            deploy_root,
            env_name,
            seed_db if seed_db.is_file() else None,
            media_dir if media_dir.exists() else None,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
