#!/usr/bin/env python3
"""Базовое нагрузочное и resilience-тестирование живого окружения Bochflix.

Запуск:
    BOCHFLIX_BASE_URL=http://localhost:8080 .venv/bin/python e2e/load_test.py
    # или с явным параметром:
    .venv/bin/python e2e/load_test.py --base-url http://localhost:8080
"""

from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
import secrets
import statistics
import sys
import time
from typing import Any, Callable, Dict, List, Tuple
from urllib.parse import urlparse

import httpx


def _percentile(values: List[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = (len(ordered) - 1) * (p / 100.0)
    lo = int(idx)
    hi = min(lo + 1, len(ordered) - 1)
    frac = idx - lo
    return ordered[lo] * (1.0 - frac) + ordered[hi] * frac


def _run_concurrent(
    name: str,
    workers: int,
    total_requests: int,
    fn: Callable[[int], int],
) -> Dict[str, Any]:
    latencies_ms: List[float] = []
    status_counts: Counter[int] = Counter()
    errors = 0

    t0 = time.perf_counter()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = []
        for idx in range(total_requests):
            def _wrapped(i: int = idx) -> Tuple[int, float]:
                s = time.perf_counter()
                code = fn(i)
                return code, (time.perf_counter() - s) * 1000.0

            futures.append(pool.submit(_wrapped))

        for fut in as_completed(futures):
            try:
                code, elapsed_ms = fut.result()
                status_counts[code] += 1
                latencies_ms.append(elapsed_ms)
                if code >= 500 or code == 0:
                    errors += 1
            except Exception:
                errors += 1
                status_counts[0] += 1

    wall_s = max(time.perf_counter() - t0, 1e-6)
    ok_2xx = sum(cnt for code, cnt in status_counts.items() if 200 <= code < 300)
    return {
        "scenario": name,
        "workers": workers,
        "total_requests": total_requests,
        "wall_time_s": round(wall_s, 3),
        "rps": round(total_requests / wall_s, 1),
        "ok_2xx": ok_2xx,
        "server_errors_5xx": errors,
        "status_codes": dict(sorted(status_counts.items())),
        "p50_ms": round(statistics.median(latencies_ms), 2) if latencies_ms else 0.0,
        "p95_ms": round(_percentile(latencies_ms, 95), 2),
        "p99_ms": round(_percentile(latencies_ms, 99), 2),
        "max_ms": round(max(latencies_ms), 2) if latencies_ms else 0.0,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Нагрузочное тестирование Bochflix")
    parser.add_argument(
        "--base-url",
        default=os.getenv("BOCHFLIX_BASE_URL") or os.getenv("BASE_URL"),
        help="Базовый URL уже поднятого стенда (напр. http://localhost:8080)",
    )
    parser.add_argument("--json-out", default=None, help="Путь для сохранения отчёта в JSON")
    args = parser.parse_args()

    if not args.base_url:
        print("Ошибка: укажите --base-url или BOCHFLIX_BASE_URL.", file=sys.stderr)
        return 2

    base_url = args.base_url.strip().rstrip("/")
    parsed = urlparse(base_url)
    origin = f"{parsed.scheme}://{parsed.netloc}"

    # Предварительная проверка доступности и получение тестового фильма
    with httpx.Client(base_url=base_url, headers={"Origin": origin}, timeout=10.0) as probe:
        r_movies = probe.get("/api/movies", params={"limit": 5})
        if r_movies.status_code != 200 or not r_movies.json():
            print(f"Стенд недоступен или каталог пуст: {r_movies.status_code}", file=sys.stderr)
            return 1
        movies = r_movies.json()
        sample_movie = movies[0]
        sample_id = int(sample_movie["id"])
        sample_pnr = str(sample_movie["pnr"])
        sample_q = str(sample_movie["title"]).strip()[:4] or "а"

    results: List[Dict[str, Any]] = []

    # L1: Конкурентное чтение главной витрины и каталога (HTTP/1.1 keep-alive, в пределах Nginx api_limit burst=40)
    time.sleep(1.5)
    catalog_paths = [
        "/api/banners",
        "/api/catalog/categories",
        "/api/movies",
        f"/api/movies/{sample_pnr}",
    ]
    pool_limits = httpx.Limits(max_connections=32, max_keepalive_connections=32)

    with httpx.Client(base_url=base_url, timeout=10.0, limits=pool_limits) as l1_client:
        results.append(
            _run_concurrent(
                "L1: Каталог, баннеры и карточки (чтение)",
                workers=10,
                total_requests=40,
                fn=lambda i: l1_client.get(catalog_paths[i % len(catalog_paths)]).status_code,
            )
        )
    time.sleep(2.0)

    # L2: Конкурентный каскадный поиск
    search_queries = [sample_q, sample_q[:2], "а", "zz_empty_query"]

    with httpx.Client(base_url=base_url, timeout=10.0, limits=pool_limits) as l2_client:
        results.append(
            _run_concurrent(
                "L2: Каскадный поиск (/api/movies/search)",
                workers=10,
                total_requests=40,
                fn=lambda i: l2_client.get(
                    "/api/movies/search", params={"q": search_queries[i % len(search_queries)]}
                ).status_code,
            )
        )
    time.sleep(2.0)

    # L3: Авторизованный поток (чтение /auth/me, избранного, рекомендаций + запись прогресса под SQLite WAL)
    username = f"load_u_{secrets.token_hex(4)}"
    password = f"LoadPass_{secrets.token_hex(5)}!"
    with httpx.Client(base_url=base_url, headers={"Origin": origin}, timeout=10.0) as auth_c:
        reg = auth_c.post("/auth/registration", json={"username": username, "password": password})
        if reg.status_code == 429:
            time.sleep(13.0)
            reg = auth_c.post("/auth/registration", json={"username": username, "password": password})
        assert reg.status_code in (200, 201), f"Reg failed: {reg.status_code} {reg.text}"
        login = auth_c.post("/auth/login", json={"username": username, "password": password})
        assert login.status_code == 200, f"Login failed: {login.status_code} {login.text}"
        cookies = dict(auth_c.cookies)

    with httpx.Client(
        base_url=base_url,
        headers={"Origin": origin},
        cookies=cookies,
        timeout=10.0,
        limits=pool_limits,
    ) as l3_client:
        def _l3_call(i: int) -> int:
            mod = i % 4
            if mod == 0:
                return l3_client.get("/auth/me").status_code
            if mod == 1:
                return l3_client.get("/api/user/favorites/ids").status_code
            if mod == 2:
                return l3_client.post("/api/recommendations/for-you", json={"limit": 10}).status_code
            return l3_client.post("/api/user/progress", json={"movie_id": sample_id, "position": 10 + i}).status_code

        results.append(
            _run_concurrent("L3: Авторизованный поток (auth/library/rec/WAL)", workers=8, total_requests=28, fn=_l3_call)
        )

    # Очистка данных нагрузочного пользователя
    with httpx.Client(base_url=base_url, headers={"Origin": origin}, cookies=cookies, timeout=10.0) as clean_c:
        clean_c.delete("/api/user/history")
        clean_c.post("/auth/logout-all")

    time.sleep(1.0)

    # L4: Проверка защитных механизмов под нагрузкой (413 MaxBodySizeMiddleware + 429 rate-limit на /auth/login)
    oversized = ('{"username":"x","password":"' + ("a" * 70_000) + '"}').encode("utf-8")
    with httpx.Client(base_url=base_url, headers={"Origin": origin}, timeout=10.0) as sec_c:
        r413 = sec_c.post("/auth/login", content=oversized, headers={"Content-Type": "application/json"})

    fake_user = f"nonexistent_rl_{secrets.token_hex(4)}"

    with httpx.Client(base_url=base_url, headers={"Origin": origin}, timeout=10.0, limits=pool_limits) as l4_client:
        l4_res = _run_concurrent(
            "L4: Стресс-проверка rate-limit (/auth/login burst)",
            workers=6,
            total_requests=15,
            fn=lambda i: l4_client.post(
                "/auth/login", json={"username": fake_user, "password": f"WrongPass_{i}!"}
            ).status_code,
        )
    l4_res["oversized_body_status"] = r413.status_code
    results.append(l4_res)

    summary = {"base_url": base_url, "scenarios": results}
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if args.json_out:
        with open(args.json_out, "w", encoding="utf-8") as f:
            json.dump(summary, f, ensure_ascii=False, indent=2)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
