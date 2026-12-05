import asyncio
import json
from contextlib import contextmanager
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from gateway import admin
from gateway.config import Settings, parse_models
from gateway.db import Database, month_bounds
from gateway.main import create_app
from gateway.ratelimit import RateLimiter

BODY = {"model": "assistant", "messages": [{"role": "user", "content": "Привет"}]}
CHAT_JSON = {
    "id": "x", "object": "chat.completion",
    "choices": [{"index": 0, "message": {"role": "assistant", "content": "Привет"}, "finish_reason": "stop"}],
    "usage": {"prompt_tokens": 12, "completion_tokens": 5, "total_tokens": 17},
}


def sse(*events) -> bytes:
    return "".join(
        f"data: {e if isinstance(e, str) else json.dumps(e, ensure_ascii=False)}\n\n" for e in events
    ).encode()


def delta(text):
    return {"choices": [{"delta": {"content": text}}], "usage": None}


STREAM_WITH_USAGE = sse(
    delta(""), delta("При"), delta("вет"),
    {"choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12}},
    "[DONE]",
)
STREAM_NO_USAGE = sse(delta("а"), delta("б"), delta("в"), "[DONE]")


def sse_response(content: bytes) -> httpx.Response:
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=content)


@contextmanager
def make_env(tmp_path, *, rpm=100, monthly=1_000_000, handler=None, **settings_kw):
    settings = Settings(db_path=str(tmp_path / "t.db"), models={"assistant": "qwen-test"}, **settings_kw)
    seen = []

    def transport_handler(request):
        seen.append(request)
        return handler(request) if handler else httpx.Response(200, json=CHAT_JSON)

    app = create_app(settings, transport=httpx.MockTransport(transport_handler))
    with TestClient(app) as client:  # запускает lifespan: создаёт таблицы
        db = Database(settings.db_path)
        key_id, key = db.create_key("acme", monthly, rpm)
        yield SimpleNamespace(client=client, db=db, key=key, key_id=key_id, seen=seen,
                              headers={"Authorization": f"Bearer {key}"})


def usage_rows(env):
    with env.db.connect() as conn:
        return conn.execute("SELECT * FROM usage ORDER BY id").fetchall()


def upstream_json(request) -> dict:
    return json.loads(request.content)


# --- авторизация ---------------------------------------------------------------

def test_requires_api_key(tmp_path):
    with make_env(tmp_path) as env:
        r = env.client.post("/v1/chat/completions", json=BODY)
        assert r.status_code == 401
        assert r.json()["error"]["code"] == "invalid_api_key"
        assert env.seen == []  # до бэкенда запрос не дошёл


def test_rejects_wrong_and_revoked_key(tmp_path):
    with make_env(tmp_path) as env:
        bad = env.client.post("/v1/chat/completions", json=BODY, headers={"Authorization": "Bearer sk-nope"})
        assert bad.status_code == 401
        assert env.client.post("/v1/chat/completions", json=BODY, headers=env.headers).status_code == 200
        assert env.db.revoke_key(env.key_id)
        assert env.client.post("/v1/chat/completions", json=BODY, headers=env.headers).status_code == 401


def test_key_is_stored_hashed(tmp_path):
    with make_env(tmp_path) as env:
        with env.db.connect() as conn:
            dump = " ".join(str(tuple(r)) for r in conn.execute("SELECT * FROM api_keys"))
        assert env.key not in dump


def test_models_list(tmp_path):
    with make_env(tmp_path) as env:
        assert env.client.get("/v1/models").status_code == 401
        r = env.client.get("/v1/models", headers=env.headers)
        assert [m["id"] for m in r.json()["data"]] == ["assistant"]


# --- проксирование и учёт токенов ------------------------------------------------

def test_chat_maps_model_caps_tokens_and_records_usage(tmp_path):
    with make_env(tmp_path) as env:
        r = env.client.post("/v1/chat/completions", json=BODY, headers=env.headers)
        assert r.status_code == 200
        assert r.json()["choices"][0]["message"]["content"] == "Привет"
        sent = upstream_json(env.seen[0])
        assert sent["model"] == "qwen-test"  # клиент видит публичное имя, бэкенд — своё
        assert sent["max_tokens"] == 2048
        assert env.db.month_tokens(env.key_id) == 17
        row = usage_rows(env)[0]
        assert (row["model"], row["status"]) == ("assistant", 200)


def test_prompt_text_is_never_stored(tmp_path):
    with make_env(tmp_path) as env:
        env.client.post("/v1/chat/completions", json=BODY, headers=env.headers)
        with env.db.connect() as conn:
            dump = " ".join(str(tuple(r)) for r in conn.execute("SELECT * FROM usage"))
        assert "Привет" not in dump


def test_max_tokens_is_clamped(tmp_path):
    with make_env(tmp_path, max_tokens_cap=100) as env:
        env.client.post("/v1/chat/completions", json={**BODY, "max_tokens": 99999}, headers=env.headers)
        assert upstream_json(env.seen[0])["max_tokens"] == 100


def test_streaming_passthrough_and_usage(tmp_path):
    with make_env(tmp_path, handler=lambda req: sse_response(STREAM_WITH_USAGE)) as env:
        r = env.client.post("/v1/chat/completions", json={**BODY, "stream": True}, headers=env.headers)
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("text/event-stream")
        assert "При" in r.text and "data: [DONE]" in r.text
        assert upstream_json(env.seen[0])["stream_options"]["include_usage"] is True
        assert env.db.month_tokens(env.key_id) == 12


def test_streaming_without_usage_falls_back_to_chunk_count(tmp_path):
    with make_env(tmp_path, handler=lambda req: sse_response(STREAM_NO_USAGE)) as env:
        env.client.post("/v1/chat/completions", json={**BODY, "stream": True}, headers=env.headers)
        row = usage_rows(env)[0]
        assert row["completion_tokens"] == 3
        assert row["prompt_tokens"] > 0


def test_embeddings_are_proxied(tmp_path):
    emb = {"object": "list", "data": [{"embedding": [0.1], "index": 0}], "usage": {"prompt_tokens": 4, "total_tokens": 4}}
    with make_env(tmp_path, handler=lambda req: httpx.Response(200, json=emb)) as env:
        r = env.client.post("/v1/embeddings", json={"model": "assistant", "input": "текст"}, headers=env.headers)
        assert r.status_code == 200
        assert env.seen[0].url.path.endswith("/embeddings")
        assert env.db.month_tokens(env.key_id) == 4


# --- ошибки клиента и лимиты -------------------------------------------------------

def test_unknown_model_404(tmp_path):
    with make_env(tmp_path) as env:
        r = env.client.post("/v1/chat/completions", json={**BODY, "model": "gpt-4"}, headers=env.headers)
        assert r.status_code == 404
        assert r.json()["error"]["code"] == "model_not_found"


def test_invalid_json_and_oversized_body(tmp_path):
    with make_env(tmp_path, max_body_bytes=200) as env:
        bad = env.client.post("/v1/chat/completions", content=b"{oops", headers=env.headers)
        assert bad.status_code == 400
        big = env.client.post("/v1/chat/completions", json={**BODY, "pad": "x" * 500}, headers=env.headers)
        assert big.status_code == 413


def test_rate_limit_per_key(tmp_path):
    with make_env(tmp_path, rpm=1) as env:
        assert env.client.post("/v1/chat/completions", json=BODY, headers=env.headers).status_code == 200
        r = env.client.post("/v1/chat/completions", json=BODY, headers=env.headers)
        assert r.status_code == 429
        assert r.json()["error"]["code"] == "rate_limit_exceeded"
        assert int(r.headers["Retry-After"]) >= 1
        assert len(env.seen) == 1


def test_monthly_quota_blocks_after_limit(tmp_path):
    with make_env(tmp_path, monthly=10) as env:
        assert env.client.post("/v1/chat/completions", json=BODY, headers=env.headers).status_code == 200  # 17 токенов
        r = env.client.post("/v1/chat/completions", json=BODY, headers=env.headers)
        assert r.status_code == 429
        assert r.json()["error"]["code"] == "insufficient_quota"


# --- сбои бэкенда ---------------------------------------------------------------------

def test_backend_down_returns_502_and_frees_the_slot(tmp_path):
    calls = {"n": 0}

    def flaky(request):
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ConnectError("refused")
        return httpx.Response(200, json=CHAT_JSON)

    with make_env(tmp_path, handler=flaky, max_concurrency=1, queue_timeout=0.2) as env:
        r = env.client.post("/v1/chat/completions", json=BODY, headers=env.headers)
        assert r.status_code == 502 and r.json()["error"]["code"] == "backend_unavailable"
        # если бы слот не освободился, второй запрос завис бы и получил 503
        assert env.client.post("/v1/chat/completions", json=BODY, headers=env.headers).status_code == 200


def test_backend_5xx_is_masked_but_4xx_passes_through(tmp_path):
    state = {"resp": httpx.Response(500, text="Traceback: secret internals")}
    with make_env(tmp_path, handler=lambda req: state["resp"]) as env:
        r = env.client.post("/v1/chat/completions", json=BODY, headers=env.headers)
        assert r.status_code == 502 and "secret" not in r.text
        state["resp"] = httpx.Response(400, json={"error": {"message": "bad param"}})
        r = env.client.post("/v1/chat/completions", json=BODY, headers=env.headers)
        assert r.status_code == 400 and r.json()["error"]["message"] == "bad param"


def test_healthz_reflects_backend(tmp_path):
    state = {"up": True}

    def handler(request):
        if not state["up"]:
            raise httpx.ConnectError("down")
        return httpx.Response(200, json={"data": []})

    with make_env(tmp_path, handler=handler) as env:
        assert env.client.get("/healthz").status_code == 200
        state["up"] = False
        assert env.client.get("/healthz").status_code == 503


def test_overload_returns_503_when_all_slots_busy(tmp_path):
    settings = Settings(db_path=str(tmp_path / "t.db"), models={"assistant": "qwen-test"},
                        max_concurrency=1, queue_timeout=0.05)

    async def scenario():
        gate = asyncio.Event()

        async def slow(request):
            await gate.wait()
            return httpx.Response(200, json=CHAT_JSON)

        app = create_app(settings, transport=httpx.MockTransport(slow))
        async with app.router.lifespan_context(app):
            _, key = Database(settings.db_path).create_key("acme", 10**6, 100)
            headers = {"Authorization": f"Bearer {key}"}
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
                first = asyncio.create_task(c.post("/v1/chat/completions", json=BODY, headers=headers))
                await asyncio.sleep(0.1)  # первый запрос занял единственный слот
                second = await c.post("/v1/chat/completions", json=BODY, headers=headers)
                assert second.status_code == 503
                assert second.json()["error"]["code"] == "server_overloaded"
                gate.set()
                assert (await first).status_code == 200

    asyncio.run(scenario())


# --- юниты -----------------------------------------------------------------------------

def test_rate_limiter_sliding_window():
    now = [0.0]
    limiter = RateLimiter(window=60, clock=lambda: now[0])
    assert limiter.check(1, 2) == 0 and limiter.check(1, 2) == 0
    assert limiter.check(1, 2) == pytest.approx(60)
    assert limiter.check(2, 2) == 0  # другой ключ не затронут
    now[0] = 61
    assert limiter.check(1, 2) == 0


def test_month_bounds_handles_december_and_msk():
    start, end, label = month_bounds("2026-12")
    assert label == "2026-12" and end - start == 31 * 86400
    assert month_bounds("2026-02")[1] - month_bounds("2026-02")[0] == 28 * 86400
    # 1 декабря 00:00 МСК = 30 ноября 21:00 UTC
    assert start % 86400 == 21 * 3600


def test_parse_models():
    assert parse_models("assistant=qwen:1.5b, embed=nomic ,plain") == {
        "assistant": "qwen:1.5b", "embed": "nomic", "plain": "plain"}
    assert parse_models("") == {}


def test_admin_cli_flow(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("GATEWAY_DB", str(tmp_path / "admin.db"))
    assert admin.main(["create-key", "--name", "ООО Ромашка", "--monthly-tokens", "5000", "--rpm", "7"]) == 0
    out = capsys.readouterr().out
    key = next(w for w in out.split() if w.startswith("sk-"))
    db = Database(str(tmp_path / "admin.db"))
    row = db.find_key(key)
    assert row["monthly_token_limit"] == 5000 and row["rpm_limit"] == 7
    db.record_usage(row["id"], "assistant", "chat/completions", 100, 50, 200, 10)

    admin.main(["list-keys"])
    assert "ООО Ромашка" in capsys.readouterr().out
    admin.main(["usage"])
    assert "150" in capsys.readouterr().out
    assert admin.main(["revoke", str(row["id"])]) == 0
    assert db.find_key(key) is None
    assert admin.main(["revoke", "999"]) == 1
