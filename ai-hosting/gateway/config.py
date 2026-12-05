"""Настройки шлюза. Всё берётся из переменных окружения (см. .env.example)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Mapping

DEFAULT_DEMO_PROMPT = (
    "Ты — демонстрационный ИИ-ассистент сервиса приватного ИИ для бизнеса. "
    "Отвечай по-русски, коротко и по делу. Ты работаешь на небольшой модели, поэтому если не уверен в ответе — "
    "так и скажи, не выдумывай факты, цифры и ссылки. Не проси у пользователя персональные данные."
)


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


def parse_list(raw: str) -> tuple[str, ...]:
    return tuple(x.strip() for x in raw.split(",") if x.strip())


def parse_bool(raw: str) -> bool:
    return raw.strip().lower() in {"1", "true", "yes", "on"}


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

    # --- Сайт ---
    # Папка со статикой (лендинг + демо-чат). Пусто — шлюз отдаёт только API.
    site_dir: str = ""
    # Если сайт лежит на другом домене (например, GitHub Pages) — его адрес(а) через запятую.
    cors_origins: tuple[str, ...] = ()

    # --- Публичный демо-чат (без ключа, поэтому жёстко ограничен) ---
    demo_enabled: bool = False
    demo_model: str = "assistant"
    demo_max_tokens: int = 400
    demo_ip_rpm: int = 6            # запросов в минуту с одного IP
    demo_ip_daily: int = 40         # запросов в сутки с одного IP
    demo_daily_tokens: int = 200_000  # общий бюджет демо в сутки (МСК): упёрлись — демо отдыхает до завтра
    demo_max_messages: int = 10
    demo_max_input_chars: int = 2000
    demo_system_prompt: str = DEFAULT_DEMO_PROMPT

    # --- Заявки с лендинга ---
    lead_ip_daily: int = 5
    # Необязательно: уведомление «пришла заявка №N» в Telegram. Персональные данные в сообщение НЕ попадают.
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""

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
            site_dir=env.get("SITE_DIR", d.site_dir),
            cors_origins=parse_list(env.get("CORS_ORIGINS", "")),
            demo_enabled=parse_bool(env.get("DEMO_ENABLED", "")),
            demo_model=env.get("DEMO_MODEL", d.demo_model),
            demo_max_tokens=int(env.get("DEMO_MAX_TOKENS", d.demo_max_tokens)),
            demo_ip_rpm=int(env.get("DEMO_IP_RPM", d.demo_ip_rpm)),
            demo_ip_daily=int(env.get("DEMO_IP_DAILY", d.demo_ip_daily)),
            demo_daily_tokens=int(env.get("DEMO_DAILY_TOKENS", d.demo_daily_tokens)),
            demo_max_messages=int(env.get("DEMO_MAX_MESSAGES", d.demo_max_messages)),
            demo_max_input_chars=int(env.get("DEMO_MAX_INPUT_CHARS", d.demo_max_input_chars)),
            demo_system_prompt=env.get("DEMO_SYSTEM_PROMPT", d.demo_system_prompt),
            lead_ip_daily=int(env.get("LEAD_IP_DAILY", d.lead_ip_daily)),
            telegram_bot_token=env.get("TELEGRAM_BOT_TOKEN", d.telegram_bot_token),
            telegram_chat_id=env.get("TELEGRAM_CHAT_ID", d.telegram_chat_id),
        )
