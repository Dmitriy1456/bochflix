"""
Снимок «готовых таблиц» в памяти: каталог (+ год выпуска из OMDb, флаг is_hero_banner,
метаданные, популярность с учётом гостевых хитов) и векторы пользователей (ключ — строковый UUID).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict, Optional, Tuple, TYPE_CHECKING

from . import repository as repo
from .config import RecommendationConfig
from .util import from_iso
from .vectors import SparseVector, minmax_normalize

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy.orm import Session

POPULAR_TAGS = ("popular", "new_popular")
NEW_TAGS = ("new", "new_popular")
NEW_OR_POPULAR_TAGS = ("new", "popular", "new_popular")


def _safe_int(raw: object) -> Optional[int]:
    if raw is None or isinstance(raw, bool):
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


@dataclass
class Item:
    id: int
    pnr: str
    title: str
    poster_url: Optional[str]
    mobile_poster: Optional[str]
    banner: Optional[str]
    movie_page_url: Optional[str]
    duration: Optional[str]
    quality: Optional[str]
    rating: Optional[float]
    category_tag: str
    genres: Tuple[int, ...]
    vec: SparseVector
    added_at: datetime
    year: Optional[int] = None
    is_hero_banner: bool = False
    is_series: bool = False
    duration_sec: Optional[int] = None
    age_rating: Optional[int] = None
    series_id: Optional[int] = None
    season: Optional[int] = None
    episode: Optional[int] = None
    pop_raw: float = 0.0
    pop_norm: float = 0.0

    def age_days(self, now: datetime) -> float:
        return max(0.0, (now - self.added_at).total_seconds() / 86400.0)

    @property
    def is_new_tag(self) -> bool:
        return self.category_tag in NEW_TAGS

    @property
    def is_popular_tag(self) -> bool:
        return self.category_tag in POPULAR_TAGS

    @property
    def is_new_or_popular_tag(self) -> bool:
        return self.category_tag in NEW_OR_POPULAR_TAGS

    def rating_norm(self, scale: float) -> float:
        if self.rating is None or scale <= 0:
            return 0.0
        return max(0.0, min(1.0, float(self.rating) / scale))


@dataclass
class Snapshot:
    built_at: datetime
    items: Dict[int, Item]
    genres: Dict[int, str]
    user_vectors: Dict[str, SparseVector] = field(default_factory=dict)


def build_snapshot(
    rec_session: "Session",
    cfg: RecommendationConfig,
    now: datetime,
    *,
    catalog_session: Optional["Session"] = None,
) -> Snapshot:
    cat_sess = catalog_session or rec_session
    genres = repo.load_genres(cat_sess, ignored_slugs=cfg.ignored_genre_slugs)
    catalog = repo.load_catalog_rows(cat_sess)
    repo.sync_content_meta(rec_session, catalog, cfg, now)
    meta = repo.load_content_meta(rec_session)
    stats = repo.load_item_stats(rec_session)

    items: Dict[int, Item] = {}
    pop_raw: Dict[int, float] = {}
    for r in catalog:
        cid = int(r["id"])
        gids = tuple(g for g in repo.parse_ids(r.get("category_ids")) if g in genres)
        m = meta.get(cid, {})
        tag = str(r.get("category_tag") or "none").strip().lower()
        raw = stats.get(cid, 0.0) + (cfg.popular_tag_bonus if tag in POPULAR_TAGS else 0.0)
        pop_raw[cid] = raw

        year_val = _safe_int(r.get("year"))
        if year_val is not None and not (1888 <= year_val <= 2100):
            year_val = None
        dur_sec = _safe_int(r.get("duration_sec"))
        if dur_sec is not None and dur_sec <= 0:
            dur_sec = None

        items[cid] = Item(
            id=cid,
            pnr=str(r.get("pnr") or ""),
            title=str(r.get("title") or ""),
            poster_url=r.get("poster_url"),
            mobile_poster=r.get("mobile_poster"),
            banner=r.get("banner"),
            movie_page_url=r.get("movie_page_url"),
            duration=r.get("duration"),
            quality=r.get("quality"),
            rating=float(r["rating"]) if r.get("rating") is not None else None,
            category_tag=tag,
            genres=gids,
            vec=SparseVector({g: 1.0 for g in gids}),
            added_at=from_iso(m["added_at"]) if m.get("added_at") else now,
            year=year_val,
            is_hero_banner=bool(r.get("is_hero_banner")),
            is_series=bool(r.get("is_series")),
            duration_sec=dur_sec,
            age_rating=_safe_int(m.get("age_rating")),
            series_id=_safe_int(m.get("series_id")),
            season=_safe_int(m.get("season")),
            episode=_safe_int(m.get("episode")),
            pop_raw=raw,
        )
    for cid, norm in minmax_normalize(pop_raw).items():
        items[cid].pop_norm = norm

    user_vectors = {uid: SparseVector(v) for uid, v in repo.load_all_user_vectors(rec_session).items()}
    return Snapshot(built_at=now, items=items, genres=genres, user_vectors=user_vectors)
