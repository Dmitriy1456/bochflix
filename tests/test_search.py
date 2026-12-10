"""
Автотесты каскадного поиска фильмов/сериалов (бэкенд) и проверки подготовленной
вёрстки верхнего поиска (без сетевого подключения к API на текущем этапе).
"""

from __future__ import annotations

import sys
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.database import Base, get_db
from backend.main import app
from backend.models import Movie
from backend.utils.rating_sync import sync_movie_rating
from backend.utils.search_engine import (
    normalize_search_text,
    switch_keyboard_layout,
    transliterate_lat_to_cyr,
)


@pytest.fixture()
def search_db():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    db = Session()
    try:
        movies = [
            Movie(
                pnr="WJHL0B",
                title="Главный герой",
                original_title="Free Guy",
                description="Описание",
                duration="1 ч 55 мин",
                quality="FHD",
                poster_url="/p1.webp",
                banner="/b1.webp",
                mobile_poster="/m1.webp",
                movie_page_url="/movie/video/WJHL0B.mp4",
                is_series=False,
                year=2021,
                imdb_id="tt6264654",
            ),
            Movie(
                pnr="56GFG5",
                title="Аладдин",
                original_title="Aladdin",
                description="Описание",
                duration="2 ч 8 мин",
                quality="FHD",
                poster_url="/p2.webp",
                banner="/b2.webp",
                mobile_poster="/m2.webp",
                movie_page_url="/movie/video/56GFG5.mp4",
                is_series=False,
                year=2019,
                imdb_id="tt6139732",
            ),
            Movie(
                pnr="Y8967C",
                title="Лило и Стич",
                original_title="Lilo & Stitch",
                description="Описание",
                duration="1 ч 48 мин",
                quality="FHD",
                poster_url="/p3.webp",
                banner="/b3.webp",
                mobile_poster="/m3.webp",
                movie_page_url="/movie/video/Y8967C.mp4",
                is_series=False,
                year=2025,
                imdb_id="tt11655566",
            ),
            Movie(
                pnr="4RGYWJ",
                title="Марсианин",
                original_title="The Martian",
                description="Описание",
                duration="2 ч 24 мин",
                quality="4K",
                poster_url="/p4.webp",
                banner="/b4.webp",
                mobile_poster="/m4.webp",
                movie_page_url="/movie/video/4RGYWJ.mp4",
                is_series=False,
                year=2015,
                imdb_id="tt3659388",
            ),
            Movie(
                pnr="BHHGPP",
                title="Первому игроку приготовиться",
                original_title="Ready Player One",
                description="Описание",
                duration="2 ч 20 мин",
                quality="FHD",
                poster_url="/p5.webp",
                banner="/b5.webp",
                mobile_poster="/m5.webp",
                movie_page_url="/movie/video/BHHGPP.mp4",
                is_series=False,
                year=2018,
                imdb_id="tt1677720",
            ),
            Movie(
                pnr="HSWHQ0",
                title="Квест Вижна",
                original_title="Vision Quest",
                description="Описание",
                duration="45 мин",
                quality="FHD",
                poster_url="/p6.webp",
                banner="/b6.webp",
                mobile_poster="/m6.webp",
                movie_page_url="/movie/video/HSWHQ0.mp4",
                is_series=True,
                year=2026,
                imdb_id="tt23112594",
            ),
            Movie(
                pnr="Z7K3MN",
                title="Ёжик в тумане",
                original_title="Hedgehog in the Fog",
                description="Описание",
                duration="10 мин",
                quality="HD",
                poster_url="/p7.webp",
                banner="/b7.webp",
                mobile_poster="/m7.webp",
                movie_page_url="/movie/video/Z7K3MN.mp4",
                is_series=False,
                year=1975,
            ),
        ]
        db.add_all(movies)
        db.commit()
        yield db
    finally:
        db.close()
        Base.metadata.drop_all(bind=engine)


@pytest.fixture()
def search_client(search_db):
    def override_get_db():
        yield search_db

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as client:
        yield client
    app.dependency_overrides.clear()


def test_text_helpers():
    assert normalize_search_text("  Ёжик — в тумане! ") == "ежик в тумане"
    assert normalize_search_text("Lilo & Stitch") == "lilo stitch"
    assert switch_keyboard_layout("ukfdysq") == "главный"
    assert switch_keyboard_layout("акуу пгн") == "free guy"
    assert transliterate_lat_to_cyr("marsianin") == "марсианин"
    assert transliterate_lat_to_cyr("kvest vizhna") == "квест вижна"
    assert transliterate_lat_to_cyr("lilo i stich") == "лило и стич"


def test_direct_cyrillic_and_yo_normalization(search_client):
    # Регистронезависимая кириллица и 2 символа
    r1 = search_client.get("/api/movies/search", params={"q": "кв"})
    assert r1.status_code == 200
    body1 = r1.json()
    assert body1["match_type"] == "direct"
    assert body1["corrected_query"] is None
    assert [item["title"] for item in body1["items"]] == ["Квест Вижна"]
    assert body1["items"][0]["is_series"] is True

    # Поиск по второму слову названия
    r2 = search_client.get("/api/movies/search", params={"q": "стич"})
    assert r2.status_code == 200
    assert r2.json()["match_type"] == "direct"
    assert r2.json()["items"][0]["title"] == "Лило и Стич"

    # Унификация ё -> е
    r3 = search_client.get("/api/movies/search", params={"q": "ежик"})
    assert r3.status_code == 200
    assert r3.json()["match_type"] == "direct"
    assert r3.json()["items"][0]["title"] == "Ёжик в тумане"


def test_direct_english_original_title_without_false_correction(search_client):
    for eng_query, expected_ru in [
        ("Free Guy", "Главный герой"),
        ("the martian", "Марсианин"),
        ("ready player", "Первому игроку приготовиться"),
        ("vision quest", "Квест Вижна"),
        ("lilo stitch", "Лило и Стич"),
    ]:
        resp = search_client.get("/api/v1/movies/search", params={"q": eng_query})
        assert resp.status_code == 200
        data = resp.json()
        assert data["match_type"] == "direct", f"Expected direct match for {eng_query}, got {data}"
        assert data["corrected_query"] is None
        assert data["items"][0]["title"] == expected_ru


def test_keyboard_layout_correction_both_directions(search_client):
    # Русское название в английской раскладке: "ukfdysq" -> "главный"
    r_en_to_ru = search_client.get("/api/movies/search", params={"q": "ukfdysq"})
    assert r_en_to_ru.status_code == 200
    d1 = r_en_to_ru.json()
    assert d1["match_type"] == "layout"
    assert d1["corrected_query"] == "главный"
    assert d1["items"][0]["title"] == "Главный герой"

    # Английское название в русской раскладке: "акуу пгн" -> "free guy"
    r_ru_to_en = search_client.get("/api/movies/search", params={"q": "акуу пгн"})
    assert r_ru_to_en.status_code == 200
    d2 = r_ru_to_en.json()
    assert d2["match_type"] == "layout"
    assert d2["corrected_query"] == "free guy"
    assert d2["items"][0]["title"] == "Главный герой"


def test_latin_transliteration_for_russian_titles(search_client):
    for query, expected_title in [
        ("marsianin", "Марсианин"),
        ("kvest vizhna", "Квест Вижна"),
        ("lilo i stich", "Лило и Стич"),
        ("glavnyi geroi", "Главный герой"),
        ("pervomu igroku", "Первому игроку приготовиться"),
    ]:
        resp = search_client.get("/api/movies/search", params={"q": query})
        assert resp.status_code == 200
        data = resp.json()
        assert data["match_type"] == "translit", f"Expected translit for {query}, got {data}"
        assert data["corrected_query"] is not None
        assert data["items"][0]["title"] == expected_title


def test_fuzzy_typo_and_soft_sign_tolerance(search_client):
    for query, expected_title in [
        ("аладиин", "Аладдин"),
        ("марсанин", "Марсианин"),
        ("главнй", "Главный герой"),
        ("prigotovitsya", "Первому игроку приготовиться"),
    ]:
        resp = search_client.get("/api/movies/search", params={"q": query})
        assert resp.status_code == 200
        data = resp.json()
        assert data["match_type"] in ("translit", "fuzzy")
        assert data["items"][0]["title"] == expected_title


def test_series_filter_and_pnr_and_route_non_conflict(search_client):
    # Фильтр только сериалы / только фильмы
    r_series = search_client.get("/api/movies/search", params={"q": "квест", "is_series": True})
    assert r_series.status_code == 200
    assert [i["title"] for i in r_series.json()["items"]] == ["Квест Вижна"]

    r_movies_only = search_client.get("/api/movies/search", params={"q": "квест", "is_series": False})
    assert r_movies_only.status_code == 200
    assert r_movies_only.json()["items"] == []

    # Точный поиск по PNR
    r_pnr = search_client.get("/api/movies/search", params={"q": "WJHL0B"})
    assert r_pnr.status_code == 200
    assert r_pnr.json()["match_type"] == "direct"
    assert r_pnr.json()["items"][0]["pnr"] == "WJHL0B"
    assert r_pnr.json()["items"][0]["poster_url"] == "/p1.webp"

    # /api/movies/{identifier} по-прежнему работает корректно
    r_detail = search_client.get("/api/movies/WJHL0B")
    assert r_detail.status_code == 200
    assert r_detail.json()["original_title"] == "Free Guy"


def test_covering_index_used_by_sqlite_planner(search_db):
    plan_prefix = search_db.execute(
        text(
            "EXPLAIN QUERY PLAN "
            "SELECT id, pnr, title, original_title, title_search, original_title_search, is_series, year, poster_url "
            "FROM movies WHERE title_search >= 'глав' AND title_search < 'глаг' ORDER BY title_search LIMIT 10"
        )
    ).fetchall()
    plan_str = " ".join(str(row) for row in plan_prefix)
    assert "COVERING INDEX ix_movies_search_cover" in plan_str

    plan_sub = search_db.execute(
        text(
            "EXPLAIN QUERY PLAN "
            "SELECT id, pnr, title, original_title, title_search, original_title_search, is_series, year, poster_url "
            "FROM movies WHERE INSTR(title_search, 'стич') > 0 ORDER BY title_search LIMIT 10"
        )
    ).fetchall()
    plan_sub_str = " ".join(str(row) for row in plan_sub)
    assert "COVERING INDEX ix_movies_search_cover" in plan_sub_str


def test_omdb_sync_populates_original_title_and_search_column(search_db):
    m = Movie(
        pnr="K9M4P2",
        title="Тёмный рыцарь",
        description="Описание",
        duration="2 ч 32 мин",
        quality="4K",
        poster_url="/p.webp",
        banner="/b.webp",
        mobile_poster="/m.webp",
        movie_page_url="/movie/video/K9M4P2.mp4",
        imdb_id="tt0468569",
    )
    search_db.add(m)
    search_db.commit()

    def handler(_req: httpx.Request) -> httpx.Response:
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

    transport = httpx.MockTransport(handler)
    with httpx.Client(transport=transport) as http_client:
        status_str = sync_movie_rating(search_db, m, api_key="test-key", client=http_client)

    assert status_str == "updated"
    search_db.refresh(m)
    assert m.original_title == "The Dark Knight"
    assert m.original_title_search == "the dark knight"


def test_multiword_skip_reordering_and_spaceless_original_title(search_db, search_client):
    # Многословные запросы с пропуском союза или другим порядком слов
    r_skip = search_client.get("/api/movies/search", params={"q": "лило стич"})
    assert r_skip.status_code == 200
    assert r_skip.json()["match_type"] == "direct"
    assert r_skip.json()["items"][0]["title"] == "Лило и Стич"

    r_reordered = search_client.get("/api/movies/search", params={"q": "герой главный"})
    assert r_reordered.status_code == 200
    assert r_reordered.json()["match_type"] == "direct"
    assert r_reordered.json()["items"][0]["title"] == "Главный герой"

    # Слитный original_title как в OMDb ("VisionQuest") при запросе с пробелом ("vision quest")
    series = search_db.query(Movie).filter(Movie.pnr == "HSWHQ0").first()
    assert series is not None
    series.original_title = "VisionQuest"
    search_db.commit()

    r_spaceless = search_client.get("/api/movies/search", params={"q": "vision quest"})
    assert r_spaceless.status_code == 200
    data = r_spaceless.json()
    assert data["items"][0]["title"] == "Квест Вижна"
    assert data["items"][0]["pnr"] == "HSWHQ0"


def test_frontend_header_search_wired_to_api():
    css_path = PROJECT_ROOT / "front-end" / "STYLES" / "header-search.css"
    js_path = PROJECT_ROOT / "front-end" / "JS" / "header-search.js"
    index_html = (PROJECT_ROOT / "front-end" / "HTML" / "index.html").read_text(encoding="utf-8")
    library_html = (PROJECT_ROOT / "front-end" / "HTML" / "library.html").read_text(encoding="utf-8")
    profile_html = (PROJECT_ROOT / "front-end" / "HTML" / "profile.html").read_text(encoding="utf-8")
    shorts_html = (PROJECT_ROOT / "front-end" / "HTML" / "shorts.html").read_text(encoding="utf-8")

    css = css_path.read_text(encoding="utf-8")
    js = js_path.read_text(encoding="utf-8")

    # 1. Скругление 15px (и 10px для кнопки очистки), затемнение, кнопка назад и стили списка результатов
    assert "border-radius: 15px;" in css
    assert "border-radius: 10px;" in css
    assert ".header-search-backdrop" in css
    assert ".header-search__back" in css
    assert ".header-search__item" in css
    assert ".header-search__thumb" in css
    assert ".header-search__hint" in css
    assert "@media (max-width: 767px)" in css

    # 1б. Стили поиска в боковом меню (правый блюр, сетка карточек фильмов, круглый крестик, блокировка основной страницы)
    assert ".aside-search-backdrop" in css
    assert ".aside-search__panel" in css
    assert ".aside-search__grid" in css
    assert ".aside-search__card" in css
    assert ".aside-search__card-poster" in css
    assert "flex-wrap: wrap;" in css
    assert "border-radius: 50%;" in css
    assert ".aside-search__clear" in css
    assert "is-aside-search-open" in css
    assert "backdrop-filter: blur(8px);" in css

    # 2. Подключение на всех 4 страницах с боковым меню (?v=9 для CSS, ?v=8 для JS) без изменения исходных элементов
    for html_doc in (index_html, library_html, profile_html, shorts_html):
        assert "header-search.css?v=9" in html_doc
        assert "header-search.js?v=8" in html_doc
        assert 'class="aside__search-input"' in html_doc
    assert "border: none;" in css
    assert 'id="header-search--mobile"' in index_html
    assert 'class="header__center-item-img"' in index_html

    # 3. Подключение к /api/movies/search, ссылка на information.html?id=, миниатюры, AbortController и боковой поиск карточками
    assert "/api/movies/search" in js
    assert "information.html?id=" in js
    assert "AbortController" in js
    assert "header-search__item" in js
    assert "header-search__thumb" in js
    assert "poster_url" in js
    assert "header-search__hint" in js
    assert "initAsideSearch" in js
    assert "BochflixAsideSearch" in js
    assert "is-aside-search-open" in js
    assert "aside-search__panel" in js
    assert "renderAsideCardsInto" in js
    assert "aside-search__card" in js
    assert "createCloseIconSvg" in js
    assert "'wheel'" in js and "'touchmove'" in js
