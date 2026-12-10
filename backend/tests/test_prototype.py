import asyncio
import json
import os
import sys
from datetime import datetime, timedelta, timezone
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
from kaeri.news import news_intent, refresh_window
from kaeri.providers import LanguageModels
from kaeri.voice import SpeechError, Voice

# Test data models the shape of the external services without using real API keys.
RSS = b"""<rss><channel><item>
<title>A library hosts an open reading</title>
<link>https://www.mos.ru/news/item/200/</link>
<description>On Saturday there will be a reading.</description>
<pubDate>Wed, 09 Dec 2026 10:00:00 +0300</pubDate>
</item><item>
<title>A museum opens its new hall</title>
<link>https://www.mos.ru/news/item/201/</link>
<description>The new hall opened on Wednesday.</description>
<pubDate>Wed, 09 Dec 2026 10:30:00 +0300</pubDate>
</item><item>
<title>A museum opens its new hall</title>
<link>https://www.mos.ru/news/item/201/?from=rss</link>
<pubDate>Wed, 09 Dec 2026 10:30:00 +0300</pubDate>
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
            "local": ("127.0.0.1", "/v1/chat/completions"),
        }
        if provider in chat_endpoints:
            assert (request.url.host, request.url.path) == chat_endpoints[provider]
            assert payload["response_format"]["json_schema"]["strict"]
            if provider == "local":
                assert "authorization" not in request.headers
                assert payload["model"] == "qwen3.5-0.8b"
                assert payload["chat_template_kwargs"] == {"enable_thinking": False}
                assert payload["max_tokens"] == 320
                assert payload["messages"][-1] == {"role": "user", "content": "Я закончил проект!"}
            elif provider == "nvidia":
                assert payload["reasoning_effort"] == "low"
            elif provider == "openai":
                assert payload["max_completion_tokens"] == 2048
            else:
                assert payload["model"] == "meta/muse-ember-1.1:free"
                assert payload["provider"] == {"require_parameters": True}
                assert payload["reasoning"] == {"effort": "minimal"}
                assert payload["temperature"] == 0.7
                assert payload["max_tokens"] == 2048
            if provider != "local":
                assert request.headers["authorization"] == f"Bearer test-{provider}"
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
            models = LanguageModels(http, settings(local_model_url="http://127.0.0.1:8090/v1"))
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
    news = httpx.MockTransport(lambda _: httpx.Response(200, content=RSS))
    app = create_app(config, provider_transport=provider, news_transport=news)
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
    with TestClient(create_app(config, provider_transport=provider, news_transport=news),
                    cookies={"kaeri_session": cookie}) as reopened:
        state = reopened.get("/api/state").json()
        assert state["facts"] and state["preferences"]["initiative"] == 40
        assert state["episodes"][-1]["key"] == "wind"
        assert state["mood"]["last_change"]["origin"] == "life"
        assert reopened.get("/api/state").json() == state
        reset = reopened.post("/api/preferences", json={"action": "reset"}).json()
        assert reset["preferences"] == START_PREFERENCES
        assert reset["facts"] == state["facts"]
        assert reset["mood"] == state["mood"]


def test_news_context_and_cached_feed(database, monkeypatch):
    seen = []
    fetches = []
    open_articles = []
    now = datetime(2026, 12, 9, 9, tzinfo=timezone.utc)
    monkeypatch.setattr("kaeri.news.utcnow", lambda: now)
    monkeypatch.setattr("kaeri.chat.utcnow", lambda: now)

    def complete(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(json.loads(request.content)["messages"][-1]["content"]))
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(REPLY)}}]})

    llm = httpx.MockTransport(complete)

    def fetch(request):
        assert request.url.host == "www.mos.ru"
        if request.url.path == "/rss":
            fetches.append(refresh_window(now))
            return httpx.Response(200, content=RSS)
        open_articles.append(request.url.path)
        if request.url.path == "/news/item/201/":
            return httpx.Response(200, text=(
                '<p>Navigation outside the article.</p><section class="news-article__text"><div>'
                '<p>The exhibition starts at <strong>15:00</strong>.</p><script>window.secret = 1</script>'
                '<p>Admission is free.</p></div></section><p>Unrelated footer.</p>'
            ), headers={"Content-Type": "text/html; charset=UTF-8"})
        return httpx.Response(302, headers={"Location": "https://example.com/unsuitable"})

    news = httpx.MockTransport(fetch)
    config = settings(database_url=database)
    with TestClient(create_app(config, provider_transport=llm, news_transport=news)) as client:
        client.get("/api/state")
        articles = client.get("/api/news").json()["articles"]
        assert len(articles) == 2
        assert client.get("/api/news").json()["articles"] == articles
        assert len(fetches) == 1
        article = articles[0]
        result = client.post("/api/turns", json={
            "id": str(uuid4()), "text": "Что нового в Москве?",
        }).json()
        article_context = {**article, "article_text": "The exhibition starts at 15:00.\nAdmission is free."}
        assert seen[0]["selected_news"] == article_context
        assert result["turns"][0]["news"] == article
        now += timedelta(seconds=1)
        followup = client.post("/api/turns", json={
            "id": str(uuid4()), "text": "Оо здорово, что думаешь про них? Расскажи подробнее.", "channel": "voice",
        }).json()
        assert followup["turns"][-1]["news"] == article
        assert seen[-1]["selected_news"] == article_context
        now += timedelta(seconds=1)
        client.post("/api/turns", json={"id": str(uuid4()), "text": "Ты читала сама то статью?"}).raise_for_status()
        assert seen[-1]["selected_news"] == article_context
        assert open_articles == ["/news/item/201/"]
        now += timedelta(seconds=1)
        next_news = {"id": str(uuid4()), "text": "Дай ещё одну новость"}
        more = client.post("/api/turns", json=next_news).json()
        assert more["turns"][-1]["news"] == articles[1]
        assert seen[-1]["selected_news"] == articles[1]
        assert open_articles == ["/news/item/201/", "/news/item/200/"]
        assert client.post("/api/turns", json=next_news).json() == more
        now += timedelta(seconds=1)
        exhausted = client.post("/api/turns", json={"id": str(uuid4()), "text": "А ещё?"}).json()
        assert exhausted["turns"][-1]["news"] is None
        assert seen[-1]["news_intent"] == "more"
        assert len(fetches) == 1
        assert client.post("/api/turns", json={
            "id": str(uuid4()), "text": "А что там?", "news_id": "a" * 24,
        }).status_code == 404

    def failed_feed(request):
        fetches.append(refresh_window(now))
        return httpx.Response(503)

    unavailable = httpx.MockTransport(failed_feed)
    with TestClient(create_app(config, news_transport=unavailable)) as client:
        assert client.get("/api/news").json() == {"articles": articles, "stale": False}
        assert len(fetches) == 1
        now += timedelta(hours=12)
        assert client.get("/api/news").json() == {"articles": articles, "stale": True}
        assert client.get("/api/news").json()["articles"] == articles
        assert len(fetches) == 2 and fetches[1] - fetches[0] == timedelta(hours=12)
        assert client.get("/api/state").json()["turns"] == []


@pytest.mark.parametrize("message", ("У меня есть новости!", "Читаю новости Москвы.", "Какие у тебя новости?"))
def test_news_listens_only_to_requests(message):
    assert news_intent(message) is None


def test_reaction_and_story_survive_reopening(database, monkeypatch):
    now = utcnow() + timedelta(seconds=1)
    monkeypatch.setattr("kaeri.chat.utcnow", lambda: now)
    contexts = []
    clips = []

    def complete(request):
        context = json.loads(json.loads(request.content)["messages"][-1]["content"])
        contexts.append(context)
        reply = {
            "segments": [{"text": "Я слышу тебя.", "emotion": "concern"},
                         {"text": "Можем поговорить.", "emotion": "warm"}],
            "mood_signal": "difficult_news" if context["current_message"] == "Я расстроен." else "neutral",
            "memories": [],
        }
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(reply)}}]})

    def speech(voice, text, emotion):
        clips.append((text, emotion))
        return b"test wav"

    monkeypatch.setattr(Voice, "speak", speech)
    news = httpx.MockTransport(lambda _: httpx.Response(200, content=RSS))
    provider = httpx.MockTransport(complete)
    config = settings(database_url=database)
    with TestClient(create_app(config, provider_transport=provider, news_transport=news)) as client:
        fresh = client.get("/api/state").json()
        assert fresh["turns"] == [] and fresh["episodes"][-1]["key"] == "recording"
        assert fresh["character"]["details"]["Рост"] == "167 см"
        cookie = client.cookies["kaeri_session"]
        request = {"id": str(uuid4()), "text": "Я расстроен.", "channel": "voice"}
        state = client.post("/api/turns", json=request).json()
        assert [part["emotion"] for part in state["turns"][-1]["segments"]] == ["concern", "concern"]
        assert state["reaction"]["emotion"] == "concern"
        assert datetime.fromisoformat(state["reaction"]["expires_at"]) == now + timedelta(minutes=3)
        assert client.get(f"/api/turns/{request['id']}/speech/all").status_code == 200
        assert clips == [("Я слышу тебя. Можем поговорить.", "concern")]
        now += timedelta(seconds=1)
        insult = client.post("/api/turns", json={"id": str(uuid4()), "text": "ты дура"}).json()
        assert insult["reaction"]["emotion"] == "upset"
        assert contexts[-1]["character_mood"]["label"] == "Расстроена"
        assert insult["mood"]["last_change"]["after"] == 30

    with TestClient(create_app(config, provider_transport=provider, news_transport=news),
                    cookies={"kaeri_session": cookie}) as reopened:
        now += timedelta(seconds=179)
        state = reopened.get("/api/state").json()
        assert state["reaction"] == insult["reaction"]
        assert state["episodes"][-1]["key"] == "wind" and len(state["turns"]) == 2
        now += timedelta(seconds=2)
        state = reopened.get("/api/state").json()
        assert state["reaction"] is None and state["mood"]["label"] == "Расстроена"
        reopened.post("/api/turns", json={"id": str(uuid4()), "text": "Почему небо голубое?"}).raise_for_status()
        assert contexts[-1]["personal_story"] == "off" and contexts[-1]["character_events"] == []
        now += timedelta(minutes=10)
        reopened.post("/api/turns", json={"id": str(uuid4()), "text": "Как та запись у Ильи?"}).raise_for_status()
        assert contexts[-1]["personal_story"] == "continue"
        assert contexts[-1]["character_events"][-1]["title"] == "Повторная запись"
        assert "второй дорожке" in contexts[-1]["friend_updates"]["Илья"]
        now += timedelta(seconds=1)
        reopened.post("/api/turns", json={"id": str(uuid4()), "text": "А как они себя чувствуют?"}).raise_for_status()
        assert set(contexts[-1]["friend_updates"]) == {"Яна", "Илья"}


def test_repeated_compliment_gets_one_rewrite(database):
    contexts = []

    def complete(request):
        context = json.loads(json.loads(request.content)["messages"][-1]["content"])
        contexts.append(context)
        answer = "Спасибо, приятно слышать."
        if "rewrite_reply" in context:
            answer = "С таким болельщиком мне и зачёт сдавать веселее."
        reply = {**REPLY, "segments": [{"text": answer, "emotion": "warm"}], "mood_signal": "support"}
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(reply)}}]})

    news = httpx.MockTransport(lambda _: httpx.Response(200, content=RSS))
    provider = httpx.MockTransport(complete)
    with TestClient(create_app(settings(database_url=database), provider_transport=provider, news_transport=news)) as client:
        for _ in range(2):
            state = client.post("/api/turns", json={"id": str(uuid4()), "text": "ты самая лучшая"}).json()
    assert len(state["turns"]) == 2 and len(contexts) == 3
    assert contexts[-1]["compliment"] and contexts[-1]["repeated_message"]
    assert contexts[-1]["rewrite_reply"] == "Спасибо, приятно слышать."
    assert state["turns"][-1]["segments"][0]["text"].startswith("С таким болельщиком")


def test_low_mood_delays_text_but_not_calls(database, monkeypatch):
    delay = timedelta(milliseconds=30)
    monkeypatch.setattr("kaeri.chat.UPSET_REPLY_DELAY", delay)
    neutral = {**REPLY, "mood_signal": "neutral", "segments": [{"text": "Я здесь.", "emotion": "calm"}]}
    transport = httpx.MockTransport(lambda _: httpx.Response(
        200, json={"choices": [{"message": {"content": json.dumps(neutral)}}]},
    ))
    news = httpx.MockTransport(lambda _: httpx.Response(200, content=RSS))
    with TestClient(create_app(settings(database_url=database), provider_transport=transport, news_transport=news)) as client:
        def send(text, channel="text"):
            body = {"id": str(uuid4()), "text": text, "channel": channel}
            return client.post("/api/turns", json=body).raise_for_status().json()["turns"][-1]

        client.get("/api/state").raise_for_status()
        assert send("ты дура")["status"] == "complete"
        assert send("ты дура")["status"] == "complete"
        crossed = send("да блять подробнее скажи дура")
        assert crossed["status"] == "pending"
        assert datetime.fromisoformat(crossed["waiting_until"]) - datetime.fromisoformat(crossed["created_at"]) == delay
        after = client.get("/api/state").raise_for_status().json()
        assert after["mood"]["level"] == 15 and after["turns"][-1]["status"] == "complete"
        assert send("Как дела?")["status"] == "pending"
        voiced = send("Как дела?", "voice")
        assert voiced["status"] == "complete" and voiced["waiting_until"] is None


def test_mood_recovers_gradually_after_quiet_and_apologies(database, monkeypatch):
    now = utcnow() + timedelta(days=4)
    monkeypatch.setattr("kaeri.chat.utcnow", lambda: now)
    monkeypatch.setattr("kaeri.chat.UPSET_REPLY_DELAY", timedelta(milliseconds=10))
    reply = {**REPLY, "mood_signal": "neutral", "segments": [{"text": "Я здесь.", "emotion": "calm"}]}
    transport = httpx.MockTransport(lambda _: httpx.Response(
        200, json={"choices": [{"message": {"content": json.dumps(reply)}}]},
    ))
    news = httpx.MockTransport(lambda _: httpx.Response(200, content=RSS))
    config = settings(database_url=database)

    def send(client, text):
        nonlocal now
        now += timedelta(seconds=1)
        return client.post("/api/turns", json={"id": str(uuid4()), "text": text}).raise_for_status().json()

    with TestClient(create_app(config, provider_transport=transport, news_transport=news)) as client:
        client.get("/api/state").raise_for_status()
        for _ in range(3):
            send(client, "ты дура")
        assert client.get("/api/state").json()["mood"]["level"] == 15
        now += timedelta(minutes=14, seconds=59)
        assert client.get("/api/state").json()["mood"]["level"] == 15
        cookies = {"kaeri_session": client.cookies["kaeri_session"]}

    now += timedelta(seconds=1)
    with TestClient(create_app(config, provider_transport=transport, news_transport=news), cookies=cookies) as reopened:
        recovered = reopened.get("/api/state").json()["mood"]
        assert (recovered["level"], recovered["label"]) == (18, "Расстроена")
        assert recovered["last_change"]["origin"] == "time"
        assert reopened.get("/api/state").json()["mood"] == recovered

        now += timedelta(minutes=5)
        neutral = send(reopened, "Как дела?")
        assert neutral["turns"][-1]["status"] == "complete" and neutral["turns"][-1]["waiting_until"] is None
        now += timedelta(minutes=14, seconds=59)
        assert reopened.get("/api/state").json()["mood"]["level"] == 18
        now += timedelta(seconds=1)
        assert reopened.get("/api/state").json()["mood"]["level"] == 21

        send(reopened, "ты вообще дура")
        apology = send(reopened, "Извини, был груб с тобой.")
        assert apology["turns"][-1]["status"] == "pending"
        forgiven = reopened.get("/api/state").json()["mood"]
        assert (forgiven["level"], forgiven["label"]) == (27, "Расстроена")
        assert forgiven["last_change"]["signal"] == "apology"
        repeated = send(reopened, "Прости.")
        assert repeated["mood"] == forgiven and repeated["turns"][-1]["waiting_until"] is None

        now += timedelta(hours=4)
        settled = reopened.get("/api/state").json()["mood"]
        assert settled["level"] == START_MOOD and settled["last_change"]["origin"] == "time"


def test_voicestudio_speech_uses_russian_and_returns_wav(monkeypatch):
    clip = b"RIFF" + b"\x00" * 4 + b"WAVE" + b"\x00" * 60
    requested = []

    def post(url, *, json, headers, **options):
        requested.append(json)
        assert url == "http://127.0.0.1:3900/v1/audio/speech"
        assert options["trust_env"] is False
        assert headers == {}
        return httpx.Response(200, content=clip, request=httpx.Request("POST", url))

    monkeypatch.setattr("kaeri.voice.httpx.post", post)
    voice = Voice(settings(voice_tts_provider="voicestudio", voicestudio_num_steps=16))
    assert voice.speak("Мне жаль, что так вышло.", "concern") == clip
    assert voice.speak("Вот это здорово!", "joy") == clip
    assert requested[0]["language"] == "ru"
    assert requested[0]["model"] == "omnivoice-gguf"
    assert requested[0]["response_format"] == "wav"
    assert requested[0]["num_step"] == 16
    assert requested[0]["speed"] < requested[1]["speed"]
    assert requested[0]["seed"] == requested[1]["seed"]


def test_voicestudio_connection_error_is_visible(monkeypatch):
    def disconnected(url, **options):
        raise httpx.ConnectError("unavailable")

    monkeypatch.setattr("kaeri.voice.httpx.post", disconnected)
    with pytest.raises(SpeechError, match="VoiceStudio недоступен"):
        Voice(settings(voice_tts_provider="voicestudio")).speak("Привет.", "calm")
