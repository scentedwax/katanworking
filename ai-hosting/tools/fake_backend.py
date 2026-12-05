#!/usr/bin/env python3
"""Заглушка OpenAI-совместимого бэкенда: чтобы гонять шлюз и бенчмарк без установленной модели.

    uvicorn tools.fake_backend:app --port 11434        # из папки ai-hosting
    FAKE_TPS=15 FAKE_SLOTS=2 uvicorn tools.fake_backend:app --port 11434

FAKE_TPS — скорость генерации на один поток, FAKE_SLOTS — сколько потоков идут без замедления
(дальше скорость делится — грубо имитирует перегруженное железо).
"""
from __future__ import annotations

import asyncio
import json
import os

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

TPS = float(os.environ.get("FAKE_TPS", "20"))
WORDS = ("Это демонстрационный ответ заглушки. Настоящая модель подключается через переменную BACKEND_URL, "
         "а шлюз, ключи и сайт при этом не меняются. ").split()
SLOTS = int(os.environ.get("FAKE_SLOTS", "2"))
app = FastAPI()
active = 0


@app.get("/v1/models")
async def models():
    return {"object": "list", "data": [{"id": "fake", "object": "model"}]}


@app.post("/v1/chat/completions")
async def chat(request: Request):
    global active
    body = await request.json()
    n = min(int(body.get("max_tokens") or 40), 60)
    prompt_tokens = len(json.dumps(body.get("messages", []), ensure_ascii=False)) // 3
    include_usage = bool((body.get("stream_options") or {}).get("include_usage"))
    usage = {"prompt_tokens": prompt_tokens, "completion_tokens": n, "total_tokens": prompt_tokens + n}

    async def delay():
        await asyncio.sleep(max(active / SLOTS, 1) / TPS)

    if not body.get("stream"):
        active += 1
        try:
            for _ in range(n):
                await delay()
        finally:
            active -= 1
        return JSONResponse({"object": "chat.completion", "model": body.get("model"), "usage": usage,
                             "choices": [{"index": 0, "finish_reason": "stop",
                                          "message": {"role": "assistant", "content": "".join(WORDS[i % len(WORDS)] + " " for i in range(n))}}]})

    async def gen():
        global active
        active += 1
        try:
            for i in range(n):
                await delay()
                chunk = {"object": "chat.completion.chunk", "choices": [{"index": 0, "delta": {"content": WORDS[i % len(WORDS)] + " "}}]}
                if include_usage:
                    chunk["usage"] = None
                yield f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n"
            if include_usage:
                yield f"data: {json.dumps({'object': 'chat.completion.chunk', 'choices': [], 'usage': usage})}\n\n"
            yield "data: [DONE]\n\n"
        finally:
            active -= 1

    return StreamingResponse(gen(), media_type="text/event-stream")
