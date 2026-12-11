"""
Автотесты подсистемы синхронизации рейтингов (OMDb / IMDb) и интеграции с manage_db.py.
"""

from __future__ import annotations

import builtins
import json
import sys
from datetime import timedelta
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import manage_db
from backend.config import settings
from backend.database import Base, get_db
from backend.main import app
from backend.models import Movie
from backend.utils.rating_sync import (
    _parse_year_value,
    extract_imdb_id,
    fetch_omdb_by_id,
    search_omdb,
    sync_stale_ratings,
    utc_now,
)


@pytest.fixture()
def rating_db():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    db = Session()
    try:
        yield db
    finally:
        db.close()
        Base.metadata.drop_all(bind=engine)


def _make_movie(
    pnr: str,
    title: str,
    *,
    is_series: bool = False,
    rating: float | None = None,
    year: int | None = None,
    imdb_id: str | None = None,
    rating_updated_at: str | None = None,
    rating_manual: bool = False,
) -> Movie:
    return Movie(
        pnr=pnr,
        title=title,
        description="Описание",
        duration="1 ч 40 мин",
        quality="FHD",
        poster_url="/p.webp",
        banner="/b.webp",
        mobile_poster="/m.webp",
        movie_page_url=f"/movie/video/{pnr}.mp4",
        is_series=is_series,
        rating=rating,
        year=year,
        imdb_id=imdb_id,
        rating_updated_at=rating_updated_at,
        rating_manual=rating_manual,
    )


def test_extract_imdb_id():
    assert extract_imdb_id("tt0468569") == "tt0468569"
    assert extract_imdb_id("  TT1375666 ") == "tt1375666"
    assert extract_imdb_id("https://www.imdb.com/title/tt0903747/?ref_=nv_sr_srsg_0") == "tt0903747"
    assert extract_imdb_id("") is None
    assert extract_imdb_id("   ") is None
    assert extract_imdb_id("tt123") is None
    assert extract_imdb_id("The Martian") is None
    assert extract_imdb_id("tt0468569 extra") is None


def test_parse_year_value():
    assert _parse_year_value("2015") == 2015
    assert _parse_year_value("2008–2013") == 2008
    assert _parse_year_value("2026–") == 2026
    assert _parse_year_value(2021) == 2021
    assert _parse_year_value("N/A") is None
    assert _parse_year_value("???") is None
    assert _parse_year_value("9999") is None
    assert _parse_year_value("1800") is None
    assert _parse_year_value("2024abc") is None
    assert _parse_year_value(None) is None


def test_fetch_omdb_by_id_success_and_sanitization():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["i"] == "tt0468569"
        assert request.url.params["apikey"] == "secret-key-123"
        return httpx.Response(
            200,
            json={
                "Response": "True",
                "Title": "The Dark Knight",
                "Year": "2008",
                "imdbID": "tt0468569",
                "imdbRating": "9.0",
            },
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        res = fetch_omdb_by_id("tt0468569", api_key="secret-key-123", client=client, retry_delay=0.0)

    assert res.ok is True
    assert res.rating == 9.0
    assert res.year == 2008
    assert res.imdb_id == "tt0468569"
    assert res.title == "The Dark Knight"


def test_fetch_omdb_by_id_handles_na_and_network_errors_without_leaking_key():
    def na_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"Response": "True", "imdbID": "tt0468569", "imdbRating": "N/A", "Year": "N/A"})

    with httpx.Client(transport=httpx.MockTransport(na_handler)) as client:
        res_na = fetch_omdb_by_id("tt0468569", api_key="secret-key-123", client=client, retry_delay=0.0)
    assert res_na.ok is False
    assert res_na.rating is None
    assert res_na.year is None

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("timeout for https://www.omdbapi.com/?i=tt0468569&apikey=secret-key-123")

    with httpx.Client(transport=httpx.MockTransport(timeout_handler)) as client:
        res_err = fetch_omdb_by_id("tt0468569", api_key="secret-key-123", client=client, retry_delay=0.0)
    assert res_err.ok is False
    assert "secret-key-123" not in (res_err.error or "")


def test_sync_stale_ratings_updates_movies_and_series_and_keeps_old_values_on_error(rating_db):
    old_ts = (utc_now() - timedelta(hours=30)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    fresh_ts = (utc_now() - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")

    m_stale_film = _make_movie("BCDFGH", "Марсианин", is_series=False, rating=7.5, year=2010, imdb_id="tt3659388", rating_updated_at=old_ts)
    m_stale_series = _make_movie("BCDFGJ", "Во все тяжкие", is_series=True, rating=9.1, year=None, imdb_id="tt0903747", rating_updated_at=None)
    m_garbage_year = _make_movie("BCDFGP", "Битый год", is_series=False, rating=7.0, year=2020, imdb_id="tt8888888", rating_updated_at=old_ts)
    m_failing = _make_movie("BCDFGK", "Падающий сервис", is_series=True, rating=8.4, year=2022, imdb_id="tt9999999", rating_updated_at=old_ts)
    m_fresh = _make_movie("BCDFGL", "Свежий", is_series=False, rating=6.9, year=2023, imdb_id="tt1111111", rating_updated_at=fresh_ts)
    m_manual = _make_movie("BCDFGM", "Ручной", is_series=False, rating=9.9, year=2021, imdb_id="tt2222222", rating_manual=True)
    m_no_id = _make_movie("BCDFGN", "Без ID", is_series=False, rating=5.5, year=2019, imdb_id=None)

    rating_db.add_all([m_stale_film, m_stale_series, m_garbage_year, m_failing, m_fresh, m_manual, m_no_id])
    rating_db.commit()

    called_ids: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        imdb_id = request.url.params["i"]
        called_ids.append(imdb_id)
        if imdb_id == "tt3659388":
            return httpx.Response(200, json={"Response": "True", "imdbID": imdb_id, "imdbRating": "8.0", "Year": "2015"})
        if imdb_id == "tt0903747":
            return httpx.Response(200, json={"Response": "True", "imdbID": imdb_id, "imdbRating": "9.5", "Year": "2008–2013"})
        if imdb_id == "tt8888888":
            return httpx.Response(200, json={"Response": "True", "imdbID": imdb_id, "imdbRating": "7.3", "Year": "???"})
        if imdb_id == "tt9999999":
            return httpx.Response(503, text="Service Unavailable")
        raise AssertionError(f"Неожиданный запрос для {imdb_id}")

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        stats = sync_stale_ratings(
            rating_db,
            max_age_hours=24.0,
            api_key="test-omdb-key",
            client=client,
            retry_delay=0.0,
        )

    assert stats == {"total": 7, "updated": 3, "failed": 1, "skipped": 3}
    assert called_ids.count("tt1111111") == 0
    assert called_ids.count("tt2222222") == 0

    rating_db.refresh(m_stale_film)
    rating_db.refresh(m_stale_series)
    rating_db.refresh(m_garbage_year)
    rating_db.refresh(m_failing)
    rating_db.refresh(m_fresh)
    rating_db.refresh(m_manual)
    rating_db.refresh(m_no_id)

    assert m_stale_film.rating == 8.0
    assert m_stale_film.year == 2015
    assert m_stale_film.rating_updated_at is not None
    assert m_stale_film.rating_last_error is None

    assert m_stale_series.rating == 9.5
    assert m_stale_series.year == 2008
    assert m_stale_series.rating_updated_at is not None

    # При битом годе ('???') рейтинг обновился, а старый год 2020 сохранён!
    assert m_garbage_year.rating == 7.3
    assert m_garbage_year.year == 2020

    # Ключевая гарантия: при сбое OMDb старые оценка 8.4 и год 2022 НЕ затираются
    assert m_failing.rating == 8.4
    assert m_failing.year == 2022
    assert m_failing.rating_updated_at == old_ts
    assert m_failing.rating_last_error is not None
    assert "503" in m_failing.rating_last_error

    assert m_fresh.rating == 6.9
    assert m_fresh.year == 2023
    assert m_manual.rating == 9.9
    assert m_no_id.rating == 5.5


def test_manage_db_prompt_auto_fetches_for_new_movie_and_supports_search(monkeypatch):
    monkeypatch.setattr(settings, "OMDB_API_KEY", "test-omdb-key")

    # 1) Прямой ввод IMDb URL
    def fake_fetch(imdb_id: str, **kwargs):
        from backend.utils.rating_sync import OmdbLookupResult

        return OmdbLookupResult(ok=True, rating=8.6, year=2014, imdb_id="tt0816692", title="Interstellar")

    monkeypatch.setattr(manage_db, "fetch_omdb_by_id", fake_fetch)
    inputs = iter(["https://www.imdb.com/title/tt0816692/"])
    monkeypatch.setattr(builtins, "input", lambda _prompt="": next(inputs))

    imdb_id, rating, year, updated_at, rating_manual = manage_db._prompt_imdb_and_rating("Интерстеллар", is_series=False)
    assert imdb_id == "tt0816692"
    assert rating == 8.6
    assert year == 2014
    assert updated_at is not None
    assert rating_manual is False

    # 2) Поиск по английскому названию и выбор варианта 1
    def fake_search(query: str, **kwargs):
        from backend.utils.rating_sync import OmdbCandidate

        return [OmdbCandidate(imdb_id="tt0816692", title="Interstellar", year="2014", media_type="movie")], None

    monkeypatch.setattr(manage_db, "search_omdb", fake_search)
    inputs2 = iter(["Interstellar", "1"])
    monkeypatch.setattr(builtins, "input", lambda _prompt="": next(inputs2))

    imdb_id2, rating2, year2, updated_at2, rating_manual2 = manage_db._prompt_imdb_and_rating("Интерстеллар", is_series=False)
    assert imdb_id2 == "tt0816692"
    assert rating2 == 8.6
    assert year2 == 2014
    assert updated_at2 is not None
    assert rating_manual2 is False

    # 3) Пропуск IMDb и ручной ввод оценки + года
    inputs3 = iter(["", "7.4", "2023"])
    monkeypatch.setattr(builtins, "input", lambda _prompt="": next(inputs3))
    imdb_id3, rating3, year3, updated_at3, rating_manual3 = manage_db._prompt_imdb_and_rating("Свой фильм", is_series=False)
    assert imdb_id3 is None
    assert rating3 == 7.4
    assert year3 == 2023
    assert updated_at3 is None
    assert rating_manual3 is True


def test_frontend_rating_color_tiers():
    loader_js = (PROJECT_ROOT / "front-end" / "JS" / "frontend_loader.js").read_text(encoding="utf-8")
    info_js = (PROJECT_ROOT / "front-end" / "JS" / "information.js").read_text(encoding="utf-8")
    style_css = (PROJECT_ROOT / "front-end" / "STYLES" / "style.css").read_text(encoding="utf-8")
    optimize_css = (PROJECT_ROOT / "front-end" / "STYLES" / "optimize.css").read_text(encoding="utf-8")
    info_css = (PROJECT_ROOT / "front-end" / "STYLES" / "informaton.css").read_text(encoding="utf-8")
    imdb_svg_path = PROJECT_ROOT / "front-end" / "IMAGES" / "icons" / "imdb.svg"
    imdb_svg = imdb_svg_path.read_text(encoding="utf-8")

    assert "#F5C518" not in imdb_svg
    assert "<rect" not in imdb_svg
    assert ">IMDb<" in imdb_svg
    assert "currentColor" in loader_js and "IMDb" in loader_js
    assert "currentColor" in info_js and "IMDb" in info_js
    assert "rating-source-logo" in style_css
    assert "rating-source-logo" in optimize_css
    assert "rating-source-logo" in info_css

    for tone in ("rating--high", "rating--medium", "rating--low"):
        assert tone in loader_js
        assert tone in info_js
        assert tone in style_css
        assert tone in optimize_css
        assert tone in info_css


def test_api_movie_create_validates_imdb_id(rating_db):
    from auth.dependencies import require_admin_elevated

    def override_get_db():
        yield rating_db

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[require_admin_elevated] = lambda: "test-admin-uid"
    try:
        with TestClient(app) as tc:
            bad = tc.post(
                "/api/movies",
                json={
                    "title": "Test",
                    "description": "Desc",
                    "duration": "1 ч",
                    "quality": "FHD",
                    "poster_url": "/p.webp",
                    "banner": "/b.webp",
                    "mobile_poster": "/m.webp",
                    "imdb_id": "not-an-imdb-id",
                },
            )
            assert bad.status_code == 422

            good = tc.post(
                "/api/movies",
                json={
                    "title": "Test",
                    "description": "Desc",
                    "duration": "1 ч",
                    "quality": "FHD",
                    "poster_url": "/p.webp",
                    "banner": "/b.webp",
                    "mobile_poster": "/m.webp",
                    "imdb_id": "https://www.imdb.com/title/tt0468569/",
                },
            )
            assert good.status_code == 201
            payload = good.json()
            assert payload["imdb_id"] == "tt0468569"
            assert payload["rating_manual"] is False
    finally:
        app.dependency_overrides.clear()
