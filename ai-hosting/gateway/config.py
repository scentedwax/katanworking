"""Настройки шлюза. Всё берётся из переменных окружения (см. .env.example)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Mapping


def parse_models(raw: str) -> dict[str, str]:
    """'assistant=qwen2.5:1.5b,embed=nomic-embed-text' -> {публичное имя: имя в бэкенде}.

    Клиенты видят только публичное имя, поэтому модель за ним можно менять
    (другая модель, другой бэкенд), не ломая интеграции клиентов.
    """
    models: dict[str, str] = {}
    for item in raw.split(","):
        item = item.strip()
        if not item:
            continue
        public, sep, backend = item.partition("=")
        public = public.strip()
        backend = backend.strip() if sep else public
        if public:
            models[public] = backend or public
    return models


@dataclass(frozen=True)
class Settings:
    # Куда проксируем: Ollama, vLLM, llama.cpp server или арендованный GPU — любой OpenAI-совместимый API.
    backend_url: str = "http://localhost:11434/v1"
    backend_api_key: str = ""
    models: dict[str, str] = field(default_factory=lambda: {"assistant": "qwen2.5:1.5b"})
    db_path: str = "data/gateway.db"
    # Сколько запросов одновременно отдаём бэкенду. На слабом ПК держите 1-2:
    # остальные ждут в очереди до queue_timeout секунд, потом получают 503.
    max_concurrency: int = 2
    queue_timeout: float = 30.0
    request_timeout: float = 300.0
    max_body_bytes: int = 1_000_000
    # Потолок max_tokens на один ответ: защита бэкенда от «бесконечных» генераций.
    max_tokens_cap: int = 2048
    # Значения по умолчанию для новых ключей.
    default_rpm: int = 30
    default_monthly_tokens: int = 1_000_000

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Settings":
        env = os.environ if env is None else env
        d = cls()
        models = parse_models(env.get("GATEWAY_MODELS", "")) or d.models
        return cls(
            backend_url=env.get("BACKEND_URL", d.backend_url).rstrip("/"),
            backend_api_key=env.get("BACKEND_API_KEY", d.backend_api_key),
            models=models,
            db_path=env.get("GATEWAY_DB", d.db_path),
            max_concurrency=int(env.get("MAX_CONCURRENCY", d.max_concurrency)),
            queue_timeout=float(env.get("QUEUE_TIMEOUT", d.queue_timeout)),
            request_timeout=float(env.get("REQUEST_TIMEOUT", d.request_timeout)),
            max_body_bytes=int(env.get("MAX_BODY_BYTES", d.max_body_bytes)),
            max_tokens_cap=int(env.get("MAX_TOKENS_CAP", d.max_tokens_cap)),
            default_rpm=int(env.get("DEFAULT_RPM", d.default_rpm)),
            default_monthly_tokens=int(env.get("DEFAULT_MONTHLY_TOKENS", d.default_monthly_tokens)),
        )
