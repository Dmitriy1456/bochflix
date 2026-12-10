"""
CLI для демонстрации и администрирования (запуск из корня проекта):

    python -m recommendations init                # создать таблицы в data/recommendations.db
    python -m recommendations sync-users          # этап A: read-only импорт из data/users.db
    python -m recommendations seed [--users 50]   # сгенерировать синтетических пользователей + пересчёт
    python -m recommendations refresh             # принудительный пересчёт матрицы и кэша
    python -m recommendations matrix [--csv f]    # матрица заинтересованности [user_id, жанры...]
    python -m recommendations demo                # сквозная демонстрация: гость -> гибрид -> персональная
    python -m recommendations clear               # удалить синтетические данные
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path
from typing import List, Optional

from .service import RecommendationService, get_service

DEMO_USER_INDEX = 999999  # synth_999999 — внутри зарезервированного префикса, безопасно удаляется `clear`


def _print_matrix(matrix: dict, limit: int = 8) -> None:
    cols = matrix["columns"]
    print("  " + " | ".join(f"{c[:14]:>14}" for c in cols))
    for row in matrix["rows"][:limit]:
        print("  " + " | ".join(f"{str(v)[:14]:>14}" for v in row))
    if len(matrix["rows"]) > limit:
        print(f"  ... всего строк: {len(matrix['rows'])}")


def _print_ids(label: str, result: dict, limit: int = 5) -> None:
    print(
        f"  [{label}] profile={result['profile_type']} strategy={result['strategy']} "
        f"title=«{result['section_title']}» actions={result['positive_actions']}"
    )
    for it in result["items"][:limit]:
        print(f"     - id={it['id']:<4} pnr={it['pnr']:<8} score={it['score']} reason={it['reason']}")


def cmd_demo(svc: RecommendationService) -> None:
    from . import repository as repo
    from .events import EventType
    from .util import utcnow

    print("=== 1. Синтетические пользователи (холодный старт) ===")
    out = svc.seed_synthetic()
    print(
        f"  создано пользователей: {out['users']}, событий: {out['events']}, "
        f"ID {out['user_id_range'][0]}..{out['user_id_range'][1]}"
    )
    for c in out["clusters"].values():
        print(f"  - {c['title']}: {c['users']} польз.; жанры: {', '.join(c['genres'])}")

    print("\n=== 2. Матрица заинтересованности (первые строки) ===")
    _print_matrix(svc.export_matrix())

    print("\n=== 3. Единый гостевой профиль ===")
    _print_ids("hero-banners", svc.recommend_hero_banners(None, force=True))
    _print_ids("for-you", svc.recommend_for_you(None, force=True))

    uid = svc.cfg.make_synthetic_id(DEMO_USER_INDEX)
    snap = svc.get_snapshot(force=True)
    liked_genres = set(next(iter(out["clusters"].values()))["genres"])
    liked = [i for i in snap.items.values() if {snap.genres[g] for g in i.genres} & liked_genres]
    if not liked:
        liked = list(snap.items.values())
    plan = [EventType.ACTIVE_VIEW, EventType.COMPLETED, EventType.FAVORITE_ADDED]

    def push(n_from: int, n_to: int) -> None:
        with svc._rec_session() as s:
            for k in range(n_from, n_to):
                it = liked[k % len(liked)]
                repo.insert_event(s, uid, it.id, plan[k % 3].value, utcnow(), synthetic=True)
            s.commit()
        svc.refresh(sync_users=False)

    print(f"\n=== 4. Новый пользователь {uid}: 0 действий -> cold_start ===")
    _print_ids("for-you", svc.recommend_for_you(uid, force=True))

    print("\n=== 5. После 6 действий -> hybrid ===")
    push(0, 6)
    _print_ids("for-you", svc.recommend_for_you(uid, force=True))

    print("\n=== 6. После 12 действий -> personal ===")
    push(6, 12)
    _print_ids("hero-banners", svc.recommend_hero_banners(uid, force=True))
    _print_ids("for-you", svc.recommend_for_you(uid, force=True))

    print("\n=== 7. Профиль демо-пользователя и ближайшие соседи (cosine) ===")
    print(json.dumps(svc.user_profile(uid), ensure_ascii=False, indent=2))
    print("\nГотово. Удалить тестовые данные: python -m recommendations clear")


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m recommendations",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init")

    p_sync = sub.add_parser("sync-users")
    p_sync.add_argument("--users-db", default=None, help="Путь к users.db (по умолчанию автоопределение)")
    p_sync.add_argument("--no-refresh", action="store_true", help="Не запускать пересчёт профилей после импорта")

    p_seed = sub.add_parser("seed")
    p_seed.add_argument("--users", type=int, default=None)
    p_seed.add_argument("--seed", type=int, default=42)

    p_ref = sub.add_parser("refresh")
    p_ref.add_argument("--no-sync", action="store_true", help="Пропустить синхронизацию users.db")

    p_mat = sub.add_parser("matrix")
    p_mat.add_argument("--csv", default=None)

    sub.add_parser("demo")
    sub.add_parser("clear")
    args = parser.parse_args(argv)

    svc = get_service()
    svc.ensure_schema()
    if args.cmd == "init":
        print("Таблицы рекомендаций созданы (data/recommendations.db).")
    elif args.cmd == "sync-users":
        db_override = Path(args.users_db) if args.users_db else None
        out = {"sync": svc.sync_users_db(db_override)}
        if not args.no_refresh:
            out["refresh"] = svc.refresh(force=True, sync_users=False)
        print(json.dumps(out, ensure_ascii=False, indent=2))
    elif args.cmd == "seed":
        print(json.dumps(svc.seed_synthetic(args.users, args.seed), ensure_ascii=False, indent=2, default=str))
    elif args.cmd == "refresh":
        print(json.dumps(svc.refresh(force=True, sync_users=not args.no_sync), ensure_ascii=False, indent=2))
    elif args.cmd == "matrix":
        m = svc.export_matrix()
        if args.csv:
            with open(args.csv, "w", newline="", encoding="utf-8") as fh:
                w = csv.writer(fh)
                w.writerow(m["columns"])
                w.writerows(m["rows"])
            print(f"Записано {len(m['rows'])} строк в {args.csv}")
        else:
            _print_matrix(m, limit=20)
    elif args.cmd == "demo":
        cmd_demo(svc)
    elif args.cmd == "clear":
        print(json.dumps(svc.clear_synthetic(), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
