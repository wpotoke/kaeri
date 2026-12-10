import asyncio
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from time import perf_counter
from typing import Literal
from uuid import UUID

import httpx
from fastapi import BackgroundTasks, Depends, FastAPI, File, HTTPException, Request, Response, UploadFile
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from .chat import ChatError, ChatService, PreferenceInput, ProviderInput, TurnInput
from .config import ROOT, Settings
from .database import Base, Turn
from .news import NewsService
from .providers import LanguageModels
from .voice import AUDIO_LIMIT, SpeechError, Voice

COOKIE = "kaeri_session"


def create_app(settings: Settings | None = None, provider_transport: httpx.AsyncBaseTransport | None = None,
               news_transport: httpx.AsyncBaseTransport | None = None, ui_dir: Path | None = None) -> FastAPI:
    settings = settings or Settings()
    engine = create_async_engine(settings.database_url.get_secret_value(), pool_pre_ping=True)
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        try:
            async with engine.begin() as conn:
                # The prototype starts with an empty database. Schema changes should use migrations.
                await conn.run_sync(Base.metadata.create_all)
            llm_mounts = None
            if settings.openrouter_proxy_url and provider_transport is None:
                llm_mounts = {"https://openrouter.ai": httpx.AsyncHTTPTransport(
                    proxy=str(settings.openrouter_proxy_url), trust_env=False,
                )}
            async with (
                httpx.AsyncClient(timeout=45, transport=provider_transport, mounts=llm_mounts) as llm_client,
                httpx.AsyncClient(transport=news_transport, follow_redirects=True) as news_client,
            ):
                app.state.news = NewsService(news_client, sessions)
                app.state.chat = ChatService(sessions, LanguageModels(llm_client, settings), app.state.news)
                app.state.voice = Voice(settings)
                tasks = [asyncio.create_task(app.state.news.run())]
                if settings.voice_enabled:
                    tasks.append(asyncio.create_task(asyncio.to_thread(app.state.voice.warm_asr)))
                try:
                    yield
                finally:
                    for task in tasks:
                        task.cancel()
                    for task in tasks:
                        with suppress(asyncio.CancelledError):
                            await task
        finally:
            await engine.dispose()

    app = FastAPI(title="Кэри", version="0.1.0", lifespan=lifespan, docs_url="/api/docs", openapi_url="/api/openapi.json")

    @app.middleware("http")
    async def no_store(request: Request, call_next):
        response = await call_next(request)
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(ChatError)
    async def chat_error(_: Request, error: ChatError):
        return JSONResponse({"detail": error.detail}, status_code=error.status_code)

    async def conversation(request: Request, response: Response) -> UUID:
        conversation_id, created = await request.app.state.chat.session(request.cookies.get(COOKIE))
        if created:
            response.set_cookie(
                COOKIE, str(conversation_id), max_age=31536000,
                httponly=True, secure=settings.cookie_secure, samesite="lax",
            )
        return conversation_id

    @app.get("/api/health")
    async def health():
        async with sessions() as db:
            await db.execute(text("SELECT 1"))
        return {"status": "ok"}

    @app.get("/api/state")
    async def state(request: Request, session_id: UUID = Depends(conversation)):
        return await request.app.state.chat.state(session_id)

    @app.post("/api/turns")
    async def turn(body: TurnInput, request: Request, background: BackgroundTasks,
                   session_id: UUID = Depends(conversation)):
        return await request.app.state.chat.send(session_id, body, background)

    @app.post("/api/preferences")
    async def preferences(body: PreferenceInput, request: Request, session_id: UUID = Depends(conversation)):
        return await request.app.state.chat.preferences(session_id, body)

    @app.post("/api/provider")
    async def provider(body: ProviderInput, request: Request, session_id: UUID = Depends(conversation)):
        return await request.app.state.chat.select_provider(session_id, body.provider)

    @app.get("/api/news")
    async def news(request: Request):
        return await request.app.state.news.latest()

    @app.post("/api/voice/transcribe")
    async def transcribe(request: Request, response: Response, audio: UploadFile = File(...),
                         session_id: UUID = Depends(conversation)):
        if not settings.voice_enabled:
            raise HTTPException(503, "Звонки отключены в настройках сервера.")
        content = await audio.read(AUDIO_LIMIT + 1)
        await audio.close()
        if not content or len(content) > AUDIO_LIMIT:
            raise HTTPException(400, "Пустая или слишком длинная аудиозапись.")
        try:
            started = perf_counter()
            result = await asyncio.to_thread(request.app.state.voice.transcribe, content)
            response.headers["Server-Timing"] = f"asr;dur={(perf_counter() - started) * 1000:.0f}"
            return {"text": result}
        except SpeechError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.get("/api/turns/{turn_id}/speech/{part_index}")
    async def speech(turn_id: UUID, part_index: int | Literal["all"], request: Request,
                     session_id: UUID = Depends(conversation)):
        if not settings.voice_enabled:
            raise HTTPException(503, "Озвучка отключена в настройках сервера.")
        async with sessions() as db:
            item = await db.get(Turn, (session_id, turn_id))
            if item is None or item.status != "complete" or not item.segments:
                raise HTTPException(404, "Реплика для озвучки не найдена.")
            if part_index == "all":
                text_to_read = " ".join(part["text"] for part in item.segments)
                emotion = item.segments[0]["emotion"]
            else:
                if not 0 <= part_index < len(item.segments):
                    raise HTTPException(404, "Реплика для озвучки не найдена.")
                text_to_read, emotion = item.segments[part_index]["text"], item.segments[part_index]["emotion"]
        try:
            audio = await asyncio.to_thread(request.app.state.voice.speak, text_to_read, emotion)
        except SpeechError as exc:
            raise HTTPException(503, str(exc)) from exc
        return Response(audio, media_type="audio/wav", headers={"X-Kaeri-Voice-Backend": settings.voice_tts_provider})

    ui_dir = ui_dir or ROOT / "frontend" / "dist"
    if ui_dir.is_dir():
        app.mount("/", StaticFiles(directory=ui_dir, html=True), name="frontend")
    return app


app = create_app()
