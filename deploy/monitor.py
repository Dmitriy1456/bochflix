#!/usr/bin/env python3
"""Мониторинг доступности, задержек и частоты ошибок контуров Staging и Production."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import time
import urllib.request


DEFAULT_TARGETS = {
    "staging": "http://127.0.0.1:18080",
    "production": "http://127.0.0.1:28080",
}


def probe_contour(name: str, base_url: str, p95_warn_ms: float = 500.0, err5xx_warn_pct: float = 1.0) -> dict:
    ts = datetime.now(timezone.utc).isoformat()
    record = {
        "timestamp_utc": ts,
        "contour": name,
        "base_url": base_url,
        "up": False,
        "alerts": [],
    }

    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(f"{base_url}/health", timeout=3.0) as r:
            health = json.loads(r.read().decode("utf-8"))
        probe_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        with urllib.request.urlopen(f"{base_url}/metrics", timeout=3.0) as r:
            metrics = json.loads(r.read().decode("utf-8"))

        record.update(
            {
                "up": health.get("status") == "ok" and bool(health.get("db_ok")),
                "health_probe_ms": probe_ms,
                "version": health.get("version"),
                "env": health.get("env"),
                "uptime_sec": health.get("uptime_sec"),
                "requests_total": metrics["requests"]["total"],
                "errors_5xx": metrics["requests"]["errors_5xx"],
                "error_rate_5xx_pct": metrics["requests"]["error_rate_5xx_pct"],
                "latency_p50_ms": metrics["latency_ms"]["p50"],
                "latency_p95_ms": metrics["latency_ms"]["p95"],
                "latency_max_ms": metrics["latency_ms"]["max"],
            }
        )
        if not record["up"]:
            record["alerts"].append("HEALTH_DEGRADED")
        if record["latency_p95_ms"] > p95_warn_ms:
            record["alerts"].append(f"HIGH_P95_LATENCY>{p95_warn_ms}ms")
        if record["error_rate_5xx_pct"] > err5xx_warn_pct:
            record["alerts"].append(f"HIGH_5XX_RATE>{err5xx_warn_pct}%")
    except Exception as exc:
        record["error"] = str(exc)
        record["alerts"].append("CONTOUR_DOWN")

    return record


def main() -> int:
    parser = argparse.ArgumentParser(description="Проверка здоровья и метрик Staging и Production")
    parser.add_argument(
        "--deploy-root",
        default=os.getenv("BOCHFLIX_DEPLOY_ROOT", str(Path.home() / ".bochflix-deploy")),
    )
    args = parser.parse_args()

    out_log = Path(args.deploy_root).expanduser().resolve() / "monitoring" / "metrics.jsonl"
    out_log.parent.mkdir(parents=True, exist_ok=True)

    results = []
    any_down = False
    for name, url in DEFAULT_TARGETS.items():
        rec = probe_contour(name, url)
        results.append(rec)
        if not rec["up"]:
            any_down = True
        with open(out_log, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    print(json.dumps(results, ensure_ascii=False, indent=2))
    return 1 if any_down else 0


if __name__ == "__main__":
    raise SystemExit(main())
