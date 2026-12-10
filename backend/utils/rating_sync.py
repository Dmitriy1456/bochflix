"""
Синхронизация рейтингов фильмов и сериалов через OMDb API (данные IMDb).

Принцип отказоустойчивости:
- Существующая оценка `movie.rating` обновляется ТОЛЬКО при получении
  корректного числового значения в диапазоне [0.0, 10.0].
- При любой ошибке сети, таймауте, лимите API, невалидном JSON или `N/A`
  прежнее значение `movie.rating` сохраняется без изменений, а причина
  фиксируется в `movie.rating_last_error` и в логах (без утечки API-ключа).
"""

from __future__ import annotations

import logging
import math
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

import httpx
from sqlalchemy.orm import Session

from backend.config import settings
from backend.database import SessionLocal
from backend.models import Movie

logger = logging.getLogger("bochflix.rating_sync")

_IMDB_ID_PATTERN = re.compile(r"(tt\d{6,12})", re.IGNORECASE)
_YEAR_PATTERN = re.compile(r"^\s*(\d{4})(?:\s*[–—-]\s*(?:\d{4})?)?\s*$")
_API_KEY_URL_PATTERN = re.compile(r"([?&]apikey=)[^&\s]+", re.IGNORECASE)


@dataclass(frozen=True)
class OmdbCandidate:
    """Кандидат из поиска OMDb API."""

    imdb_id: str
    title: str
    year: str
    media_type: str


@dataclass(frozen=True)
class OmdbLookupResult:
    """Результат запроса конкретного фильма/сериала в OMDb API."""

    ok: bool
    rating: Optional[float] = None
    year: Optional[int] = None
    imdb_id: Optional[str] = None
    title: Optional[str] = None
    error: Optional[str] = None


def utc_now() -> datetime:
    """Текущее время UTC с tzinfo."""
    return datetime.now(timezone.utc)


def utc_now_iso() -> str:
    """Текущая метка времени UTC в формате ISO 8601."""
    return utc_now().strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def parse_iso_utc(raw: Optional[str]) -> Optional[datetime]:
    """Безопасный парсинг ISO 8601 строки в UTC datetime."""
    if not raw or not str(raw).strip():
        return None
    s = str(raw).strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def extract_imdb_id(raw: Optional[str]) -> Optional[str]:
    """
    Извлекает и нормализует IMDb ID (формат `tt1234567`) из строки или URL IMDb.
    Возвращает None, если строка пустая или не содержит корректный IMDb ID.
    """
    if not raw:
        return None
    s = str(raw).strip()
    if not s:
        return None
    # Если передан URL вида https://www.imdb.com/title/tt0468569/...
    match = _IMDB_ID_PATTERN.search(s)
    if not match:
        return None
    # Если передана не ссылка, проверяем, что в строке нет лишнего мусора кроме tt+цифры
    candidate = match.group(1).lower()
    if s.lower() == candidate or "imdb.com" in s.lower():
        return candidate
    return None


def _sanitize_error(msg: str, api_key: Optional[str] = None) -> str:
    """Удаляет секретный apikey из текста ошибок и URL перед логированием/записью в БД."""
    cleaned = _API_KEY_URL_PATTERN.sub(r"\1***", str(msg))
    if api_key:
        cleaned = cleaned.replace(api_key, "***")
    return cleaned[:500]


def _parse_rating_value(raw_rating: Any) -> Optional[float]:
    """Парсит `imdbRating` в float [0.0, 10.0], отсекая 'N/A' и нечисловые значения."""
    if raw_rating is None:
        return None
    s = str(raw_rating).strip()
    if not s or s.upper() == "N/A":
        return None
    try:
        val = float(s.replace(",", "."))
    except ValueError:
        return None
    if not math.isfinite(val) or val < 0.0 or val > 10.0:
        return None
    return round(val, 1)


def _parse_year_value(raw_year: Any) -> Optional[int]:
    """Парсит `Year` (например '2015', '2008–2013', '2026–') в целое 1888..2100."""
    if raw_year is None or isinstance(raw_year, bool):
        return None
    s = str(raw_year).strip()
    if not s or s.upper() == "N/A":
        return None
    match = _YEAR_PATTERN.match(s)
    if not match:
        return None
    year_int = int(match.group(1))
    if 1888 <= year_int <= 2100:
        return year_int
    return None


def _request_omdb_json(
    params: Dict[str, str],
    *,
    api_key: str,
    api_url: str,
    timeout: float,
    client: Optional[httpx.Client] = None,
    max_retries: int = 1,
    retry_delay: float = 0.5,
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """
    Выполняет GET-запрос к OMDb API с коротким таймаутом и повтором на временных сбоях.
    Возвращает (json_dict, error_message).
    """
    query = {**params, "apikey": api_key}
    own_client = client is None
    http_client = client or httpx.Client(timeout=timeout, follow_redirects=True)
    try:
        last_error = "Неизвестная ошибка OMDb API"
        for attempt in range(max_retries + 1):
            try:
                resp = http_client.get(api_url, params=query, timeout=timeout)
            except httpx.HTTPError as exc:
                last_error = _sanitize_error(f"Сетевая ошибка OMDb: {exc}", api_key)
                if attempt < max_retries:
                    time.sleep(retry_delay)
                    continue
                return None, last_error

            if resp.status_code == 429 or resp.status_code >= 500:
                last_error = f"OMDb вернул HTTP {resp.status_code}"
                if attempt < max_retries:
                    time.sleep(retry_delay)
                    continue
                return None, last_error

            if resp.status_code != 200:
                return None, _sanitize_error(f"OMDb вернул HTTP {resp.status_code}", api_key)

            try:
                data = resp.json()
            except ValueError:
                return None, "OMDb вернул некорректный JSON"

            if not isinstance(data, dict):
                return None, "OMDb вернул неожиданный формат ответа"

            return data, None
        return None, last_error
    finally:
        if own_client:
            http_client.close()


def fetch_omdb_by_id(
    imdb_id: str,
    *,
    api_key: Optional[str] = None,
    api_url: Optional[str] = None,
    timeout: Optional[float] = None,
    client: Optional[httpx.Client] = None,
    retry_delay: float = 0.5,
) -> OmdbLookupResult:
    """Запрашивает рейтинг конкретного фильма/сериала по его IMDb ID (`tt...`)."""
    clean_id = extract_imdb_id(imdb_id)
    if not clean_id:
        return OmdbLookupResult(ok=False, error="Некорректный IMDb ID")

    resolved_key = (api_key if api_key is not None else settings.OMDB_API_KEY).strip()
    if not resolved_key:
        return OmdbLookupResult(ok=False, imdb_id=clean_id, error="Не задан OMDB_API_KEY")

    resolved_url = (api_url or settings.OMDB_API_URL).strip()
    resolved_timeout = float(timeout if timeout is not None else settings.RATING_HTTP_TIMEOUT_SECONDS)

    data, req_err = _request_omdb_json(
        {"i": clean_id},
        api_key=resolved_key,
        api_url=resolved_url,
        timeout=resolved_timeout,
        client=client,
        retry_delay=retry_delay,
    )
    if req_err or data is None:
        return OmdbLookupResult(ok=False, imdb_id=clean_id, error=req_err or "Пустой ответ OMDb")

    if str(data.get("Response", "")).lower() != "true":
        api_err = str(data.get("Error") or "OMDb вернул Response=False")
        return OmdbLookupResult(ok=False, imdb_id=clean_id, error=_sanitize_error(api_err, resolved_key))

    rating_val = _parse_rating_value(data.get("imdbRating"))
    year_val = _parse_year_value(data.get("Year"))
    canonical_id = extract_imdb_id(data.get("imdbID")) or clean_id

    if rating_val is None:
        return OmdbLookupResult(
            ok=False,
            rating=None,
            year=year_val,
            imdb_id=canonical_id,
            title=data.get("Title"),
            error="Рейтинг IMDb отсутствует (N/A)",
        )

    return OmdbLookupResult(
        ok=True,
        rating=rating_val,
        year=year_val,
        imdb_id=canonical_id,
        title=data.get("Title"),
        error=None,
    )


def search_omdb(
    query: str,
    *,
    is_series: Optional[bool] = None,
    api_key: Optional[str] = None,
    api_url: Optional[str] = None,
    timeout: Optional[float] = None,
    client: Optional[httpx.Client] = None,
    limit: int = 5,
    retry_delay: float = 0.5,
) -> Tuple[List[OmdbCandidate], Optional[str]]:
    """Ищет фильмы/сериалы в OMDb по названию (на английском) для интерактивного выбора."""
    clean_query = (query or "").strip()
    if not clean_query:
        return [], "Пустой поисковый запрос"

    resolved_key = (api_key if api_key is not None else settings.OMDB_API_KEY).strip()
    if not resolved_key:
        return [], "Не задан OMDB_API_KEY"

    resolved_url = (api_url or settings.OMDB_API_URL).strip()
    resolved_timeout = float(timeout if timeout is not None else settings.RATING_HTTP_TIMEOUT_SECONDS)

    params: Dict[str, str] = {"s": clean_query}
    if is_series is True:
        params["type"] = "series"
    elif is_series is False:
        params["type"] = "movie"

    data, req_err = _request_omdb_json(
        params,
        api_key=resolved_key,
        api_url=resolved_url,
        timeout=resolved_timeout,
        client=client,
        retry_delay=retry_delay,
    )
    if req_err or data is None:
        return [], req_err or "Пустой ответ OMDb"

    if str(data.get("Response", "")).lower() != "true":
        return [], _sanitize_error(str(data.get("Error") or "Ничего не найдено"), resolved_key)

    raw_items = data.get("Search") or []
    candidates: List[OmdbCandidate] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        cid = extract_imdb_id(item.get("imdbID"))
        if not cid:
            continue
        candidates.append(
            OmdbCandidate(
                imdb_id=cid,
                title=str(item.get("Title") or ""),
                year=str(item.get("Year") or ""),
                media_type=str(item.get("Type") or ""),
            )
        )
        if len(candidates) >= limit:
            break

    return candidates, None


def is_rating_stale(
    movie: Movie,
    *,
    max_age_hours: float = 24.0,
    now: Optional[datetime] = None,
) -> bool:
    """Возвращает True, если рейтинг или год ещё не обновлялись или устарели."""
    if movie.rating is None:
        return True
    if movie.year is None and not movie.rating_last_error:
        return True
    updated_dt = parse_iso_utc(movie.rating_updated_at)
    if updated_dt is None:
        return True
    ref_now = now or utc_now()
    return (ref_now - updated_dt) >= timedelta(hours=max_age_hours)


def sync_movie_rating(
    db: Session,
    movie: Movie,
    *,
    api_key: Optional[str] = None,
    api_url: Optional[str] = None,
    timeout: Optional[float] = None,
    client: Optional[httpx.Client] = None,
    retry_delay: float = 0.5,
) -> str:
    """
    Обновляет рейтинг и год выпуска одного фильма/сериала из OMDb API.
    При ошибке или некорректном значении прежние `movie.rating` и `movie.year` остаются нетронутыми.
    """
    if movie.rating_manual:
        return "skipped_manual"

    clean_id = extract_imdb_id(movie.imdb_id)
    if not clean_id:
        return "skipped_no_imdb_id"

    resolved_key = (api_key if api_key is not None else settings.OMDB_API_KEY).strip()
    if not resolved_key:
        return "skipped_no_api_key"

    result = fetch_omdb_by_id(
        clean_id,
        api_key=resolved_key,
        api_url=api_url,
        timeout=timeout,
        client=client,
        retry_delay=retry_delay,
    )

    if result.year is not None:
        movie.year = result.year

    if result.title and str(result.title).strip() and str(result.title).strip().upper() != "N/A":
        if not movie.original_title:
            movie.original_title = str(result.title).strip()

    if result.ok and result.rating is not None:
        movie.rating = result.rating
        movie.imdb_id = result.imdb_id or clean_id
        movie.rating_updated_at = utc_now_iso()
        movie.rating_last_error = (
            None if result.year is not None else "Год выпуска отсутствует или некорректен в OMDb"
        )
        db.commit()
        return "updated"

    # Ошибка по рейтингу: старую оценку `movie.rating` (и `movie.year`, если год невалиден) НЕ трогаем
    err_msg = result.error or "Не удалось получить оценку из OMDb"
    movie.rating_last_error = _sanitize_error(err_msg, resolved_key)
    db.commit()
    logger.warning(
        "Не удалось обновить рейтинг для '%s' [%s] (imdb_id=%s): %s. Прежние данные (rating=%s, year=%s) сохранены.",
        movie.title,
        movie.pnr,
        clean_id,
        movie.rating_last_error,
        movie.rating,
        movie.year,
    )
    return "failed"


def sync_stale_ratings(
    db: Session,
    *,
    force: bool = False,
    pnr: Optional[str] = None,
    max_age_hours: Optional[float] = None,
    api_key: Optional[str] = None,
    api_url: Optional[str] = None,
    timeout: Optional[float] = None,
    client: Optional[httpx.Client] = None,
    retry_delay: float = 0.5,
) -> Dict[str, int]:
    """
    Проходит по фильмам и сериалам с привязанным `imdb_id` и обновляет устаревшие оценки.
    """
    stats = {"total": 0, "updated": 0, "failed": 0, "skipped": 0}
    resolved_key = (api_key if api_key is not None else settings.OMDB_API_KEY).strip()
    if not resolved_key:
        logger.debug("OMDB_API_KEY не задан — синхронизация рейтингов пропущена.")
        return stats

    interval_hours = float(max_age_hours if max_age_hours is not None else settings.RATING_SYNC_INTERVAL_HOURS)
    resolved_timeout = float(timeout if timeout is not None else settings.RATING_HTTP_TIMEOUT_SECONDS)

    query = db.query(Movie)
    if pnr:
        query = query.filter(Movie.pnr == pnr.strip().upper())

    movies = query.order_by(Movie.id.asc()).all()
    stats["total"] = len(movies)

    own_client = client is None
    http_client = client or httpx.Client(timeout=resolved_timeout, follow_redirects=True)
    try:
        now = utc_now()
        for movie in movies:
            if movie.rating_manual or not extract_imdb_id(movie.imdb_id):
                stats["skipped"] += 1
                continue

            if not force and not is_rating_stale(movie, max_age_hours=interval_hours, now=now):
                stats["skipped"] += 1
                continue

            status = sync_movie_rating(
                db,
                movie,
                api_key=resolved_key,
                api_url=api_url,
                timeout=resolved_timeout,
                client=http_client,
                retry_delay=retry_delay,
            )
            if status == "updated":
                stats["updated"] += 1
            elif status == "failed":
                stats["failed"] += 1
            else:
                stats["skipped"] += 1
    finally:
        if own_client:
            http_client.close()

    return stats


def run_rating_sync_job(*, force: bool = False, pnr: Optional[str] = None) -> Dict[str, int]:
    """Точка входа для фоновой задачи FastAPI и CLI-синхронизации."""
    db = SessionLocal()
    try:
        return sync_stale_ratings(db, force=force, pnr=pnr)
    finally:
        db.close()
