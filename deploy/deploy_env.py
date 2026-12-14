#!/usr/bin/env python3
"""Автоматическая раскатка версионированного релиза Bochflix в контур Staging или Production.

Возможности:
  1. Проверка SHA-256 контрольной суммы артефакта bochflix-<version>.tar.gz.
  2. Распаковка в изолированную директорию ~/.bochflix-deploy/<env>/releases/<version>/.
  3. Воспроизводимое изолированное виртуальное окружение контура (venv) из requirements.txt.
  4. Безопасный онлайн-бэкап SQLite WAL (sqlite3 .backup) перед применением миграций БД.
  5. Рендер изолированного Nginx-конфига (свой порт, pid, кэши, логи, /health и /metrics).
  6. Атомарное переключение симлинка current -> releases/<version> (с сохранением previous).
  7. Перезапуск процессов контура и строгий health check (version + env + db_ok).
  8. Автоматический откат на previous при падении health check.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.request


NGINX_BIN = shutil.which("nginx") or "/opt/homebrew/bin/nginx"
MIME_TYPES = "/opt/homebrew/etc/nginx/mime.types"


def _load_env_file(env_file: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw in env_file.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        values[k.strip()] = v.strip().strip('"').strip("'")
    return values


def _verify_sha256(archive: Path, sha_file: Path) -> str:
    expected = sha_file.read_text(encoding="utf-8").strip().split()[0]
    actual = hashlib.sha256(archive.read_bytes()).hexdigest()
    if actual != expected:
        raise RuntimeError(f"Несовпадение SHA-256 для {archive.name}: {actual} != {expected}")
    return actual


def _ensure_venv(env_dir: Path, release_dir: Path) -> Path:
    venv_dir = env_dir / "venv"
    venv_python = venv_dir / "bin" / "python"
    req_file = release_dir / "requirements.txt"
    req_hash = hashlib.sha256(req_file.read_bytes()).hexdigest()
    stamp_file = venv_dir / ".requirements.sha256"

    if not venv_python.exists():
        print(f"[*] Создание изолированного venv для контура: {venv_dir}")
        subprocess.check_call([sys.executable, "-m", "venv", str(venv_dir)])

    if not stamp_file.exists() or stamp_file.read_text(encoding="utf-8").strip() != req_hash:
        print(f"[*] Установка зависимостей из {req_file.name} в {venv_dir}...")
        subprocess.check_call(
            [str(venv_python), "-m", "pip", "install", "--quiet", "--disable-pip-version-check", "-r", str(req_file)]
        )
        stamp_file.write_text(req_hash + "\n", encoding="utf-8")
    else:
        print("[=] Зависимости venv актуальны (SHA-256 requirements.txt совпадает).")
    return venv_python


def _backup_databases(data_dir: Path, backups_dir: Path, version: str) -> None:
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    snap_dir = backups_dir / f"{ts}_{version}"
    backed = 0
    for db_file in sorted(data_dir.glob("*.db")):
        snap_dir.mkdir(parents=True, exist_ok=True)
        dst = snap_dir / db_file.name
        with sqlite3.connect(str(db_file)) as src_conn, sqlite3.connect(str(dst)) as dst_conn:
            src_conn.backup(dst_conn)
        backed += 1
    if backed:
        print(f"[+] Создан безопасный WAL-бэкап {backed} БД в {snap_dir}")


def _run_migrations(venv_python: Path, release_dir: Path, proc_env: dict[str, str]) -> None:
    print("[*] Применение идемпотентных миграций БД без потери данных...")
    mig_code = (
        "from backend.database import init_db; "
        "from auth.config import get_settings; "
        "from auth.db import init_auth_db; "
        "from auth.admin_db import init_admin_db; "
        "from recommendations.service import get_service; "
        "init_db(); "
        "cfg = get_settings(); "
        "init_auth_db(cfg); "
        "init_admin_db(cfg); "
        "get_service().ensure_schema(); "
        "print('MIGRATIONS_OK')"
    )
    subprocess.check_call([str(venv_python), "-c", mig_code], cwd=str(release_dir), env=proc_env)


def _render_nginx_config(env_dir: Path, current_dir: Path, env_cfg: dict[str, str]) -> Path:
    nginx_port = int(env_cfg["NGINX_PORT"])
    app_port = int(env_cfg["PORT"])
    env_name = env_cfg["APP_ENV"]
    run_dir = env_dir / "run"
    logs_dir = env_dir / "logs"
    cache_root = run_dir / "cache"
    temp_root = run_dir / "temp"

    for sub in (
        cache_root / "auth_cache",
        cache_root / "public_fav_cache",
        cache_root / "catalog_api_cache",
        cache_root / "shorts_feed_cache",
        cache_root / "auth_me_cache",
        temp_root / "body",
        temp_root / "proxy",
        temp_root / "fastcgi",
        temp_root / "uwsgi",
        temp_root / "scgi",
    ):
        sub.mkdir(parents=True, exist_ok=True)

    raw_site = (current_dir / "deploy" / "nginx.conf").read_text(encoding="utf-8")

    # Изолируем пути кэша, upstream, порт, root, media и snippets для конкретного контура
    site = raw_site.replace("/opt/homebrew/var/run/nginx/", f"{cache_root}/")
    site = site.replace("server 127.0.0.1:8000;", f"server 127.0.0.1:{app_port};")
    site = site.replace("listen 8080 default_server;", f"listen 127.0.0.1:{nginx_port} default_server;")
    site = re.sub(
        r"root\s+/Users/[^;]+/front-end;",
        f"root {current_dir / 'front-end'};",
        site,
    )
    site = re.sub(
        r"/Users/[^;\s]+/media/",
        f"{env_dir / 'media'}/",
        site,
    )
    site = site.replace(
        "include snippets/cors.conf;",
        f"include {current_dir / 'deploy' / 'snippets' / 'cors.conf'};",
    )
    site = site.replace("include mime.types;", f"include {MIME_TYPES};")
    # Разрешаем Origin порта контура в map $auth_cors_origin
    extra_origins = (
        f'    "http://localhost:{nginx_port}"   $http_origin;\n'
        f'    "http://127.0.0.1:{nginx_port}"   $http_origin;\n'
        f'    "http://localhost:{app_port}"   $http_origin;\n'
        f'    "http://127.0.0.1:{app_port}"   $http_origin;\n'
    )
    site = site.replace('    default "";\n', f'    default "";\n{extra_origins}', 1)

    # Проксируем /health и /metrics на FastAPI этого контура (для мониторинга и E2E)
    observability_block = """
    location = /health {
        proxy_pass http://fastapi_backend/health;
        proxy_http_version 1.1;
        proxy_set_header Connection "";
        proxy_set_header Host $host;
        add_header Cache-Control "no-store" always;
    }

    location = /metrics {
        proxy_pass http://fastapi_backend/metrics;
        proxy_http_version 1.1;
        proxy_set_header Connection "";
        proxy_set_header Host $host;
        add_header Cache-Control "no-store" always;
    }
"""
    site = site.replace("    location = / {", f"{observability_block}\n    location = / {{", 1)

    site_conf = run_dir / "site.conf"
    site_conf.write_text(site, encoding="utf-8")

    master_conf = run_dir / "nginx.master.conf"
    master_text = f"""worker_processes 1;
pid {run_dir / 'nginx.pid'};
error_log {logs_dir / 'nginx_error.log'} notice;

events {{
    worker_connections 512;
}}

http {{
    log_format bochflix_obs '$remote_addr [$time_local] "$request" $status $body_bytes_sent '
                            'env={env_name} rt=$request_time urt=$upstream_response_time';
    access_log {logs_dir / 'nginx_access.log'} bochflix_obs;

    client_body_temp_path {temp_root / 'body'};
    proxy_temp_path {temp_root / 'proxy'};
    fastcgi_temp_path {temp_root / 'fastcgi'};
    uwsgi_temp_path {temp_root / 'uwsgi'};
    scgi_temp_path {temp_root / 'scgi'};

    sendfile on;
    tcp_nopush on;
    default_type application/octet-stream;

    include {site_conf};
}}
"""
    master_conf.write_text(master_text, encoding="utf-8")
    return master_conf


def _stop_pid(pid_file: Path, label: str) -> None:
    if not pid_file.is_file():
        return
    try:
        pid = int(pid_file.read_text(encoding="utf-8").strip())
    except ValueError:
        pid_file.unlink(missing_ok=True)
        return

    try:
        os.kill(pid, signal.SIGTERM)
        for _ in range(30):
            time.sleep(0.1)
            os.kill(pid, 0)
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    except PermissionError:
        pass
    pid_file.unlink(missing_ok=True)
    print(f"[*] Остановлен {label} (PID {pid})")


def _start_contour(env_dir: Path, current_dir: Path, venv_python: Path, env_cfg: dict[str, str], version: str) -> None:
    run_dir = env_dir / "run"
    logs_dir = env_dir / "logs"
    app_pid_file = run_dir / "uvicorn.pid"
    nginx_pid_file = run_dir / "nginx.pid"

    _stop_pid(nginx_pid_file, f"Nginx ({env_cfg['APP_ENV']})")
    _stop_pid(app_pid_file, f"Uvicorn ({env_cfg['APP_ENV']})")

    proc_env = os.environ.copy()
    proc_env.update(env_cfg)
    proc_env["RELEASE_VERSION"] = version
    proc_env["PYTHONPATH"] = str(current_dir)

    app_log = open(logs_dir / "app.log", "ab")
    app_proc = subprocess.Popen(
        [
            str(venv_python),
            "-m",
            "uvicorn",
            "backend.main:app",
            "--host",
            env_cfg["HOST"],
            "--port",
            str(env_cfg["PORT"]),
            "--proxy-headers",
            "--forwarded-allow-ips",
            "127.0.0.1",
            "--no-access-log" if False else "--access-log",
        ],
        cwd=str(current_dir),
        env=proc_env,
        stdout=app_log,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    app_log.close()
    app_pid_file.write_text(f"{app_proc.pid}\n", encoding="utf-8")

    master_conf = _render_nginx_config(env_dir, current_dir, env_cfg)
    subprocess.check_call([NGINX_BIN, "-p", str(env_dir), "-c", str(master_conf), "-t"])
    subprocess.check_call([NGINX_BIN, "-p", str(env_dir), "-c", str(master_conf)])
    print(f"[+] Запущен контур {env_cfg['APP_ENV']}: Nginx :{env_cfg['NGINX_PORT']} -> Uvicorn :{env_cfg['PORT']}")


def _wait_health(nginx_port: int, expected_env: str, expected_version: str, timeout_s: float = 15.0) -> dict:
    url = f"http://127.0.0.1:{nginx_port}/health"
    deadline = time.time() + timeout_s
    last_err = "timeout"
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2.0) as resp:
                if resp.status == 200:
                    data = json.loads(resp.read().decode("utf-8"))
                    if (
                        data.get("status") == "ok"
                        and data.get("db_ok") is True
                        and data.get("env") == expected_env
                        and data.get("version") == expected_version
                    ):
                        return data
                    last_err = f"unexpected payload: {data}"
        except Exception as exc:
            last_err = str(exc)
        time.sleep(0.35)
    raise RuntimeError(f"Health check не пройден на {url} за {timeout_s}с: {last_err}")


def _switch_symlink(link: Path, target: Path) -> None:
    tmp = link.with_name(link.name + ".tmp")
    if tmp.exists() or tmp.is_symlink():
        tmp.unlink()
    tmp.symlink_to(target)
    os.replace(tmp, link)


def deploy(env_name: str, version: str, deploy_root: Path, artifacts_dir: Path) -> None:
    env_dir = deploy_root / env_name
    env_file = env_dir / ".env"
    if not env_file.is_file():
        raise RuntimeError(f"Контур {env_name} не инициализирован ({env_file} не найден).")

    archive = artifacts_dir / f"bochflix-{version}.tar.gz"
    sha_file = artifacts_dir / f"bochflix-{version}.tar.gz.sha256"
    if not archive.is_file() or not sha_file.is_file():
        raise RuntimeError(f"Релизный артефакт не найден: {archive}")

    digest = _verify_sha256(archive, sha_file)
    print(f"[+] Проверен артефакт {archive.name} (SHA-256: {digest[:16]}...)")

    release_dir = env_dir / "releases" / version
    if release_dir.exists():
        shutil.rmtree(release_dir)
    release_dir.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive, "r:gz") as tar:
        tar.extractall(path=release_dir, filter="data")

    env_cfg = _load_env_file(env_file)
    venv_python = _ensure_venv(env_dir, release_dir)

    _backup_databases(env_dir / "data", env_dir / "backups", version)

    proc_env = os.environ.copy()
    proc_env.update(env_cfg)
    proc_env["RELEASE_VERSION"] = version
    proc_env["PYTHONPATH"] = str(release_dir)
    _run_migrations(venv_python, release_dir, proc_env)

    current_link = env_dir / "current"
    prev_link = env_dir / "previous"
    old_target = current_link.resolve() if current_link.is_symlink() and current_link.exists() else None
    if old_target and old_target != release_dir:
        _switch_symlink(prev_link, old_target)

    _switch_symlink(current_link, release_dir)
    try:
        _start_contour(env_dir, current_link.resolve(), venv_python, env_cfg, version)
        health = _wait_health(int(env_cfg["NGINX_PORT"]), env_name, version)
        print(f"[OK] Контур {env_name} успешно обновлён до {version}: {json.dumps(health, ensure_ascii=False)}")
    except Exception as exc:
        print(f"[ERROR] Сбой раскатки {version} на {env_name}: {exc}", file=sys.stderr)
        if old_target and old_target.exists():
            old_ver = old_target.name
            print(f"[ROLLBACK] Автоматический откат {env_name} на предыдущую версию {old_ver}...", file=sys.stderr)
            _switch_symlink(current_link, old_target)
            _start_contour(env_dir, old_target, venv_python, env_cfg, old_ver)
            _wait_health(int(env_cfg["NGINX_PORT"]), env_name, old_ver)
            print(f"[ROLLBACK OK] Контур {env_name} восстановлен на {old_ver}.", file=sys.stderr)
        raise


def main() -> int:
    parser = argparse.ArgumentParser(description="Раскатка версии Bochflix в контур Staging или Production")
    parser.add_argument("--env", required=True, choices=("staging", "production"))
    parser.add_argument("--version", required=True)
    parser.add_argument(
        "--deploy-root",
        default=os.getenv("BOCHFLIX_DEPLOY_ROOT", str(Path.home() / ".bochflix-deploy")),
    )
    parser.add_argument(
        "--artifacts-dir",
        default=os.getenv("BOCHFLIX_ARTIFACTS_DIR", str(Path.home() / ".bochflix-deploy" / "artifacts")),
    )
    args = parser.parse_args()
    deploy(
        args.env,
        args.version,
        Path(args.deploy_root).expanduser().resolve(),
        Path(args.artifacts_dir).expanduser().resolve(),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
