"""
Трёхэтапный конвейер: Candidate Generation -> Ranking -> Business Logic & Filtering,
плюс мягкое ранжирование заданного пула (`rank_pool`) для Hero Banner и «Для вас».
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple, TYPE_CHECKING

from . import repository as repo
from .config import RecommendationConfig
from .snapshot import Item, Snapshot
from .vectors import SparseVector, cosine

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy.orm import Session


# ============================================================================ контекст

@dataclass
class UserContext:
    user_id: Optional[str]
    vector: SparseVector
    positive_actions: int
    watched: Set[int]
    age_limit: Optional[int]
    recent_items: List[int]
    eligible: Dict[int, Item]                                # не просмотрено + проходит возрастной рейтинг
    collab: Dict[int, float] = field(default_factory=dict)   # заполняет SimilarUsersGenerator
    neighbors: List[Tuple[str, float]] = field(default_factory=list)


@dataclass
class PipelineEnv:
    session: Optional["Session"]
    snapshot: Snapshot
    cfg: RecommendationConfig
    now: datetime


@dataclass
class RankedItem:
    item: Item
    score: float
    reason: Optional[str] = None
    sources: List[str] = field(default_factory=list)


def age_allowed(item: Item, age_limit: Optional[int]) -> bool:
    """Нет ограничения у пользователя или нет возрастного рейтинга у фильма -> показываем."""
    return age_limit is None or item.age_rating is None or item.age_rating <= age_limit


def build_context(
    session: "Session",
    snapshot: Snapshot,
    cfg: RecommendationConfig,
    user_id: Optional[str],
    age_limit: Optional[int],
) -> UserContext:
    if cfg.is_guest(user_id):  # единый гостевой профиль
        uid_norm = None
        vector, actions, watched, recent = SparseVector(), 0, set(), []
    else:
        uid_norm = str(user_id).strip()
        vector = SparseVector(repo.load_user_vector(session, uid_norm))
        actions = repo.load_positive_actions(session, uid_norm)
        watched = repo.load_watched_ids(session, uid_norm)
        recent = [c for c in repo.load_recent_items(session, uid_norm, cfg.i2i_seed_count) if c in snapshot.items]
    eligible = {i: it for i, it in snapshot.items.items() if i not in watched and age_allowed(it, age_limit)}
    return UserContext(uid_norm, vector, actions, watched, age_limit, recent, eligible)


# ============================================================================ свежесть и близость по году (OMDb)

def recency_score(item: Item, cfg: RecommendationConfig, now: datetime) -> float:
    """
    Свежесть фильма в [0, 1]:
      * базовая свежесть по дате добавления: exp(-age_days / recency_tau_days);
      * если у фильма известен реальный год выпуска (`movies.year` из OMDb) и `recency_year_weight > 0`,
        смешиваем с `exp(-max(0, current_year - year) / year_tau_years)`.
    """
    added_fresh = math.exp(-item.age_days(now) / max(1.0, cfg.recency_tau_days))
    w = max(0.0, min(1.0, float(cfg.recency_year_weight)))
    if item.year is not None and w > 0.0 and cfg.year_tau_years > 0:
        year_diff = max(0, now.year - int(item.year))
        year_fresh = math.exp(-year_diff / float(cfg.year_tau_years))
        return (1.0 - w) * added_fresh + w * year_fresh
    return added_fresh


def year_proximity(seed: Item, other: Item, cfg: RecommendationConfig) -> float:
    """
    Близость двух фильмов по эпохе:
      * если у обоих есть `movies.year` (OMDb) -> exp(-|y1 - y2| / year_tau_years);
      * иначе fallback на близость `added_at` из `rec_content_meta`.
    """
    if seed.year is not None and other.year is not None and cfg.year_tau_years > 0:
        return math.exp(-abs(int(seed.year) - int(other.year)) / float(cfg.year_tau_years))
    dt_days = abs((seed.added_at - other.added_at).total_seconds()) / 86400.0
    return math.exp(-dt_days / max(1.0, cfg.i2i_year_tau_days))


# ============================================================================ 1. Candidate Generation

def item_similarities(seed_id: int, env: PipelineEnv, pool: Dict[int, Item]) -> Dict[int, float]:
    """
    Сходство «фильм — фильм» для ItemToItem и блока «Похожее»:
        sim = a·cos(жанры) + b·близость_по_году_выпуска(OMDb) + c·совместная_встречаемость.
    """
    cfg, seed = env.cfg, env.snapshot.items.get(seed_id)
    if seed is None:
        return {}
    cooc = repo.load_co_occurrence(env.session, seed_id, cfg.candidate_pool) if env.session is not None else {}
    max_cooc = max(cooc.values(), default=0)
    out: Dict[int, float] = {}
    for cid, it in pool.items():
        if cid == seed_id:
            continue
        g = cosine(seed.vec, it.vec)
        co = (cooc.get(cid, 0) / max_cooc) if max_cooc else 0.0
        if g <= 0.0 and co <= 0.0:
            continue  # только по близости лет — слишком шумный сигнал
        yr = year_proximity(seed, it, cfg)
        out[cid] = cfg.i2i_w_genre * g + cfg.i2i_w_year * yr + cfg.i2i_w_cooc * co
    return out


def trend_key(item: Item, cfg: RecommendationConfig, now: datetime):
    return (item.pop_norm, item.rating_norm(cfg.rating_scale), recency_score(item, cfg, now))


def new_release_score(item: Item, cfg: RecommendationConfig, now: datetime) -> float:
    """Свежесть с временным бустом для новинок: recency_score + new_boost·[тег new]."""
    base = recency_score(item, cfg, now)
    return min(1.0, base + (cfg.new_boost if item.is_new_tag else 0.0))


def is_new_release(item: Item, cfg: RecommendationConfig, now: datetime) -> bool:
    if item.is_new_tag or item.age_days(now) <= cfg.new_window_days:
        return True
    return item.year is not None and (now.year - int(item.year)) <= 1


def cold_start_item_score(item: Item, cfg: RecommendationConfig, now: datetime) -> Tuple[float, str]:
    """Единый скор для гостевого профиля и холодного старта (< cold_start_max_actions)."""
    pop = item.pop_norm
    rat = item.rating_norm(cfg.rating_scale)
    fresh = new_release_score(item, cfg, now)
    parts = {"trending": 0.50 * pop, "top_rated": 0.30 * rat, "new_release": 0.20 * fresh}
    total = sum(parts.values())
    reason = max(parts, key=parts.get) if total > 0 else "trending"
    return total, reason


class GenreProfileGenerator:
    """Контент, жанры которого имеют максимальное косинусное сходство с вектором баллов пользователя."""
    name = "genre_profile"

    def generate(self, ctx: UserContext, env: PipelineEnv) -> List[int]:
        if not ctx.vector:
            return []
        scored = [(cosine(ctx.vector, it.vec), cid) for cid, it in ctx.eligible.items()]
        scored = [s for s in scored if s[0] > 0]
        scored.sort(key=lambda x: (-x[0], -x[1]))
        return [cid for _, cid in scored[: env.cfg.candidate_pool]]


class SimilarUsersGenerator:
    """
    User-based CF: Top-K соседей по косинусному сходству жанровых векторов (включая синтетических);
    кандидаты — фильмы с высоким положительным сигналом у соседей.
    Побочно заполняет ctx.collab (нормализованный CollabScore) для этапа ранжирования.
    """
    name = "similar_users"

    def generate(
        self,
        ctx: UserContext,
        env: PipelineEnv,
        *,
        allowed_ids: Optional[Set[int]] = None,
    ) -> List[int]:
        cfg = env.cfg
        if ctx.user_id is None or not ctx.vector or env.session is None:
            return []
        sims: List[Tuple[str, float]] = []
        for uid, vec in env.snapshot.user_vectors.items():
            if uid == ctx.user_id:
                continue
            s = cosine(ctx.vector, vec)
            if s >= cfg.neighbor_min_similarity:
                sims.append((uid, s))
        sims.sort(key=lambda x: (-x[1], x[0]))
        ctx.neighbors = sims[: cfg.neighbors_k]
        if not ctx.neighbors:
            return []
        weight = dict(ctx.neighbors)
        raw: Dict[int, float] = defaultdict(float)
        target_pool = allowed_ids if allowed_ids is not None else set(ctx.eligible.keys())
        for uid, cid, score in repo.load_neighbor_item_scores(env.session, list(weight), cfg.neighbor_min_item_score):
            if cid in target_pool:
                raw[cid] += weight[uid] * score
        top = max(raw.values(), default=0.0)
        ctx.collab = {cid: v / top for cid, v in raw.items()} if top > 0 else {}
        return [cid for cid, _ in sorted(raw.items(), key=lambda x: (-x[1], -x[0]))[: cfg.candidate_pool]]


class ItemToItemGenerator:
    """Контент, похожий на недавние фильмы пользователя (жанры + год выпуска + совместная встречаемость)."""
    name = "item_to_item"

    def generate(self, ctx: UserContext, env: PipelineEnv) -> List[int]:
        best: Dict[int, float] = {}
        for seed in ctx.recent_items[: env.cfg.i2i_seed_count]:
            for cid, sim in item_similarities(seed, env, ctx.eligible).items():
                best[cid] = max(best.get(cid, 0.0), sim)
        return [cid for cid, _ in sorted(best.items(), key=lambda x: (-x[1], -x[0]))[: env.cfg.candidate_pool]]


class TrendingGenerator:
    name = "trending"

    def generate(self, ctx: UserContext, env: PipelineEnv) -> List[int]:
        items = sorted(ctx.eligible.values(), key=lambda it: trend_key(it, env.cfg, env.now), reverse=True)
        return [it.id for it in items[: env.cfg.candidate_pool // 2]]


class NewReleasesGenerator:
    name = "new_releases"

    def generate(self, ctx: UserContext, env: PipelineEnv) -> List[int]:
        fresh = [it for it in ctx.eligible.values() if is_new_release(it, env.cfg, env.now)]
        fresh.sort(key=lambda it: (-new_release_score(it, env.cfg, env.now), it.age_days(env.now)))
        return [it.id for it in fresh[: env.cfg.candidate_pool // 2]]


# ============================================================================ 2. Ranking

class LinearRanker:
    """Score(u, i) = w1·Sim_genre(u, i) + w2·ItemPop(i) + w3·Recency(i) + w4·CollabScore(u, i)."""

    def score(self, item: Item, ctx: UserContext, env: PipelineEnv) -> Tuple[float, Dict[str, float]]:
        cfg = env.cfg
        feats = {
            "genre": cosine(ctx.vector, item.vec),
            "pop": item.pop_norm,
            "recency": recency_score(item, cfg, env.now),
            "collab": ctx.collab.get(item.id, 0.0),
        }
        total = (
            cfg.w_genre * feats["genre"]
            + cfg.w_pop * feats["pop"]
            + cfg.w_recency * feats["recency"]
            + cfg.w_collab * feats["collab"]
        )
        return total, feats

    def rank(
        self,
        candidate_ids: Iterable[int],
        sources: Dict[int, List[str]],
        ctx: UserContext,
        env: PipelineEnv,
    ) -> List[RankedItem]:
        ranked: List[RankedItem] = []
        for cid in candidate_ids:
            it = env.snapshot.items.get(cid)
            if it is None:
                continue
            total, feats = self.score(it, ctx, env)
            weighted = {
                "genre": env.cfg.w_genre * feats["genre"],
                "pop": env.cfg.w_pop * feats["pop"],
                "recency": env.cfg.w_recency * feats["recency"],
                "collab": env.cfg.w_collab * feats["collab"],
            }
            reason = max(weighted, key=weighted.get) if total > 0 else None
            ranked.append(RankedItem(it, round(total, 6), reason, sources.get(cid, [])))
        ranked.sort(key=lambda r: (-r.score, -r.item.id))
        return ranked


# ============================================================================ 3. Business logic & soft pool ranking

def apply_business_rules(
    ranked: Sequence[RankedItem],
    ctx: UserContext,
    limit: int,
    exclude: Optional[Set[int]] = None,
) -> List[RankedItem]:
    """Исключает просмотренное (>= 90 %), учитывает возрастной рейтинг, убирает дубликаты, режет полку."""
    exclude = exclude or set()
    seen: Set[int] = set()
    out: List[RankedItem] = []
    for r in ranked:
        cid = r.item.id
        if cid in seen or cid in exclude or cid in ctx.watched or not age_allowed(r.item, ctx.age_limit):
            continue
        seen.add(cid)
        out.append(r)
        if len(out) >= limit:
            break
    return out


def rank_pool(
    pool_items: Sequence[Item],
    strategy_name: str,
    ctx: UserContext,
    env: PipelineEnv,
    limit: int,
    *,
    watched_penalty: Optional[float] = None,
    exclude: Optional[Set[int]] = None,
) -> List[RankedItem]:
    """
    Мягкое ранжирование фиксированного пула (для Hero Banner, «Для вас» и `rank_candidates`).
    В отличие от `apply_business_rules`, уже просмотренные фильмы (`completed = 1`) НЕ удаляются,
    а получают понижающий множитель `watched_penalty` (по умолчанию 0.3) и уходят в конец выдачи —
    благодаря этому слайдер и витрина не пустеют даже на небольшом каталоге.
    """
    exclude = exclude or set()
    penalty = env.cfg.watched_penalty if watched_penalty is None else float(watched_penalty)
    penalty = max(0.0, min(1.0, penalty))

    filtered: List[Item] = []
    seen_ids: Set[int] = set()
    for it in pool_items:
        if it.id in seen_ids or it.id in exclude or not age_allowed(it, ctx.age_limit):
            continue
        seen_ids.add(it.id)
        filtered.append(it)

    if not filtered:
        return []

    if strategy_name in ("hybrid", "personal") and ctx.user_id is not None and ctx.vector:
        SimilarUsersGenerator().generate(ctx, env, allowed_ids=seen_ids)

    ranker = LinearRanker()
    scored_rows: List[Tuple[float, int, float, int, RankedItem]] = []
    for it in filtered:
        cold_val, cold_reason = cold_start_item_score(it, env.cfg, env.now)
        if strategy_name == "cold_start" or ctx.user_id is None:
            score, reason, srcs = cold_val, cold_reason, ["guest_cold_start" if ctx.user_id is None else "cold_start"]
        else:
            pers_val, feats = ranker.score(it, ctx, env)
            weighted = {
                "genre": env.cfg.w_genre * feats["genre"],
                "pop": env.cfg.w_pop * feats["pop"],
                "recency": env.cfg.w_recency * feats["recency"],
                "collab": env.cfg.w_collab * feats["collab"],
            }
            pers_reason = max(weighted, key=weighted.get) if pers_val > 0 else cold_reason
            if strategy_name == "hybrid":
                score = 0.5 * pers_val + 0.5 * cold_val
                reason = pers_reason if pers_val >= cold_val else cold_reason
                srcs = ["hybrid"]
            else:
                score = pers_val
                reason = pers_reason
                srcs = ["personal"]

        is_watched = it.id in ctx.watched
        if is_watched and penalty < 1.0:
            score *= penalty
            reason = "watched_fallback"

        ranked_item = RankedItem(it, round(score, 6), reason, srcs)
        # Непросмотренные всегда имеют приоритет при равном скоре
        scored_rows.append((-ranked_item.score, 1 if (is_watched and penalty < 1.0) else 0, -(it.rating or 0.0), -it.id, ranked_item))

    scored_rows.sort(key=lambda row: row[:4])
    return [row[4] for row in scored_rows[:limit]]


class RecommendationPipeline:
    def __init__(self, generators: Sequence, ranker: Optional[LinearRanker] = None):
        self.generators = list(generators)
        self.ranker = ranker or LinearRanker()

    def run(
        self,
        ctx: UserContext,
        env: PipelineEnv,
        limit: int,
        exclude: Optional[Set[int]] = None,
    ) -> List[RankedItem]:
        sources: Dict[int, List[str]] = defaultdict(list)
        order: List[int] = []
        for gen in self.generators:  # генераторы идут по порядку: SimilarUsers заполняет ctx.collab до ранжирования
            for cid in gen.generate(ctx, env):
                if cid not in sources:
                    order.append(cid)
                if gen.name not in sources[cid]:
                    sources[cid].append(gen.name)
        ranked = self.ranker.rank(order, sources, ctx, env)
        return apply_business_rules(ranked, ctx, limit, exclude)
