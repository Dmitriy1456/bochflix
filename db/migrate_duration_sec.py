#!/usr/bin/env python3
"""Идемпотентная миграция добавления и заполнения колонки duration_sec в таблице movies."""

from __future__ import annotations

import argparse
import contextlib
import logging
import os
import re
import shutil
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from dotenv import load_dotenv

logger = logging.getLogger("cinema.db.migrate_duration_sec")

BASE_DIR = Path(__file__).resolve().parent.parent

_DURATION_PATTERN = re.compile(
    r"^\s*"
    r"(?:(?P<hours>\d+)\s*ч(?:ас(?:а|ов)?)?\.?)?"
    r"\s*"
    r"(?:(?P<minutes>\d+)\s*мин(?:ут[аы]?)?\.?)?"
    r"\s*"
    r"(?:(?P<seconds>\d+)\s*сек(?:унд[аы]?)?\.?)?"
    r"\s*$",
    re.IGNORECASE,
)


def parse_duration_to_sec(raw: Any) -> Optional[int]:
    """Преобразует текстовую длительность ('1 ч 55 мин', '55 мин', '2 ч') в секунды.

    Возвращает None, если строку невозможно однозначно разобрать.
    """
    if raw is None:
        return None
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw if raw >= 0 else None

    text = str(raw).strip()
    if not text:
        return None

    match = _DURATION_PATTERN.match(text)
    if not match:
        return None

    hours_raw = match.group("hours")
    minutes_raw = match.group("minutes")
    seconds_raw = match.group("seconds")
    if hours_raw is None and minutes_raw is None and seconds_raw is None:
        return None

    hours = int(hours_raw) if hours_raw is not None else 0
    minutes = int(minutes_raw) if minutes_raw is not None else 0
    seconds = int(seconds_raw) if seconds_raw is not None else 0
    total = hours * 3600 + minutes * 60 + seconds
    return total if total >= 0 else None


def resolve_movies_db_path(explicit_path: Optional[Path | str] = None) -> Path:
    """Определяет путь к БД фильмов из аргумента, MOVIES_DB_PATH или значения по умолчанию."""
    if explicit_path is not None:
        return Path(explicit_path).expanduser().resolve()
    load_dotenv(BASE_DIR / ".env", override=False)
    env_path = os.getenv("MOVIES_DB_PATH")
    if env_path:
        p = Path(env_path)
        return p if p.is_absolute() else (BASE_DIR / p).resolve()
    return (BASE_DIR / "data" / "cinema.db").resolve()


def backup_database(db_path: Path) -> Path:
    """Создает резервную копию файла БД перед миграцией."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%SZ")
    backup_path = db_path.parent / f"{db_path.name}.backup_duration_{stamp}"
    counter = 1
    while backup_path.exists():
        backup_path = db_path.parent / f"{db_path.name}.backup_duration_{stamp}_{counter}"
        counter += 1
    shutil.copy2(db_path, backup_path)
    logger.info("Backup created: %s", backup_path)
    return backup_path


def migrate_duration_sec(db_path: Optional[Path | str] = None) -> Dict[str, Any]:
    """Выполняет идемпотентную миграцию колонки duration_sec в таблице movies.

    Порядок:
    1. Создаёт резервную копию файла БД.
    2. Проверяет наличие колонки duration_sec и добавляет её при отсутствии.
    3. Заполняет duration_sec из текстовой колонки duration (текстовое поле не удаляется).
    4. Возвращает отчёт со списком строк, которые не удалось разобрать.
    """
    target_path = resolve_movies_db_path(db_path)
    if not target_path.is_file():
        raise FileNotFoundError(f"Movies database not found: {target_path}")

    backup_path = backup_database(target_path)
    column_added = False
    updated_count = 0
    unparsed_rows: List[Dict[str, Any]] = []

    with contextlib.closing(sqlite3.connect(str(target_path), timeout=30.0)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")

        table_row = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'movies'"
        ).fetchone()
        if table_row is None:
            raise RuntimeError(f"Table 'movies' does not exist in {target_path}")

        cols = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(movies)").fetchall()
        }
        if "duration_sec" not in cols:
            conn.execute("ALTER TABLE movies ADD COLUMN duration_sec INTEGER DEFAULT NULL;")
            conn.commit()
            column_added = True
            logger.info("Added column 'duration_sec' to table 'movies'")
        else:
            logger.info("Column 'duration_sec' already exists in table 'movies'")

        rows = conn.execute(
            "SELECT id, pnr, title, duration FROM movies WHERE duration_sec IS NULL"
        ).fetchall()

        for row in rows:
            parsed = parse_duration_to_sec(row["duration"])
            if parsed is None:
                unparsed_rows.append(
                    {
                        "id": row["id"],
                        "pnr": row["pnr"],
                        "title": row["title"],
                        "duration": row["duration"],
                    }
                )
                continue

            conn.execute(
                "UPDATE movies SET duration_sec = ? WHERE id = ?",
                (parsed, row["id"]),
            )
            updated_count += 1

        conn.commit()

    logger.info(
        "Migration finished: column_added=%s updated=%d unparsed=%d",
        column_added,
        updated_count,
        len(unparsed_rows),
    )
    if unparsed_rows:
        logger.warning("Unparsed duration rows: %s", unparsed_rows)

    return {
        "db_path": str(target_path),
        "backup_path": str(backup_path),
        "column_added": column_added,
        "updated_count": updated_count,
        "unparsed_rows": unparsed_rows,
    }


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    parser = argparse.ArgumentParser(
        description="Idempotent migration adding movies.duration_sec from text duration."
    )
    parser.add_argument(
        "--db",
        type=Path,
        default=None,
        help="Path to SQLite movies DB (defaults to MOVIES_DB_PATH or ./data/cinema.db).",
    )
    args = parser.parse_args()

    result = migrate_duration_sec(args.db)
    logger.info(
        "Report: updated=%d, unparsed=%d, backup=%s",
        result["updated_count"],
        len(result["unparsed_rows"]),
        result["backup_path"],
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
