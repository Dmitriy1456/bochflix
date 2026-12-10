"""
Генератор синтетических (тестовых) профилей — решение проблемы «холодного старта» и демонстрация
User-Based Collaborative Filtering.

* ID тестовых пользователей: `synth_000001` ... `synth_000050` (префикс `cfg.synthetic_id_prefix`),
  не пересекаются с реальными строковыми UUID из `Users.UID`.
* Три выраженных жанровых кластера: «фантастика и боевики», «драмы и триллеры», «комедии и семейное».
* Для каждого пользователя генерируется история событий по РЕАЛЬНЫМ фильмам из каталога `cinema.db`;
  баллы жанров начисляются тем же кодом, что и для живых пользователей (`profile.process_pending_events`).
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Set, TYPE_CHECKING

from . import repository as repo
from .config import RecommendationConfig
from .events import EventType
from .util import utcnow

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy.orm import Session

CLUSTERS = [
    ("scifi_action", "Любители фантастики и боевиков",
     ("фантаст", "боевик", "приключ", "фэнтез", "супергер", "sci", "action", "adventure", "fantasy")),
    ("drama_thriller", "Фанаты драм и триллеров",
     ("драм", "триллер", "детектив", "криминал", "мистик", "ужас", "drama", "thriller", "crime", "mystery", "horror")),
    ("comedy_family", "Любители комедий и семейного кино",
     ("комед", "семейн", "мульт", "анимац", "детск", "comedy", "family", "animation", "kids")),
]

# Распределение типов событий: «своё» (жанры кластера) и «чужое» (шум)
IN_CLUSTER_TYPES = [
    (EventType.ACTIVE_VIEW, 0.30),
    (EventType.COMPLETED, 0.28),
    (EventType.FAVORITE_ADDED, 0.17),
    (EventType.WATCH_LATER_ADDED, 0.10),
    (EventType.SHORT_SAVED, 0.05),
    (EventType.EARLY_EXIT, 0.10),
]
OFF_CLUSTER_TYPES = [
    (EventType.EARLY_EXIT, 0.55),
    (EventType.ACTIVE_VIEW, 0.25),
    (EventType.COMPLETED, 0.10),
    (EventType.WATCH_LATER_ADDED, 0.05),
    (EventType.SHORT_SAVED, 0.05),
]


@dataclass
class SeedSummary:
    users: int
    events: int
    first_user_id: str
    last_user_id: str
    clusters: Dict[str, Dict[str, object]]


def assign_clusters(genres: Dict[int, str], slugs: Dict[int, str]) -> Dict[str, Set[int]]:
    """Сопоставляет жанры каталога кластерам по ключевым словам в названии/slug; остаток раздаёт пустым кластерам."""
    result: Dict[str, Set[int]] = {key: set() for key, _, _ in CLUSTERS}
    leftovers: List[int] = []
    for gid, name in genres.items():
        hay = f"{name} {slugs.get(gid, '')}".lower()
        for key, _, words in CLUSTERS:
            if any(w in hay for w in words):
                result[key].add(gid)
                break
        else:
            leftovers.append(gid)
    empty = [k for k, v in result.items() if not v]
    for i, gid in enumerate(sorted(leftovers)):
        if not empty:
            break
        result[empty[i % len(empty)]].add(gid)
    if any(not v for v in result.values()):
        ids = sorted(genres)
        for i, (key, _, _) in enumerate(CLUSTERS):
            if not result[key]:
                result[key] = set(ids[i::3]) or set(ids)
    return result


def _weighted_choice(rng: random.Random, options):
    r, acc = rng.random(), 0.0
    for value, w in options:
        acc += w
        if r <= acc:
            return value
    return options[-1][0]


def seed_synthetic_users(
    rec_session: "Session",
    cfg: RecommendationConfig,
    n_users: Optional[int] = None,
    seed: int = 42,
    now: Optional[datetime] = None,
    *,
    catalog_session: Optional["Session"] = None,
) -> SeedSummary:
    """Записывает в rec_events историю тестовых пользователей (`processed=0`). Баллы начислит `process_pending_events()`."""
    now = now or utcnow()
    n_users = n_users or cfg.synthetic_users
    cat_sess = catalog_session or rec_session
    rng = random.Random(seed)

    genres = repo.load_genres(cat_sess, ignored_slugs=cfg.ignored_genre_slugs)
    if not genres:
        raise ValueError("В каталоге нет жанров (таблица categories пуста) — синтетические профили построить не из чего.")
    catalog = repo.load_catalog_rows(cat_sess)
    movie_genres = {int(r["id"]): set(repo.parse_ids(r.get("category_ids"))) & set(genres) for r in catalog}
    movie_genres = {m: g for m, g in movie_genres.items() if g}
    if not movie_genres:
        raise ValueError("В каталоге нет фильмов с корректными category_ids.")

    clusters = assign_clusters(genres, repo.load_genre_slugs(cat_sess, ignored_slugs=cfg.ignored_genre_slugs))
    pools: Dict[str, List[int]] = {}
    for key, cluster_genres in clusters.items():
        pools[key] = [m for m, g in movie_genres.items() if g & cluster_genres]
    all_movies = sorted(movie_genres)

    events: List[dict] = []
    per_cluster = {key: 0 for key in clusters}
    keys = [k for k, _, _ in CLUSTERS]
    for idx in range(n_users):
        uid = cfg.make_synthetic_id(idx + 1)
        key = keys[idx % len(keys)]
        per_cluster[key] += 1
        own = pools[key] or all_movies
        other = [m for m in all_movies if m not in set(own)] or all_movies
        user_events, seen = [], set()
        for _ in range(rng.randint(14, 32)):
            in_cluster = rng.random() < 0.85
            content = rng.choice(own if in_cluster else other)
            etype = _weighted_choice(rng, IN_CLUSTER_TYPES if in_cluster else OFF_CLUSTER_TYPES)
            if (content, etype) in seen:
                continue
            seen.add((content, etype))
            user_events.append({
                "user_id": uid,
                "content_id": content,
                "event_type": etype.value,
                "synthetic": True,
                "created_at": now - timedelta(seconds=rng.randint(60, 29 * 86400)),
            })
        events.extend(user_events)

    events.sort(key=lambda e: e["created_at"])  # по времени: порядок важен для «пола» 0.0 у EARLY_EXIT
    repo.insert_events_bulk(rec_session, events)
    rec_session.commit()

    names = {key: title for key, title, _ in CLUSTERS}
    return SeedSummary(
        users=n_users,
        events=len(events),
        first_user_id=cfg.make_synthetic_id(1),
        last_user_id=cfg.make_synthetic_id(n_users),
        clusters={
            key: {"title": names[key], "users": per_cluster[key], "genres": [genres[g] for g in sorted(clusters[key])]}
            for key in clusters
        },
    )
