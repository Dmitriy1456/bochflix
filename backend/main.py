"""
Главная точка входа FastAPI приложения для кинохостинга.
Настраивает CORS, маршруты, защитные middleware, статическую отдачу и инициализацию БД.
"""

import asyncio
import json
import logging
import sqlite3
import sys
from contextlib import asynccontextmanager
from pathlib import Path

# Обеспечиваем корректный импорт при прямом запуске `python backend/main.py`
BASE_DIR_PATH = Path(__file__).resolve().parent.parent
if str(BASE_DIR_PATH) not in sys.path:
    sys.path.insert(0, str(BASE_DIR_PATH))

from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text as sa_text
from sqlalchemy.exc import OperationalError as SQLAlchemyOperationalError
import uvicorn

try:
    from .config import settings, BASE_DIR
    from .database import init_db, SessionLocal
    from .routes.movies import router as movies_router
    from .utils.metrics import MetricsMiddleware, runtime_metrics
    from .utils.rating_sync import run_rating_sync_job
except ImportError:
    from backend.config import settings, BASE_DIR
    from backend.database import init_db, SessionLocal
    from backend.routes.movies import router as movies_router
    from backend.utils.metrics import MetricsMiddleware, runtime_metrics
    from backend.utils.rating_sync import run_rating_sync_job
from auth.admin_db import init_admin_db
from auth.admin_router import router as admin_auth_module_router
from auth.config import get_settings as get_auth_settings
from auth.dependencies import get_current_uid
from auth.router import router as auth_module_router
from backend.routes.admin import router as admin_api_router
from recommendations import setup_recommendations
from user_data.android_instrument import VideoFileNotFoundError, resolve_android_video_path
from user_data.router import router as user_data_router


class _BodyTooLargeError(Exception):
    pass


class MaxBodySizeMiddleware:
    """ASGI middleware: ограничивает размер тела запроса (Content-Length и streaming/chunked) до парсинга."""

    def __init__(self, app):
        self.app = app

    @staticmethod
    def _limit_for_path(path: str) -> int:
        auth_cfg = get_auth_settings()
        if (
            path.startswith("/auth/")
            or path.startswith("/api/auth/")
            or path.startswith("/api/v1/auth/")
            or path.startswith("/admin/auth/")
        ):
            return auth_cfg.AUTH_MAX_BODY_BYTES
        if path.startswith("/admin/api/uploads/"):
            return 16 * 1024 * 1024
        if path.startswith("/api/") or path.startswith("/admin/api/"):
            return auth_cfg.API_MAX_BODY_BYTES
        return auth_cfg.AUTH_MAX_BODY_BYTES

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        method = scope.get("method", "GET").upper()
        if method in ("GET", "HEAD", "OPTIONS"):
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "/")
        max_bytes = self._limit_for_path(path)
        headers = {k.lower(): v for k, v in scope.get("headers", [])}
        cl_raw = headers.get(b"content-length")
        if cl_raw is not None:
            try:
                if int(cl_raw.decode("ascii")) > max_bytes:
                    await self._send_413(send)
                    return
            except (ValueError, UnicodeDecodeError):
                pass

        # Стримим чанки загрузки напрямую без буферизации всего тела в RAM middleware
        if method == "PUT" and path.startswith("/admin/api/uploads/") and "/chunk/" in path:
            await self.app(scope, receive, send)
            return

        # Буферизуем поток тела до max_bytes + 1 байт до передачи в FastAPI,
        # чтобы chunked-потоки без Content-Length тоже отсекались с 413, а не 400.
        chunks = []
        total_bytes = 0
        more_body = True
        while more_body:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            if message["type"] != "http.request":
                continue
            chunk = message.get("body", b"")
            if chunk:
                total_bytes += len(chunk)
                if total_bytes > max_bytes:
                    await self._send_413(send)
                    return
                chunks.append(chunk)
            more_body = bool(message.get("more_body", False))

        buffered_body = b"".join(chunks)
        body_sent = False

        async def replay_receive():
            nonlocal body_sent
            if not body_sent:
                body_sent = True
                return {"type": "http.request", "body": buffered_body, "more_body": False}
            return await receive()

        await self.app(scope, replay_receive, send)

    @staticmethod
    async def _send_413(send) -> None:
        payload = json.dumps(
            {
                "detail": {
                    "code": "payload_too_large",
                    "message": "Request body exceeds allowed size limit",
                }
            }
        ).encode("utf-8")
        await send(
            {
                "type": "http.response.start",
                "status": 413,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(payload)).encode("ascii")),
                    (b"cache-control", b"no-store"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": payload})


logger = logging.getLogger("bochflix.main")


async def _rating_sync_worker() -> None:
    """Фоновый цикл периодического обновления рейтингов (по умолчанию раз в 24 часа)."""
    # Небольшая задержка при старте, чтобы не тормозить запуск сервера и не дергать сеть в тестах
    await asyncio.sleep(5)
    check_interval = min(max(float(settings.RATING_SYNC_INTERVAL_HOURS) * 3600.0, 60.0), 3600.0)
    while True:
        try:
            if settings.OMDB_API_KEY.strip():
                stats = await asyncio.to_thread(run_rating_sync_job)
                if stats.get("updated") or stats.get("failed"):
                    logger.info(
                        "Синхронизация рейтингов OMDb: updated=%s, failed=%s, skipped=%s",
                        stats.get("updated", 0),
                        stats.get("failed", 0),
                        stats.get("skipped", 0),
                    )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Сбой фоновой задачи синхронизации рейтингов")
        await asyncio.sleep(check_interval)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Жизненный цикл приложения: инициализация БД и фоновая синхронизация рейтингов."""
    init_db()
    init_admin_db(get_auth_settings())
    sync_task: asyncio.Task | None = None
    if settings.RATING_SYNC_ENABLED:
        sync_task = asyncio.create_task(_rating_sync_worker())
    try:
        yield
    finally:
        if sync_task is not None:
            sync_task.cancel()
            try:
                await sync_task
            except asyncio.CancelledError:
                pass


app = FastAPI(
    title=settings.APP_NAME,
    version=settings.VERSION,
    description="Backend API для кинохостинга: каталоги, треки, промо-слайдеры.",
    docs_url="/docs",
    redoc_url="/redoc",
    lifespan=lifespan,
)

app.add_middleware(MetricsMiddleware)
app.add_middleware(MaxBodySizeMiddleware)

# Настройка CORS Middleware для беспрепятственных запросов с фронтенда
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_origin_regex=r"^http://(?:localhost|127\.0\.0\.1|192\.168\.\d+\.\d+|10\.\d+\.\d+\.\d+|172\.(?:1[6-9]|2\d|3[01])\.\d+\.\d+)(?::\d+)?$",
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization", "Accept", "Origin"],
)


def _db_busy_response() -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content={
            "detail": {
                "code": "db_busy",
                "message": "Database is temporarily busy, please retry",
            }
        },
        headers={"Retry-After": "1"},
    )


@app.exception_handler(sqlite3.OperationalError)
async def sqlite_operational_error_handler(request: Request, exc: sqlite3.OperationalError):
    msg = str(exc).lower()
    if "locked" in msg or "busy" in msg:
        return _db_busy_response()
    raise exc


@app.exception_handler(SQLAlchemyOperationalError)
async def sqlalchemy_operational_error_handler(request: Request, exc: SQLAlchemyOperationalError):
    msg = str(exc).lower()
    if "locked" in msg or "busy" in msg:
        return _db_busy_response()
    raise exc


# Подключение маршрутов API (поддерживаем оба префикса: /api и /api/v1)
app.include_router(movies_router, prefix="/api")
app.include_router(movies_router, prefix="/api/v1")
app.include_router(user_data_router, prefix="/api")
app.include_router(auth_module_router, prefix="/auth")
app.include_router(admin_auth_module_router, prefix="/admin/auth")
app.include_router(admin_api_router, prefix="/admin/api")
setup_recommendations(app)


# Прямой доступ к полным фильмам через /media/video/ закрыт
@app.api_route("/media/video/{file_path:path}", methods=["GET", "HEAD"], include_in_schema=False)
def block_direct_media_video(file_path: str):
    """Запрещает обход защиты /movie/video/ через статический маршрут /media/video/."""
    raise HTTPException(status_code=404, detail="Not Found")


# Раздача статики для режима разработки (постеры, баннеры, трейлеры)
if settings.MEDIA_DIR.exists():
    app.mount("/media", StaticFiles(directory=str(settings.MEDIA_DIR)), name="media")

# Защищённая раздача видео по пути /movie/video/ при прямой работе без Nginx (в т.ч. для Android)
@app.api_route("/movie/video/{file_path:path}", methods=["GET", "HEAD"], include_in_schema=False)
async def stream_protected_movie_video(file_path: str, uid: str = Depends(get_current_uid)):
    """Асинхронно отдаёт видеофайл фильма/серии только авторизованному пользователю."""
    try:
        target = await resolve_android_video_path(settings.MEDIA_DIR, file_path)
    except VideoFileNotFoundError:
        raise HTTPException(status_code=404, detail="Video not found")
    return FileResponse(target, headers={"Cache-Control": "private, no-store"})

# Также монтируем папку IMAGES из фронтенда для удобства локального тестирования
frontend_images_dir = BASE_DIR / "front-end" / "IMAGES"
if frontend_images_dir.exists():
    app.mount("/images", StaticFiles(directory=str(frontend_images_dir)), name="images")


@app.get("/", summary="Корневой статус API")
def root():
    return {
        "status": "online",
        "service": settings.APP_NAME,
        "version": settings.VERSION,
        "docs_url": "/docs",
        "endpoints": {
            "movies": "/api/v1/movies",
            "banners": "/api/v1/banners",
            "auth": "/auth",
            "recommendations": "/api/v1/recommendations",
        },
    }


@app.get("/health", summary="Проверка работоспособности")
def health():
    db_ok = False
    try:
        with SessionLocal() as db:
            db.execute(sa_text("SELECT 1"))
            db_ok = True
    except Exception:
        db_ok = False
    snap = runtime_metrics.snapshot(
        env=settings.APP_ENV,
        release_version=settings.RELEASE_VERSION,
    )
    return {
        "status": "ok" if db_ok else "degraded",
        "env": settings.APP_ENV,
        "version": settings.RELEASE_VERSION,
        "db_ok": db_ok,
        "uptime_sec": snap["uptime_sec"],
    }


@app.get("/metrics", summary="Метрики производительности и ошибок сервиса")
def metrics(format: str = "json"):
    if format.lower() in ("prom", "prometheus"):
        return PlainTextResponse(
            runtime_metrics.to_prometheus(
                env=settings.APP_ENV,
                release_version=settings.RELEASE_VERSION,
            ),
            media_type="text/plain; version=0.0.4; charset=utf-8",
        )
    return runtime_metrics.snapshot(
        env=settings.APP_ENV,
        release_version=settings.RELEASE_VERSION,
    )


def run():
    """Запуск Uvicorn сервера."""
    uvicorn.run(
        "backend.main:app",
        host=settings.HOST,
        port=settings.PORT,
        reload=settings.DEBUG,
        proxy_headers=True,
        forwarded_allow_ips="127.0.0.1",
        timeout_keep_alive=30,
        limit_concurrency=200,
    )


if __name__ == "__main__":
    run()
