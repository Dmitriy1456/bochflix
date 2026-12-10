#!/usr/bin/env python3
"""Идемпотентный скрипт регистрации файлов шортов из media/shorts/ по шаблону {movie_id}_{номер}.mp4."""

from __future__ import annotations

import argparse
import re
import sqlite3
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from auth.config import get_settings
from user_data.db import open_connection, to_utc_iso, utc_now
from user_data.shorts_config import get_media_dir
from user_data.shorts_db import init_shorts_movies_db, invalidate_shorts_feed_cache, validate_short_path_format

_FILENAME_MP4_RE = re.compile(r"^([1-9]\d*)_(\d+)\.mp4$", re.IGNORECASE)
_FILENAME_MP4_WEBM_RE = re.compile(r"^([1-9]\d*)_(\d+)\.(?:mp4|webm)$", re.IGNORECASE)


def register_shorts_from_directory(
    media_dir: Optional[Path] = None,
    movies_db_path: Optional[Path] = None,
    dry_run: bool = False,
    include_webm: bool = False,
) -> Dict[str, Any]:
    """Сканирует media/shorts/ и регистрирует новые шорты вида {movie_id}_{номер}.mp4."""
    settings = get_settings()
    resolved_media = (media_dir or get_media_dir()).resolve()
    shorts_dir = resolved_media / "shorts"
    db_path = Path(movies_db_path or settings.MOVIES_DB_PATH).resolve()

    report: Dict[str, Any] = {
        "scanned": 0,
        "registered": 0,
        "skipped_existing": 0,
        "skipped_invalid_name": 0,
        "skipped_missing_movie": 0,
        "registered_paths": [],
        "missing_movie_files": [],
    }

    if not shorts_dir.is_dir() or not db_path.is_file():
        return report

    if movies_db_path is None:
        init_shorts_movies_db(settings)
    else:
        custom_settings = settings.model_copy(update={"MOVIES_DB_PATH": db_path})
        init_shorts_movies_db(custom_settings)

    pattern = _FILENAME_MP4_WEBM_RE if include_webm else _FILENAME_MP4_RE
    candidates: List[Tuple[int, int, str, Path]] = []

    for entry in sorted(shorts_dir.iterdir(), key=lambda p: p.name):
        if not entry.is_file():
            continue
        report["scanned"] += 1
        match = pattern.match(entry.name)
        if not match:
            report["skipped_invalid_name"] += 1
            continue
        movie_id = int(match.group(1))
        seq_num = int(match.group(2))
        shorts_path = validate_short_path_format(f"/media/shorts/{entry.name}")
        candidates.append((movie_id, seq_num, shorts_path, entry))

    if not candidates:
        return report

    candidates.sort(key=lambda item: (item[0], item[1], item[2]))
    now_iso = to_utc_iso(utc_now())

    with open_connection(db_path, settings.SQLITE_BUSY_TIMEOUT_MS, readonly=False) as conn:
        existing_movies = {
            int(r["id"])
            for r in conn.execute("SELECT id FROM movies").fetchall()
        }
        existing_paths = {
            str(r["shorts_path"])
            for r in conn.execute("SELECT shorts_path FROM Shorts").fetchall()
        }

        if not dry_run:
            conn.execute("BEGIN IMMEDIATE;")
        try:
            for movie_id, _seq_num, shorts_path, _entry in candidates:
                if shorts_path in existing_paths:
                    report["skipped_existing"] += 1
                    continue
                if movie_id not in existing_movies:
                    report["skipped_missing_movie"] += 1
                    report["missing_movie_files"].append(shorts_path)
                    continue
                if not dry_run:
                    conn.execute(
                        "INSERT INTO Shorts (movie_id, shorts_path, created_at) VALUES (?, ?, ?)",
                        (movie_id, shorts_path, now_iso),
                    )
                existing_paths.add(shorts_path)
                report["registered"] += 1
                report["registered_paths"].append(shorts_path)
            if not dry_run:
                conn.commit()
        except sqlite3.Error:
            if not dry_run:
                conn.rollback()
            raise

    if report["registered"] > 0 and not dry_run:
        if movies_db_path is None:
            invalidate_shorts_feed_cache(settings)
        else:
            invalidate_shorts_feed_cache(settings.model_copy(update={"MOVIES_DB_PATH": db_path}))

    return report


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Регистрация файлов шортов из media/shorts/ в БД фильмов")
    parser.add_argument("--media-dir", type=Path, default=None, help="Путь к каталогу media")
    parser.add_argument("--movies-db", type=Path, default=None, help="Путь к SQLite БД фильмов")
    parser.add_argument("--dry-run", action="store_true", help="Проверить без записи в БД")
    parser.add_argument("--include-webm", action="store_true", help="Также регистрировать .webm файлы")
    args = parser.parse_args(argv)

    rep = register_shorts_from_directory(
        media_dir=args.media_dir,
        movies_db_path=args.movies_db,
        dry_run=args.dry_run,
        include_webm=args.include_webm,
    )
    print(
        f"Отчёт регистрации шортов (dry_run={args.dry_run}): "
        f"просмотрено={rep['scanned']}, "
        f"зарегистрировано={rep['registered']}, "
        f"пропущено (уже в БД)={rep['skipped_existing']}, "
        f"пропущено (неподходящее имя)={rep['skipped_invalid_name']}, "
        f"пропущено (фильм не найден)={rep['skipped_missing_movie']}"
    )
    for path in rep["registered_paths"]:
        print(f"  + {path}")
    for path in rep["missing_movie_files"]:
        print(f"  ! фильм не найден для {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
