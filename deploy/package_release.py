#!/usr/bin/env python3
"""Сборка версионированного воспроизводимого релизного артефакта Bochflix.

Упаковывает только код приложения и его зависимости (requirements.txt, RELEASE_VERSION),
строго исключая e2e/, tests/, auth/tests/, .git/, .env, data/, docs/ и screenshots/.
Формирует:
  - bochflix-<version>.tar.gz
  - bochflix-<version>.tar.gz.sha256
  - bochflix-<version>.release.json
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tarfile
from typing import List


REPO_ROOT = Path(__file__).resolve().parent.parent

INCLUDE_DIRS = (
    "auth",
    "backend",
    "user_data",
    "recommendations",
    "db",
    "front-end",
    "deploy/snippets",
    "scripts",
)

INCLUDE_FILES = (
    "requirements.txt",
    "run_server.py",
    "manage_db.py",
    "deploy/nginx.conf",
    "deploy/nginx.tls.conf.example",
    "deploy/deploy_env.py",
    "deploy/rollback_env.py",
    "deploy/monitor.py",
)

EXCLUDED_PARTS = {
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    "tests",
    "e2e",
    ".git",
    ".DS_Store",
}


def _git_short_sha() -> str:
    try:
        return (
            subprocess.check_output(
                ["git", "rev-parse", "--short=7", "HEAD"],
                cwd=str(REPO_ROOT),
                stderr=subprocess.DEVNULL,
            )
            .decode("utf-8")
            .strip()
        )
    except Exception:
        return "nogit00"


def _is_excluded(rel_path: Path) -> bool:
    for part in rel_path.parts:
        if part in EXCLUDED_PARTS:
            return True
    if rel_path.suffix in (".pyc", ".pyo", ".db", ".sqlite", ".log"):
        return True
    if rel_path.name == ".env":
        return True
    return False


def _collect_files() -> List[Path]:
    collected: List[Path] = []
    for rel_dir in INCLUDE_DIRS:
        base = REPO_ROOT / rel_dir
        if not base.exists():
            continue
        for p in sorted(base.rglob("*")):
            if not p.is_file():
                continue
            rel = p.relative_to(REPO_ROOT)
            if _is_excluded(rel):
                continue
            collected.append(rel)

    for rel_file in INCLUDE_FILES:
        p = REPO_ROOT / rel_file
        if p.is_file():
            rel = p.relative_to(REPO_ROOT)
            if rel not in collected:
                collected.append(rel)

    return sorted(set(collected))


def package_release(version: str, out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    archive_path = out_dir / f"bochflix-{version}.tar.gz"
    sha_path = out_dir / f"bochflix-{version}.tar.gz.sha256"
    meta_path = out_dir / f"bochflix-{version}.release.json"

    files = _collect_files()
    # Гарантия: e2e/ и tests/ никогда не попадают в поставляемую сборку
    for rel in files:
        assert "e2e" not in rel.parts, f"Запрещённый путь e2e в релизе: {rel}"
        assert "tests" not in rel.parts, f"Запрещённый путь tests в релизе: {rel}"

    with tarfile.open(archive_path, "w:gz") as tar:
        for rel in files:
            tar.add(REPO_ROOT / rel, arcname=str(rel))

        ver_bytes = (version + "\n").encode("utf-8")
        info = tarfile.TarInfo(name="RELEASE_VERSION")
        info.size = len(ver_bytes)
        info.mtime = int(datetime.now(timezone.utc).timestamp())
        tar.addfile(info, io.BytesIO(ver_bytes))

    digest = hashlib.sha256(archive_path.read_bytes()).hexdigest()
    sha_path.write_text(f"{digest}  {archive_path.name}\n", encoding="utf-8")

    meta = {
        "version": version,
        "git_sha": _git_short_sha(),
        "built_at_utc": datetime.now(timezone.utc).isoformat(),
        "archive": archive_path.name,
        "sha256": digest,
        "files_count": len(files) + 1,
        "e2e_excluded": True,
        "tests_excluded": True,
    }
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(meta, ensure_ascii=False, indent=2))
    return archive_path


def main() -> int:
    parser = argparse.ArgumentParser(description="Сборка версионированного релиза Bochflix")
    parser.add_argument(
        "--version",
        default=None,
        help="Версия релиза (по умолчанию v1.1.<run_number>-<git_sha>)",
    )
    parser.add_argument(
        "--out-dir",
        default=os.getenv("BOCHFLIX_ARTIFACTS_DIR", str(Path.home() / ".bochflix-deploy" / "artifacts")),
        help="Каталог для хранения собранных артефактов",
    )
    args = parser.parse_args()

    run_num = os.getenv("GITHUB_RUN_NUMBER") or os.getenv("FORGEJO_RUN_NUMBER") or "0"
    version = args.version or f"v1.1.{run_num}-{_git_short_sha()}"
    package_release(version, Path(args.out_dir).expanduser().resolve())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
