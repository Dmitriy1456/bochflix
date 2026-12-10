"""
Единственная точка подключения к FastAPI-приложению Bochflix:

    from recommendations import setup_recommendations
    setup_recommendations(app)

Что делает:
  * регистрирует роутер на `/api/recommendations/*` и `/api/v1/recommendations/*`
    (по умолчанию — целевые `POST /hero-banners`, `POST /for-you`, `POST /events`, `POST /guest-hits`
    и админские `/admin/*` под ролью `Admin`; legacy-полки включаются `expose_legacy_routes=True`);
  * ОБОРАЧИВАЕТ существующий `lifespan` (не заменяя его): после штатного `init_db()`
    инициализирует отдельную `data/recommendations.db` (`CREATE TABLE IF NOT EXISTS`)
    и запускает фоновый планировщик (`REC_SCHEDULER_ENABLED=0` отключает).
"""

from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Callable, Optional, Sequence

from .config import RecommendationConfig
from .scheduler import RecommendationScheduler
from .service import RecommendationService, configure_service, get_service

log = logging.getLogger("bochflix.recommendations")


def setup_recommendations(
    app,
    *,
    prefixes: Sequence[str] = ("/api", "/api/v1"),
    start_scheduler: Optional[bool] = None,
    expose_admin_routes: bool = True,
    expose_legacy_routes: bool = False,
    session_factory: Optional[Callable] = None,
    catalog_session_factory: Optional[Callable] = None,
    users_db_path: Optional[Path] = None,
    cfg: Optional[RecommendationConfig] = None,
) -> Optional[RecommendationService]:
    from .router import build_router  # fastapi импортируется лениво — ядро модуля от него не зависит

    configured: Optional[RecommendationService] = None
    if session_factory is not None:
        configured = RecommendationService(
            session_factory,
            cfg=cfg,
            catalog_session_factory=catalog_session_factory,
            users_db_path=users_db_path,
        )
        configure_service(configured)

    rec_router = build_router(
        expose_admin_routes=expose_admin_routes,
        expose_legacy_routes=expose_legacy_routes,
    )
    for prefix in prefixes:
        app.include_router(rec_router, prefix=prefix)

    if start_scheduler is None:
        start_scheduler = os.getenv("REC_SCHEDULER_ENABLED", "1").strip().lower() in {"1", "true", "yes", "on"}

    original = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan_with_recommendations(application):
        async with original(application) as state:
            scheduler = None
            try:
                svc = get_service()
                svc.ensure_schema()
                if start_scheduler:
                    scheduler = RecommendationScheduler(svc)
                    scheduler.start()
            except Exception:  # рекомендации не должны мешать запуску основного приложения
                log.exception("Не удалось запустить модуль рекомендаций — приложение продолжит работу без него")
            try:
                yield state
            finally:
                if scheduler is not None:
                    await scheduler.stop()

    app.router.lifespan_context = lifespan_with_recommendations
    return configured
