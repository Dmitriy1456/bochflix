"""
Конфигурация рекомендательной системы Bochflix.

Любой скалярный параметр можно переопределить переменной окружения
REC_<ИМЯ_ПАРАМЕТРА_В_ВЕРХНЕМ_РЕГИСТРЕ>, например:
  REC_W_GENRE=0.5, REC_PERSONAL_TTL=900, REC_DB_PATH=./data/recommendations.db,
  REC_IGNORED_GENRE_SLUGS=movies,series,error_category.

Веса отдельных типов событий переопределяются через REC_WEIGHT_<EVENT_TYPE>,
например: REC_WEIGHT_FAVORITE_ADDED=4.0, REC_WEIGHT_TRAILER_VIEW=0.7.
"""

from __future__ import annotations

import dataclasses
import os
from dataclasses import dataclass, field
from typing import Dict, Optional, Tuple

from .events import EVENT_WEIGHTS


@dataclass(frozen=True)
class RecommendationConfig:
    # --- Пути к БД (пустая строка = автоопределение относительно корня проекта / настроек)
    db_path: str = ""                         # отдельная БД рекомендаций (data/recommendations.db)
    catalog_db_path: str = ""                 # read-only БД каталога (data/cinema.db)
    users_db_path: str = ""                   # read-only БД пользователей (data/users.db)
    sqlite_busy_timeout_ms: int = 3000

    # --- Веса линейной модели ранжирования: Score = w1*Sim_genre + w2*ItemPop + w3*Recency + w4*Collab
    w_genre: float = 0.45
    w_pop: float = 0.25
    w_recency: float = 0.15
    w_collab: float = 0.15
    recency_tau_days: float = 60.0            # свежесть по дате добавления: exp(-age_days / tau)
    year_tau_years: float = 5.0               # свежесть/близость по реальному году выпуска (OMDb)
    recency_year_weight: float = 0.5          # доля movies.year в Recency, когда year известен

    # --- StrategySelector (по числу сильных положительных действий)
    cold_start_max_actions: int = 5           # < 5  -> ColdStartStrategy
    personal_min_actions: int = 10            # >= 10 -> PersonalStrategy; 5..9 -> гибрид 50/50
    positive_action_min_weight: float = 1.0   # мягкие события (< 1.0) влияют на баллы, но не переключают стратегию

    # --- Полки и витрины (Hero Banner / Для вас)
    shelf_size: int = 20                      # 15–20 карточек
    default_banner_limit: int = 10
    default_for_you_limit: int = 10
    because_shelves: int = 2                  # сколько полок «Потому что вы смотрели…»
    min_because_items: int = 3
    watched_penalty: float = 0.3              # мягкий штраф для досмотренных в Hero Banner / «Для вас»

    # --- Единый гостевой профиль и фильтрация служебных/форматных категорий
    guest_profile_id: str = "guest"
    guest_cache_max_age: int = 60             # Cache-Control: public, max-age=N для гостевой выдачи
    ignored_genre_slugs: Tuple[str, ...] = ("movies", "series", "error_category")

    # --- Кэш и расписание (секунды)
    personal_ttl: int = 600                   # персональный кэш: 10 мин
    global_ttl: int = 3600                    # глобальный (гостевой) кэш: 1 час
    snapshot_ttl: int = 900                   # «моментальный снимок» каталога и профилей в памяти
    refresh_interval: int = 600               # фоновый пересчёт: каждые 10 мин
    initial_delay: int = 5                    # задержка первого пересчёта после старта
    cache_max_entries: int = 5000
    prewarm_max_users: int = 50               # сколько персональных кэшей прогревать за один тик

    # --- Популярность и новинки
    popularity_window_days: int = 30
    popular_tag_bonus: float = 1.0            # небольшой «приор» для category_tag popular/new_popular
    new_window_days: int = 45
    new_boost: float = 0.35                   # временный буст новинки (cold start / новинки)
    rating_scale: float = 10.0                # шкала movies.rating (0..10)
    guest_hit_weight: float = 1.0             # множитель анонимных гостевых хитов в popularity_30d
    guest_hits_retention_days: int = 90

    # --- User-based collaborative filtering
    neighbors_k: int = 20
    neighbor_min_similarity: float = 0.10
    neighbor_min_item_score: float = 2.0      # «высокий позитивный сигнал» соседа по фильму

    # --- Item-to-item: sim = a*genre_cos + b*year_proximity + c*co_occurrence
    i2i_seed_count: int = 3
    i2i_w_genre: float = 0.6
    i2i_w_year: float = 0.2
    i2i_w_cooc: float = 0.2
    i2i_year_tau_days: float = 365.0          # fallback, если у фильма movies.year IS NULL

    candidate_pool: int = 100                 # максимум кандидатов от одного генератора

    # --- События и синхронизация с users.db (этапы A и B)
    event_dedup_window_hours: int = 24        # одинаковое (user, content, type) в окне не накручивает баллы
    event_retention_days: int = 90            # обработанные события старше удаляются
    sync_from_users_db: bool = True           # этап A: пассивный read-only импорт из data/users.db
    hooks_enabled: bool = True                # этап B: real-time хуки из user_data/router.py
    active_view_min_seconds: int = 120        # >= 120 сек считается ACTIVE_VIEW
    active_view_min_ratio: float = 0.10       # либо >= 10 % от длительности фильма
    infer_early_exit: bool = False            # опционально выводить EARLY_EXIT из зависших коротких просмотров
    early_exit_min_seconds: int = 10
    early_exit_max_seconds: int = 120
    early_exit_max_ratio: float = 0.10
    early_exit_stale_hours: int = 24

    # --- Метаданные каталога (fallback, если в movies нет даты добавления)
    backfill_days_per_id: float = 2.0         # первичная оценка «возраста» по порядку id
    backfill_max_age_days: float = 365.0
    backfill_new_age_days: float = 7.0        # для category_tag new/new_popular

    # --- Синтетические пользователи (строковый префикс, совместим с UUID)
    synthetic_id_prefix: str = "synth_"
    synthetic_users: int = 50
    synthetic_in_popularity: bool = True      # учитывать события синтетиков в трендах

    event_weights: Dict[str, float] = field(default_factory=lambda: dict(EVENT_WEIGHTS))

    def is_synthetic(self, user_id: Optional[str]) -> bool:
        if user_id is None:
            return False
        s = str(user_id).strip()
        return bool(self.synthetic_id_prefix) and s.startswith(self.synthetic_id_prefix)

    def make_synthetic_id(self, index: int) -> str:
        """Возвращает детерминированный ID тестового профиля: synth_000001, synth_000002, ..."""
        return f"{self.synthetic_id_prefix}{int(index):06d}"

    def is_guest(self, user_id: Optional[str]) -> bool:
        if user_id is None:
            return True
        s = str(user_id).strip()
        return not s or s == self.guest_profile_id


def _parse_bool(raw: str) -> bool:
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _parse_str_tuple(raw: str) -> Tuple[str, ...]:
    items = [part.strip().lower() for part in raw.replace(";", ",").split(",") if part.strip()]
    return tuple(dict.fromkeys(items))


def load_config() -> RecommendationConfig:
    """Значения по умолчанию + переопределения из переменных окружения REC_* и REC_WEIGHT_*."""
    overrides: Dict[str, object] = {}
    for f in dataclasses.fields(RecommendationConfig):
        if f.name == "event_weights":
            continue
        raw = os.getenv(f"REC_{f.name.upper()}")
        if raw is None or raw == "":
            continue
        default = f.default
        try:
            if isinstance(default, bool):
                overrides[f.name] = _parse_bool(raw)
            elif isinstance(default, int):
                overrides[f.name] = int(raw)
            elif isinstance(default, float):
                overrides[f.name] = float(raw)
            elif isinstance(default, str):
                overrides[f.name] = raw.strip()
            elif isinstance(default, tuple):
                overrides[f.name] = _parse_str_tuple(raw)
        except ValueError:
            continue  # некорректное значение окружения игнорируем — остаётся дефолт

    weights = dict(EVENT_WEIGHTS)
    for event_key in list(weights.keys()):
        raw_w = os.getenv(f"REC_WEIGHT_{event_key}")
        if raw_w is None or raw_w == "":
            continue
        try:
            weights[event_key] = float(raw_w)
        except ValueError:
            continue
    overrides["event_weights"] = weights

    return RecommendationConfig(**overrides)
