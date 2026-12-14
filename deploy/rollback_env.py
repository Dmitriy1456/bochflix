#!/usr/bin/env python3
"""Откат контура Staging или Production на предыдущую проверенную версию релиза."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from deploy_env import _ensure_venv, _load_env_file, _start_contour, _switch_symlink, _wait_health


def rollback(env_name: str, deploy_root: Path, to_version: str | None = None) -> dict:
    env_dir = deploy_root / env_name
    env_file = env_dir / ".env"
    current_link = env_dir / "current"
    prev_link = env_dir / "previous"

    if to_version:
        target = env_dir / "releases" / to_version
    else:
        if not prev_link.is_symlink() or not prev_link.exists():
            raise RuntimeError(f"Нет сохранённой предыдущей версии (previous) для контура {env_name}.")
        target = prev_link.resolve()

    if not target.is_dir():
        raise RuntimeError(f"Целевой релиз для отката не найден: {target}")

    version = target.name
    old_current = current_link.resolve() if current_link.is_symlink() and current_link.exists() else None
    env_cfg = _load_env_file(env_file)
    venv_python = _ensure_venv(env_dir, target)

    _switch_symlink(current_link, target)
    if old_current and old_current != target:
        _switch_symlink(prev_link, old_current)

    _start_contour(env_dir, target, venv_python, env_cfg, version)
    health = _wait_health(int(env_cfg["NGINX_PORT"]), env_name, version)
    print(f"[ROLLBACK OK] Контур {env_name} откачен на версию {version}: {json.dumps(health, ensure_ascii=False)}")
    return health


def main() -> int:
    parser = argparse.ArgumentParser(description="Откат контура Bochflix на предыдущую версию")
    parser.add_argument("env", choices=("staging", "production"))
    parser.add_argument("--to", default=None, help="Явная версия релиза (если не указана — откат на previous)")
    parser.add_argument(
        "--deploy-root",
        default=os.getenv("BOCHFLIX_DEPLOY_ROOT", str(Path.home() / ".bochflix-deploy")),
    )
    args = parser.parse_args()
    rollback(args.env, Path(args.deploy_root).expanduser().resolve(), to_version=args.to)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
