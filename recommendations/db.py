"""
Слой подключений SQLite для изолированной БД рекомендаций (`data/recommendations.db`)
и read-only доступа к каталогу фильмов (`data/cinema.db`) и БД пользователей (`data/users.db`).

Каталог `cinema.db` никогда не модифицируется модулем рекомендаций.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional, Tuple

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from .config import RecommendationConfig

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_RECOMMENDATIONS_DB = PROJECT_ROOT / "data" / "recommendations.db"
DEFAULT_CATALOG_DB = PROJECT_ROOT / "data" / "cinema.db"
DEFAULT_USERS_DB = PROJECT_ROOT / "data" / "users.db"


def _resolve_path(raw: str, fallback: Path) -> Path:
    s = (raw or "").strip()
    if not s:
        return fallback.resolve()
    p = Path(s).expanduser()
    return p.resolve() if p.is_absolute() else (PROJECT_ROOT / p).resolve()


def resolve_recommendations_db_path(cfg: RecommendationConfig) -> Path:
    """Путь к отдельной SQLite БД рекомендаций (создаёт родительский каталог)."""
    target = _resolve_path(cfg.db_path, DEFAULT_RECOMMENDATIONS_DB)
    target.parent.mkdir(parents=True, exist_ok=True)
    return target


def resolve_catalog_db_path(cfg: RecommendationConfig) -> Path:
    """Путь к read-only БД каталога фильмов (`cinema.db`)."""
    if (cfg.catalog_db_path or "").strip():
        return _resolve_path(cfg.catalog_db_path, DEFAULT_CATALOG_DB)
    try:
        from auth.config import get_settings as get_auth_settings

        return Path(get_auth_settings().MOVIES_DB_PATH).resolve()
    except Exception:
        pass
    try:
        from backend.config import settings as backend_settings

        return Path(backend_settings.DB_PATH).resolve()
    except Exception:
        pass
    return DEFAULT_CATALOG_DB.resolve()


def resolve_users_db_path(cfg: RecommendationConfig) -> Optional[Path]:
    """Путь к read-only БД пользователей (`users.db`) для синхронизации этапа A."""
    if not cfg.sync_from_users_db:
        return None
    if (cfg.users_db_path or "").strip():
        return _resolve_path(cfg.users_db_path, DEFAULT_USERS_DB)
    try:
        from auth.config import get_settings as get_auth_settings

        return Path(get_auth_settings().USERS_DB_PATH).resolve()
    except Exception:
        pass
    return DEFAULT_USERS_DB.resolve()


def create_sqlite_session_factory(
    db_path: Path,
    *,
    readonly: bool = False,
    busy_timeout_ms: int = 3000,
) -> Tuple[Engine, sessionmaker]:
    """
    Создаёт SQLAlchemy Engine и sessionmaker для SQLite с едиными PRAGMA проекта.
    При `readonly=True` включает `PRAGMA query_only = ON`, запрещая любые записи.
    """
    resolved = Path(db_path).resolve()
    if not readonly:
        resolved.parent.mkdir(parents=True, exist_ok=True)

    timeout_sec = max(0.5, float(busy_timeout_ms) / 1000.0)
    engine = create_engine(
        f"sqlite:///{resolved}",
        echo=False,
        connect_args={"check_same_thread": False, "timeout": timeout_sec},
        pool_size=5,
        max_overflow=10,
        pool_timeout=5,
    )

    @event.listens_for(engine, "connect")
    def _configure_pragmas(dbapi_conn, _connection_record):
        cursor = dbapi_conn.cursor()
        try:
            cursor.execute(f"PRAGMA busy_timeout = {int(busy_timeout_ms)};")
            if readonly:
                cursor.execute("PRAGMA query_only = ON;")
            else:
                cursor.execute("PRAGMA journal_mode = WAL;")
                cursor.execute("PRAGMA synchronous = NORMAL;")
            cursor.execute("PRAGMA temp_store = MEMORY;")
        finally:
            cursor.close()

    factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    return engine, factory
