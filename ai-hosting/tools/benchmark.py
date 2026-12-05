#!/usr/bin/env python3
"""Бенчмарк: сколько токенов в секунду отдаёт сервер при разном числе параллельных запросов.

Работает с любым OpenAI-совместимым API: с самим шлюзом, Ollama, vLLM.

    python tools/benchmark.py --url http://localhost:8080/v1 --key sk-... --model assistant
    python tools/benchmark.py --url http://localhost:11434/v1 --model qwen2.5:1.5b      # напрямую в Ollama

Полученный «агрегатный ток/с» подставляйте в tools/unit_economics.py (--tps).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import sys
import time

import httpx

PROMPT = "Объясни простыми словами, что такое НДС и кто его платит. Ответь развёрнуто."


async def one_request(client: httpx.AsyncClient, url: str, headers: dict, model: str, prompt: str, max_tokens: int):
    started = time.perf_counter()
    first_token_at = None
    tokens = chunks = 0
    payload = {"model": model, "messages": [{"role": "user", "content": prompt}], "max_tokens": max_tokens,
               "stream": True, "stream_options": {"include_usage": True}}
    async with client.stream("POST", f"{url}/chat/completions", headers=headers, json=payload) as resp:
        if resp.status_code != 200:
            raise RuntimeError(f"HTTP {resp.status_code}: {(await resp.aread())[:200]!r}")
        async for line in resp.aiter_lines():
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if not data or data == "[DONE]":
                continue
            obj = json.loads(data)
            if obj.get("usage"):
                tokens = obj["usage"].get("completion_tokens") or tokens
            choices = obj.get("choices") or []
            if choices and (choices[0].get("delta") or {}).get("content"):
                chunks += 1
                if first_token_at is None:
                    first_token_at = time.perf_counter()
    finished = time.perf_counter()
    first_token_at = first_token_at or finished
    tokens = tokens or chunks
    decode_time = max(finished - first_token_at, 1e-6)
    return {"ttft": first_token_at - started, "tokens": tokens, "stream_tps": tokens / decode_time}


async def run_level(client, args, headers, concurrency: int):
    total = max(concurrency * 2, 3)
    gate = asyncio.Semaphore(concurrency)

    async def guarded():
        async with gate:
            return await one_request(client, args.url, headers, args.model, args.prompt, args.max_tokens)

    started = time.perf_counter()
    results = await asyncio.gather(*(guarded() for _ in range(total)))
    wall = time.perf_counter() - started
    ttfts = sorted(r["ttft"] for r in results)
    return {
        "concurrency": concurrency,
        "agg_tps": sum(r["tokens"] for r in results) / wall,
        "stream_tps": statistics.mean(r["stream_tps"] for r in results),
        "ttft_med": statistics.median(ttfts),
        "ttft_max": ttfts[-1],
    }


async def main_async(args) -> int:
    headers = {"Authorization": f"Bearer {args.key}"} if args.key else {}
    levels = [int(x) for x in args.concurrency.split(",")]
    timeout = httpx.Timeout(args.timeout, connect=10)
    async with httpx.AsyncClient(timeout=timeout) as client:
        if not args.no_warmup:
            print("Прогрев (первая загрузка модели в память может занять минуту)...", flush=True)
            await one_request(client, args.url, headers, args.model, "Привет", 8)
        print(f"{'параллельно':>11} {'агрегат ток/с':>14} {'ток/с на поток':>15} {'TTFT медиана, с':>16} {'TTFT макс, с':>13}")
        rows = []
        for level in levels:
            row = await run_level(client, args, headers, level)
            rows.append(row)
            print(f"{row['concurrency']:>11} {row['agg_tps']:>14.1f} {row['stream_tps']:>15.1f} "
                  f"{row['ttft_med']:>16.2f} {row['ttft_max']:>13.2f}", flush=True)
    best = max(rows, key=lambda r: r["agg_tps"])
    print(f"\nЛучший агрегат: {best['agg_tps']:.1f} ток/с при {best['concurrency']} параллельных запросах.")
    print(f"→ MAX_CONCURRENCY={best['concurrency']} в .env шлюза, --tps {best['agg_tps']:.0f} в unit_economics.py")
    if best["stream_tps"] < 5:
        print("⚠ Меньше ~5 ток/с на поток: для живого чата это медленно. Берите модель поменьше или железо мощнее;"
              " для фоновых задач (суммаризация, разбор документов) скорость может быть приемлема.")
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--url", default="http://localhost:8080/v1", help="базовый URL API, включая /v1")
    p.add_argument("--key", default="", help="API-ключ (для прямого Ollama не нужен)")
    p.add_argument("--model", required=True)
    p.add_argument("--concurrency", default="1,2,4", help="уровни параллельности через запятую")
    p.add_argument("--max-tokens", type=int, default=128)
    p.add_argument("--prompt", default=PROMPT)
    p.add_argument("--timeout", type=float, default=300)
    p.add_argument("--no-warmup", action="store_true")
    args = p.parse_args()
    args.url = args.url.rstrip("/")
    try:
        return asyncio.run(main_async(args))
    except (httpx.HTTPError, RuntimeError) as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
