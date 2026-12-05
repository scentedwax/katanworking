"""OpenAI-совместимый шлюз перед любым inference-бэкендом (Ollama, vLLM, llama.cpp, аренда GPU).

Что делает: проверяет API-ключ, режет по лимитам, ставит запросы в очередь к бэкенду,
проксирует (в том числе стриминг) и считает токены для биллинга. Дополнительно (по настройкам):
отдаёт сайт (лендинг + демо-чат), принимает заявки и обслуживает публичное демо без ключа.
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
from pathlib import Path
from typing import Any

import httpx
from fastapi import BackgroundTasks, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import MutableHeaders

from .config import Settings
from .db import Database
from .ratelimit import RateLimiter

log = logging.getLogger("gateway")

NULL_USAGE = re.compile(r'"usage"\s*:\s*null')

# Страницы сайта не используют ни внешних ресурсов, ни inline-скриптов/стилей: всё только со своего домена.
CSP = ("default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; connect-src 'self'; "
       "font-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")


class SecurityHeaders:
    """Чистая ASGI-обёртка (не BaseHTTPMiddleware: та ломает отмену стримов при обрыве клиента)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers.setdefault("Content-Security-Policy", CSP)
                headers.setdefault("X-Content-Type-Options", "nosniff")
                headers.setdefault("Referrer-Policy", "same-origin")
            await send(message)

        await self.app(scope, receive, send_with_headers)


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


def client_ip(request: Request) -> str:
    # За реверс-прокси (Caddy/nginx) uvicorn с --proxy-headers подставляет реальный IP из X-Forwarded-For.
    return request.client.host if request.client else "unknown"


def create_app(settings: Settings | None = None, transport: httpx.AsyncBaseTransport | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    if settings.demo_enabled and settings.demo_model not in settings.models:
        raise ValueError(f"DEMO_MODEL '{settings.demo_model}' is not in GATEWAY_MODELS {list(settings.models)}")
    db = Database(settings.db_path)
    limiter = RateLimiter()
    demo_minute, demo_day = RateLimiter(60), RateLimiter(86400)
    lead_day = RateLimiter(86400)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        db.init()
        headers = {"Authorization": f"Bearer {settings.backend_api_key}"} if settings.backend_api_key else {}
        app.state.client = httpx.AsyncClient(
            base_url=settings.backend_url, headers=headers, transport=transport,
            timeout=httpx.Timeout(settings.request_timeout, connect=10.0),
        )
        # Отдельный клиент для внешних уведомлений: без заголовков бэкенда, чтобы ключ бэкенда не утёк третьим лицам.
        app.state.notify_client = httpx.AsyncClient(transport=transport, timeout=10.0)
        app.state.slots = asyncio.Semaphore(settings.max_concurrency)
        app.state.demo_key = db.ensure_demo_key() if settings.demo_enabled else None
        try:
            yield
        finally:
            await app.state.client.aclose()
            await app.state.notify_client.aclose()

    # Документацию API наружу не отдаём: шлюз может быть доступен из интернета.
    app = FastAPI(title="AI Gateway", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(SecurityHeaders)
    if settings.cors_origins:
        app.add_middleware(CORSMiddleware, allow_origins=list(settings.cors_origins), max_age=600,
                           allow_methods=["GET", "POST", "OPTIONS"], allow_headers=["authorization", "content-type"])

    @app.exception_handler(ApiError)
    async def api_error_handler(_: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse(error_body(exc.message, exc.type, exc.code), status_code=exc.status, headers=exc.headers)

    def too_many(message: str, code: str, retry_after: float) -> ApiError:
        return ApiError(429, message, code, "rate_limit_error", {"Retry-After": str(math.ceil(retry_after))})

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

    async def forward(request: Request, key, payload: dict[str, Any], endpoint: str, started: float) -> Response:
        """Общая часть для клиентов с ключом и для публичного демо: лимиты, очередь, проксирование, учёт."""
        public_model = payload.get("model")
        backend_model = settings.models.get(public_model) if isinstance(public_model, str) else None
        if backend_model is None:
            raise ApiError(404, f"The model '{public_model}' does not exist.", "model_not_found")

        retry_after = limiter.check(key["id"], key["rpm_limit"])
        if retry_after:
            raise too_many("Rate limit exceeded. Slow down and retry.", "rate_limit_exceeded", retry_after)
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

    async def proxy(request: Request, endpoint: str) -> Response:
        started = time.monotonic()
        key = await authenticate(request)
        payload = await read_payload(request)
        return await forward(request, key, payload, endpoint, started)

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

    # --- публичное демо (без ключа) -----------------------------------------------------------------
    def clean_demo_messages(payload: dict[str, Any]) -> list[dict[str, str]]:
        raw = payload.get("messages")
        if not isinstance(raw, list) or not raw:
            raise ApiError(400, "'messages' must be a non-empty list.", "invalid_messages")
        messages: list[dict[str, str]] = []
        for m in raw[-settings.demo_max_messages:]:
            # Роль system от клиента не принимаем: системный промпт задаёт только сервер.
            if not isinstance(m, dict) or m.get("role") not in ("user", "assistant") or not isinstance(m.get("content"), str):
                raise ApiError(400, "Each message needs role 'user' or 'assistant' and text content.", "invalid_messages")
            messages.append({"role": m["role"], "content": m["content"]})
        if messages[-1]["role"] != "user" or not messages[-1]["content"].strip():
            raise ApiError(400, "The last message must be a non-empty 'user' message.", "invalid_messages")
        while len(messages) > 1 and sum(len(m["content"]) for m in messages) > settings.demo_max_input_chars:
            messages.pop(0)  # слишком длинную историю обрезаем с начала
        if len(messages[-1]["content"]) > settings.demo_max_input_chars:
            raise ApiError(413, "Message is too long for the demo.", "demo_input_too_long")
        return messages

    @app.post("/demo/chat")
    async def demo_chat(request: Request) -> Response:
        if not settings.demo_enabled:
            raise ApiError(404, "Demo is not enabled.", "not_found")
        started = time.monotonic()
        ip = client_ip(request)
        wait = demo_minute.check(ip, settings.demo_ip_rpm) or demo_day.check(ip, settings.demo_ip_daily)
        if wait:
            raise too_many("Demo limit reached for your address. Try later.", "demo_limit_reached", wait)
        messages = clean_demo_messages(await read_payload(request))
        key = request.app.state.demo_key
        if await run_in_threadpool(db.day_tokens, key["id"]) >= settings.demo_daily_tokens:
            raise ApiError(429, "Demo capacity for today is used up. Try tomorrow.", "demo_budget_exhausted",
                           "rate_limit_error", {"Retry-After": "3600"})
        payload = {"model": settings.demo_model, "stream": True, "max_tokens": settings.demo_max_tokens,
                   "temperature": 0.7,
                   "messages": [{"role": "system", "content": settings.demo_system_prompt}, *messages]}
        return await forward(request, key, payload, "chat/completions", started)

    # --- заявки с лендинга ----------------------------------------------------------------------------
    def text_field(payload: dict[str, Any], name: str, max_len: int, required: bool = False) -> str:
        value = payload.get(name)
        value = value.strip() if isinstance(value, str) else ""
        if required and len(value) < (3 if name == "contact" else 1):
            raise ApiError(400, f"'{name}' is required.", "invalid_field")
        if len(value) > max_len:
            raise ApiError(400, f"'{name}' is too long.", "invalid_field")
        return value

    async def notify_lead(lead_id: int) -> None:
        if not (settings.telegram_bot_token and settings.telegram_chat_id):
            return
        try:
            r = await app.state.notify_client.post(
                f"https://api.telegram.org/bot{settings.telegram_bot_token}/sendMessage",
                json={"chat_id": settings.telegram_chat_id,
                      "text": f"Новая заявка №{lead_id} с сайта. Посмотреть: python -m gateway.admin leads"})
            if r.status_code != 200:
                log.warning("telegram notify: HTTP %s", r.status_code)
        except Exception as exc:  # логируем только тип: в тексте исключения может оказаться адрес с токеном бота
            log.warning("telegram notify failed: %s", type(exc).__name__)

    @app.post("/lead")
    async def lead(request: Request, background: BackgroundTasks) -> dict[str, bool]:
        wait = lead_day.check(client_ip(request), settings.lead_ip_daily)
        if wait:
            raise too_many("Too many submissions from your address. Try later.", "rate_limit_exceeded", wait)
        payload = await read_payload(request)
        if text_field(payload, "website", 200):  # ловушка для ботов: настоящий человек это поле не видит
            return {"ok": True}
        name = text_field(payload, "name", 100, required=True)
        contact = text_field(payload, "contact", 200, required=True)
        company = text_field(payload, "company", 200)
        message = text_field(payload, "message", 2000)
        if payload.get("consent") is not True:
            raise ApiError(400, "Consent to personal data processing is required.", "consent_required")
        lead_id = await run_in_threadpool(db.add_lead, name, company, contact, message)
        background.add_task(notify_lead, lead_id)
        return {"ok": True}

    @app.get("/healthz")
    async def healthz(request: Request) -> JSONResponse:
        try:
            ok = (await request.app.state.client.get("/models", timeout=3.0)).status_code < 500
        except httpx.HTTPError:
            ok = False
        return JSONResponse({"status": "ok" if ok else "degraded", "backend": "up" if ok else "down"},
                            status_code=200 if ok else 503)

    # Сайт монтируем последним: маршруты API выше имеют приоритет.
    if settings.site_dir:
        site = Path(settings.site_dir)
        if not site.is_dir():
            raise RuntimeError(f"SITE_DIR does not exist: {site}")
        app.mount("/", StaticFiles(directory=site, html=True), name="site")

    return app
