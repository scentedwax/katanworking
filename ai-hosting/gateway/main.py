"""OpenAI-совместимый шлюз перед любым inference-бэкендом (Ollama, vLLM, llama.cpp, аренда GPU).

Что делает: проверяет API-ключ, режет по лимитам, ставит запросы в очередь к бэкенду,
проксирует (в том числе стриминг) и считает токены для биллинга.
Тексты запросов и ответов нигде не сохраняются.

Запуск:  uvicorn gateway.main:create_app --factory --host 0.0.0.0 --port 8080
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import time
from contextlib import asynccontextmanager
from typing import Any

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from starlette.concurrency import run_in_threadpool

from .config import Settings
from .db import Database
from .ratelimit import RateLimiter

log = logging.getLogger("gateway")

NULL_USAGE = re.compile(r'"usage"\s*:\s*null')


class ApiError(Exception):
    """Ошибка в формате OpenAI, чтобы стандартные SDK клиентов понимали её без доработок."""

    def __init__(self, status: int, message: str, code: str, type_: str = "invalid_request_error",
                 headers: dict[str, str] | None = None):
        super().__init__(message)
        self.status, self.message, self.code, self.type, self.headers = status, message, code, type_, headers or {}


def error_body(message: str, type_: str, code: str) -> dict[str, Any]:
    return {"error": {"message": message, "type": type_, "param": None, "code": code}}


def usage_of(obj: Any) -> tuple[int, int] | None:
    usage = obj.get("usage") if isinstance(obj, dict) else None
    if not isinstance(usage, dict):
        return None
    return int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0)


def estimate_prompt_tokens(payload: dict[str, Any]) -> int:
    """Грубая оценка (≈3 символа на токен), если бэкенд не вернул usage."""
    text = json.dumps(payload.get("messages") or payload.get("input") or "", ensure_ascii=False)
    return max(len(text) // 3, 1)


def create_app(settings: Settings | None = None, transport: httpx.AsyncBaseTransport | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    db = Database(settings.db_path)
    limiter = RateLimiter()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        db.init()
        headers = {"Authorization": f"Bearer {settings.backend_api_key}"} if settings.backend_api_key else {}
        app.state.client = httpx.AsyncClient(
            base_url=settings.backend_url, headers=headers, transport=transport,
            timeout=httpx.Timeout(settings.request_timeout, connect=10.0),
        )
        app.state.slots = asyncio.Semaphore(settings.max_concurrency)
        try:
            yield
        finally:
            await app.state.client.aclose()

    # Документацию API наружу не отдаём: шлюз может быть доступен из интернета.
    app = FastAPI(title="AI Gateway", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.exception_handler(ApiError)
    async def api_error_handler(_: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse(error_body(exc.message, exc.type, exc.code), status_code=exc.status, headers=exc.headers)

    async def authenticate(request: Request):
        scheme, _, token = request.headers.get("authorization", "").partition(" ")
        token = token.strip()
        if scheme.lower() != "bearer" or not token:
            raise ApiError(401, "Missing API key. Send 'Authorization: Bearer <key>'.",
                           "invalid_api_key", "authentication_error")
        row = await run_in_threadpool(db.find_key, token)
        if row is None:
            raise ApiError(401, "Invalid or revoked API key.", "invalid_api_key", "authentication_error")
        return row

    async def read_payload(request: Request) -> dict[str, Any]:
        declared = request.headers.get("content-length", "")
        too_big = ApiError(413, "Request body is too large.", "request_too_large")
        if declared.isdigit() and int(declared) > settings.max_body_bytes:
            raise too_big
        raw = await request.body()
        if len(raw) > settings.max_body_bytes:
            raise too_big
        try:
            payload = json.loads(raw)
        except ValueError:
            raise ApiError(400, "Request body must be valid JSON.", "invalid_json") from None
        if not isinstance(payload, dict):
            raise ApiError(400, "Request body must be a JSON object.", "invalid_json")
        return payload

    def prepare(payload: dict[str, Any], endpoint: str, stream: bool) -> None:
        if endpoint != "chat/completions":
            return
        cap = settings.max_tokens_cap
        for name in ("max_tokens", "max_completion_tokens"):
            value = payload.get(name)
            if isinstance(value, int) and value > cap:
                payload[name] = cap
        if "max_tokens" not in payload and "max_completion_tokens" not in payload:
            payload["max_tokens"] = cap
        if stream:  # без этого бэкенд не пришлёт usage в стриме, а нам нужны токены для биллинга
            opts = payload.get("stream_options")
            payload["stream_options"] = {**opts, "include_usage": True} if isinstance(opts, dict) else {"include_usage": True}

    async def proxy(request: Request, endpoint: str) -> Response:
        started = time.monotonic()
        key = await authenticate(request)
        payload = await read_payload(request)

        public_model = payload.get("model")
        backend_model = settings.models.get(public_model) if isinstance(public_model, str) else None
        if backend_model is None:
            raise ApiError(404, f"The model '{public_model}' does not exist.", "model_not_found")

        retry_after = limiter.check(key["id"], key["rpm_limit"])
        if retry_after:
            raise ApiError(429, "Rate limit exceeded. Slow down and retry.", "rate_limit_exceeded",
                           "rate_limit_error", {"Retry-After": str(math.ceil(retry_after))})
        if await run_in_threadpool(db.month_tokens, key["id"]) >= key["monthly_token_limit"]:
            raise ApiError(429, "Monthly token quota exhausted.", "insufficient_quota", "insufficient_quota")

        stream = bool(payload.get("stream"))
        payload["model"] = backend_model
        prepare(payload, endpoint, stream)
        estimate = estimate_prompt_tokens(payload)

        def record(prompt: int, completion: int, status: int) -> None:
            db.record_usage(key["id"], public_model, endpoint, prompt, completion, status,
                            int((time.monotonic() - started) * 1000))

        slots: asyncio.Semaphore = request.app.state.slots
        client: httpx.AsyncClient = request.app.state.client
        try:
            await asyncio.wait_for(slots.acquire(), settings.queue_timeout)
        except asyncio.TimeoutError:
            raise ApiError(503, "All inference slots are busy. Retry shortly.", "server_overloaded",
                           "server_error", {"Retry-After": "5"}) from None

        try:
            resp = await client.send(client.build_request("POST", f"/{endpoint}", json=payload), stream=True)
        except httpx.HTTPError:
            slots.release()
            record(0, 0, 502)
            raise ApiError(502, "Inference backend is unavailable.", "backend_unavailable", "server_error") from None
        except BaseException:
            slots.release()
            raise

        if not stream or resp.status_code != 200:
            try:
                raw: bytes | None = await resp.aread()
            except httpx.HTTPError:
                raw = None
            finally:
                slots.release()
                await resp.aclose()
            if raw is None:
                record(0, 0, 502)
                raise ApiError(502, "Inference backend dropped the connection.", "backend_unavailable", "server_error")
            usage = None
            if resp.status_code == 200:
                try:
                    usage = usage_of(json.loads(raw))
                except ValueError:
                    pass
            record(*(usage or (estimate, 0)), resp.status_code)
            if resp.status_code >= 500:  # внутренности бэкенда клиенту не показываем
                raise ApiError(502, "Inference backend error.", "backend_error", "server_error")
            return Response(raw, status_code=resp.status_code, media_type="application/json")

        async def sse():
            prompt = completion = chunks = 0
            got_usage, status = False, 200
            try:
                async for line in resp.aiter_lines():
                    if line.startswith("data:"):
                        data = line[5:].strip()
                        if data and data != "[DONE]":
                            usage = None
                            if '"usage"' in data and not NULL_USAGE.search(data):
                                try:
                                    usage = usage_of(json.loads(data))
                                except ValueError:
                                    pass
                            if usage:
                                (prompt, completion), got_usage = usage, True
                            else:
                                chunks += 1
                    yield (line + "\n").encode()
            except httpx.HTTPError:
                status = 502
                err = error_body("Inference backend dropped the connection.", "server_error", "backend_unavailable")
                yield f"data: {json.dumps(err)}\n\n".encode()
            finally:
                slots.release()
                if not got_usage:  # обрыв клиента или бэкенд без usage: считаем чанки ≈ токены
                    prompt, completion = estimate, chunks
                try:
                    record(prompt, completion, status)
                except Exception:
                    log.exception("failed to record usage")
                await resp.aclose()  # закрываем соединение с бэкендом — он прекращает генерацию

        return StreamingResponse(sse(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.post("/v1/chat/completions")
    async def chat_completions(request: Request) -> Response:
        return await proxy(request, "chat/completions")

    @app.post("/v1/embeddings")
    async def embeddings(request: Request) -> Response:
        return await proxy(request, "embeddings")

    @app.get("/v1/models")
    async def list_models(request: Request) -> dict[str, Any]:
        await authenticate(request)
        return {"object": "list",
                "data": [{"id": m, "object": "model", "created": 0, "owned_by": "gateway"} for m in settings.models]}

    @app.get("/healthz")
    async def healthz(request: Request) -> JSONResponse:
        try:
            ok = (await request.app.state.client.get("/models", timeout=3.0)).status_code < 500
        except httpx.HTTPError:
            ok = False
        return JSONResponse({"status": "ok" if ok else "degraded", "backend": "up" if ok else "down"},
                            status_code=200 if ok else 503)

    return app
