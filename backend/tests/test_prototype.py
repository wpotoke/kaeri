import asyncio
import json
import os
import sys
from datetime import timedelta
from uuid import uuid4

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql
from pydantic import SecretStr
from sqlalchemy.engine import make_url

from kaeri.app import create_app
from kaeri.config import PROVIDERS, Settings
from kaeri.domain import START_MOOD, START_PREFERENCES, utcnow
from kaeri.providers import LanguageModels

# Test data models the shape of the external services without using real API keys.
RSS = b"""<rss><channel><item>
<title>A library hosts an open reading</title>
<link>https://www.mos.ru/news/item/200/</link>
<description>On Saturday there will be a reading.</description>
<pubDate>Wed, 09 Dec 2026 10:00:00 +0300</pubDate>
</item><item>
<title>A scheduled exhibition</title>
<link>https://www.mos.ru/afisha/event/555/</link>
<pubDate>Wed, 09 Dec 2026 11:00:00 +0300</pubDate>
</item><item>
<title>A future release</title>
<link>https://www.mos.ru/news/item/333/</link>
<pubDate>Wed, 09 Dec 2099 10:00:00 +0300</pubDate>
</item></channel></rss>"""
REPLY = {"segments": [{"text": "Рада слышать!", "emotion": "joy"}], "mood_signal": "good_news", "memories": []}


@pytest.fixture(scope="session", autouse=True)
def windows_asyncio():
    if sys.platform == "win32":
        previous = asyncio.get_event_loop_policy()
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
        yield
        asyncio.set_event_loop_policy(previous)
    else:
        yield


@pytest.fixture
def database():
    base = os.environ.get("KAERI_TEST_DATABASE_URL")
    if not base:
        pytest.skip("Set KAERI_TEST_DATABASE_URL to a PostgreSQL test database")
    schema = f"kaeri_test_{uuid4().hex}"
    url = make_url(base)
    dsn = url.set(drivername="postgresql").render_as_string(hide_password=False)
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        try:
            isolated = url.update_query_dict({"options": f"-csearch_path={schema}"})
            yield SecretStr(isolated.render_as_string(hide_password=False))
        finally:
            conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


def settings(**overrides):
    return Settings(
        _env_file=None, nvidia_api_key="test-nvidia", openai_api_key="test-openai",
        anthropic_api_key="test-anthropic", gemini_api_key="test-gemini",
        openrouter_api_key="test-openrouter", **overrides,
    )


@pytest.mark.parametrize("provider", PROVIDERS)
def test_provider_contracts(provider):
    def respond(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        chat_endpoints = {
            "nvidia": ("integrate.api.nvidia.com", "/v1/chat/completions"),
            "openai": ("api.openai.com", "/v1/chat/completions"),
            "openrouter": ("openrouter.ai", "/api/v1/chat/completions"),
        }
        if provider in chat_endpoints:
            assert (request.url.host, request.url.path) == chat_endpoints[provider]
            assert request.headers["authorization"] == f"Bearer test-{provider}"
            assert payload["response_format"]["json_schema"]["strict"]
            if provider == "nvidia":
                assert payload["reasoning_effort"] == "low"
            elif provider == "openai":
                assert payload["max_completion_tokens"] == 2048
            else:
                assert payload["model"] == "meta/muse-ember-1.1:free"
                assert payload["provider"] == {"require_parameters": True}
                assert payload["reasoning"] == {"effort": "minimal"}
                assert payload["max_tokens"] == 2048
            return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(REPLY)}}]})
        if provider == "anthropic":
            assert request.url.host == "api.anthropic.com"
            assert request.headers["x-api-key"] == "test-anthropic"
            assert payload["output_config"]["format"]["type"] == "json_schema"
            return httpx.Response(200, json={"content": [{"type": "text", "text": json.dumps(REPLY)}]})
        assert request.url.host == "generativelanguage.googleapis.com"
        assert request.headers["x-goog-api-key"] == "test-gemini"
        assert payload["generationConfig"]["responseMimeType"] == "application/json"
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": json.dumps(REPLY)}]}}]})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
            models = LanguageModels(http, settings())
            reply = await models.reply(provider, {"current_message": "Я закончил проект!"})
            assert reply.segments[0].emotion == "joy"
            assert reply.mood_signal == "good_news"

    asyncio.run(run())


def test_conversation_survives_failure_and_restart(database, monkeypatch):
    contexts = []
    calls = 0

    def complete(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        context = json.loads(json.loads(request.content)["messages"][-1]["content"])
        contexts.append(context)
        if calls == 1:
            return httpx.Response(503)
        response = dict(REPLY)
        if "гитар" in context["current_message"]:
            response["memories"] = [{"key": "hobby", "text": "Учится играть на гитаре."}]
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(response)}}]})

    provider = httpx.MockTransport(complete)
    config = settings(database_url=database)
    app = create_app(config, provider_transport=provider)
    request = {"id": str(uuid4()), "text": "Сегодня сыграл первую песню на гитаре!", "channel": "voice"}
    with TestClient(app) as client:
        state = client.get("/api/state").json()
        cookie = client.cookies["kaeri_session"]
        assert state["provider"] == "nvidia"
        assert state["mood"]["level"] == START_MOOD
        assert len(state["episodes"]) == 1
        first = client.post("/api/turns", json=request).json()
        assert first["turns"][0]["status"] == "failed"
        assert first["turns"][0]["text"] == request["text"]
        retry = client.post("/api/turns", json=request).json()
        assert retry["turns"][0]["status"] == "complete"
        assert retry["turns"][0]["segments"][0]["emotion"] == "joy"
        assert retry["mood"]["level"] == 61
        assert retry["facts"] == [{"key": "hobby", "text": "Учится играть на гитаре."}]
        repeated = client.post("/api/turns", json=request).json()
        assert repeated == retry
        assert calls == 2
        assert client.post("/api/turns", json={**request, "text": "Другой текст"}).status_code == 409
        feedback = client.post("/api/turns", json={"id": str(uuid4()), "text": "реже предлагай новые темы"}).json()
        assert feedback["preferences"]["initiative"] == 40
        assert contexts[-1]["preferences"]["initiative"] == 40
        assert contexts[-1]["user_memories"]["hobby"] == "Учится играть на гитаре."
        assert feedback["preference_history"][0]["before"] == 50

    later = utcnow() + timedelta(minutes=3)
    monkeypatch.setattr("kaeri.chat.utcnow", lambda: later)
    with TestClient(create_app(config, provider_transport=provider), cookies={"kaeri_session": cookie}) as reopened:
        state = reopened.get("/api/state").json()
        assert state["facts"] and state["preferences"]["initiative"] == 40
        assert state["episodes"][-1]["key"] == "wind"
        assert state["mood"]["last_change"]["origin"] == "life"
        assert reopened.get("/api/state").json() == state
        reset = reopened.post("/api/preferences", json={"action": "reset"}).json()
        assert reset["preferences"] == START_PREFERENCES
        assert reset["facts"] == state["facts"]
        assert reset["mood"] == state["mood"]


def test_news_context_and_cached_feed(database):
    seen = []

    def complete(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(json.loads(request.content)["messages"][-1]["content"]))
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(REPLY)}}]})

    llm = httpx.MockTransport(complete)
    news = httpx.MockTransport(lambda _: httpx.Response(200, content=RSS))
    config = settings(database_url=database)
    with TestClient(create_app(config, provider_transport=llm, news_transport=news)) as client:
        client.get("/api/state")
        articles = client.get("/api/news").json()["articles"]
        assert len(articles) == 1
        article = articles[0]
        result = client.post("/api/turns", json={
            "id": str(uuid4()), "text": "Что думаешь об этой новости?", "news_id": article["id"],
        }).json()
        assert seen[0]["selected_news"] == article
        assert result["turns"][0]["news"]["url"] == article["url"]
        assert client.post("/api/turns", json={
            "id": str(uuid4()), "text": "А что там?", "news_id": "a" * 24,
        }).status_code == 404

    unavailable = httpx.MockTransport(lambda _: httpx.Response(503))
    with TestClient(create_app(config, news_transport=unavailable)) as client:
        cached = client.get("/api/news").json()
        assert cached == {"articles": [article], "stale": True}
        assert client.get("/api/state").json()["turns"] == []
