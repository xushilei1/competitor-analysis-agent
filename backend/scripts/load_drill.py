"""负载冒烟脚本（M4 负载演练）：并发请求 /healthz 统计吞吐与延迟分位。

用法：`python scripts/load_drill.py --base-url http://127.0.0.1:8000 --concurrency 50 --requests 500`
"""

from __future__ import annotations

import argparse
import asyncio
import statistics
import time

import httpx


async def run_drill(base_url: str, concurrency: int, total_requests: int) -> dict:
    latencies: list[float] = []
    errors = 0
    semaphore = asyncio.Semaphore(concurrency)

    async with httpx.AsyncClient(base_url=base_url, timeout=20.0) as client:

        async def one() -> None:
            nonlocal errors
            async with semaphore:
                started = time.perf_counter()
                try:
                    response = await client.get("/healthz")
                    if response.status_code != 200:
                        errors += 1
                except httpx.HTTPError:
                    errors += 1
                latencies.append((time.perf_counter() - started) * 1000)

        wall_start = time.perf_counter()
        await asyncio.gather(*(one() for _ in range(total_requests)))
        wall = time.perf_counter() - wall_start

    latencies.sort()
    p50 = latencies[int(len(latencies) * 0.5)] if latencies else 0.0
    p95 = latencies[min(len(latencies) - 1, int(len(latencies) * 0.95))] if latencies else 0.0
    return {
        "requests": total_requests,
        "concurrency": concurrency,
        "errors": errors,
        "rps": round(total_requests / wall, 1) if wall > 0 else 0.0,
        "latency_ms_avg": round(statistics.mean(latencies), 2) if latencies else 0.0,
        "latency_ms_p50": round(p50, 2),
        "latency_ms_p95": round(p95, 2),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="负载冒烟演练")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--concurrency", type=int, default=50)
    parser.add_argument("--requests", type=int, default=500)
    args = parser.parse_args()
    result = asyncio.run(run_drill(args.base_url, args.concurrency, args.requests))
    print(result)
    if result["errors"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
