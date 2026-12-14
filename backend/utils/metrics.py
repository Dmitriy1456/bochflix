"""Лёгкий in-memory сборщик метрик производительности и ошибок для мониторинга Bochflix."""

from __future__ import annotations

from collections import Counter, deque
import threading
import time
from typing import Any, Deque, Dict, List


class RuntimeMetrics:
    """Потокобезопасные метрики HTTP-запросов: RPS, латентность p50/p95/max и частота ошибок."""

    def __init__(self, max_latency_samples: int = 2000) -> None:
        self._lock = threading.Lock()
        self._started_at = time.time()
        self._total_requests = 0
        self._errors_4xx = 0
        self._errors_5xx = 0
        self._status_counts: Counter[int] = Counter()
        self._latencies_ms: Deque[float] = deque(maxlen=max_latency_samples)

    def record(self, status_code: int, elapsed_ms: float) -> None:
        with self._lock:
            self._total_requests += 1
            self._status_counts[status_code] += 1
            if 400 <= status_code < 500:
                self._errors_4xx += 1
            elif status_code >= 500:
                self._errors_5xx += 1
            self._latencies_ms.append(elapsed_ms)

    @staticmethod
    def _percentile(ordered: List[float], p: float) -> float:
        if not ordered:
            return 0.0
        idx = (len(ordered) - 1) * (p / 100.0)
        lo = int(idx)
        hi = min(lo + 1, len(ordered) - 1)
        frac = idx - lo
        return ordered[lo] * (1.0 - frac) + ordered[hi] * frac

    def snapshot(self, *, env: str, release_version: str) -> Dict[str, Any]:
        with self._lock:
            total = self._total_requests
            e4 = self._errors_4xx
            e5 = self._errors_5xx
            counts = {str(k): v for k, v in sorted(self._status_counts.items())}
            samples = sorted(self._latencies_ms)
            uptime = max(time.time() - self._started_at, 0.001)

        avg_ms = (sum(samples) / len(samples)) if samples else 0.0
        p50_ms = self._percentile(samples, 50.0)
        p95_ms = self._percentile(samples, 95.0)
        max_ms = samples[-1] if samples else 0.0
        error_rate_5xx = (e5 / total * 100.0) if total else 0.0
        error_rate_all = ((e4 + e5) / total * 100.0) if total else 0.0

        return {
            "service": "bochflix",
            "env": env,
            "release_version": release_version,
            "uptime_sec": round(uptime, 1),
            "requests": {
                "total": total,
                "errors_4xx": e4,
                "errors_5xx": e5,
                "error_rate_5xx_pct": round(error_rate_5xx, 3),
                "error_rate_all_pct": round(error_rate_all, 3),
                "status_counts": counts,
            },
            "latency_ms": {
                "samples": len(samples),
                "avg": round(avg_ms, 2),
                "p50": round(p50_ms, 2),
                "p95": round(p95_ms, 2),
                "max": round(max_ms, 2),
            },
        }

    def to_prometheus(self, *, env: str, release_version: str) -> str:
        snap = self.snapshot(env=env, release_version=release_version)
        req = snap["requests"]
        lat = snap["latency_ms"]
        labels = f'env="{env}",version="{release_version}"'
        lines = [
            "# HELP bochflix_uptime_seconds Process uptime in seconds",
            "# TYPE bochflix_uptime_seconds gauge",
            f"bochflix_uptime_seconds{{{labels}}} {snap['uptime_sec']}",
            "# HELP bochflix_http_requests_total Total HTTP requests processed",
            "# TYPE bochflix_http_requests_total counter",
            f"bochflix_http_requests_total{{{labels}}} {req['total']}",
            "# HELP bochflix_http_errors_5xx_total Total HTTP 5xx server errors",
            "# TYPE bochflix_http_errors_5xx_total counter",
            f"bochflix_http_errors_5xx_total{{{labels}}} {req['errors_5xx']}",
            "# HELP bochflix_http_latency_p50_ms Rolling p50 request latency in ms",
            "# TYPE bochflix_http_latency_p50_ms gauge",
            f"bochflix_http_latency_p50_ms{{{labels}}} {lat['p50']}",
            "# HELP bochflix_http_latency_p95_ms Rolling p95 request latency in ms",
            "# TYPE bochflix_http_latency_p95_ms gauge",
            f"bochflix_http_latency_p95_ms{{{labels}}} {lat['p95']}",
        ]
        return "\n".join(lines) + "\n"


runtime_metrics = RuntimeMetrics()


class MetricsMiddleware:
    """ASGI middleware: замеряет время отклика и статусы всех HTTP-запросов (кроме /metrics)."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "/")
        if path == "/metrics":
            await self.app(scope, receive, send)
            return

        start = time.perf_counter()
        captured_status = 500

        async def send_wrapper(message):
            nonlocal captured_status
            if message["type"] == "http.response.start":
                captured_status = int(message.get("status", 500))
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            elapsed_ms = (time.perf_counter() - start) * 1000.0
            runtime_metrics.record(captured_status, elapsed_ms)
