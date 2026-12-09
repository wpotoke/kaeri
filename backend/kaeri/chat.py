from datetime import datetime, timedelta
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from .config import Provider
from .database import Change, Conversation, Fact, NewsArticle, Turn
from .domain import (
    AVATAR_FOR_MOOD, CHARACTER, EPISODES, MOOD_SIGNALS, START_PREFERENCES, TOPICS,
    Channel, ModelReply, StyleAction, Topic, bounded, mood_label, style_request, utcnow,
)
from .providers import LanguageModels, ProviderError

TURN_LEASE = timedelta(seconds=115)
PREFERENCE_LABELS = {"initiative": "Инициатива", "brevity": "Краткость", **TOPICS}


class TurnInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    id: UUID
    text: str = Field(min_length=1, max_length=2400)
    channel: Channel = "text"
    news_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{24}$")


class PreferenceInput(BaseModel):
    action: StyleAction
    topic: Topic | None = None

    @model_validator(mode="after")
    def check_topic(self):
        if self.action.startswith("topic_") and self.topic is None:
            raise ValueError("Укажи тему")
        return self


class ProviderInput(BaseModel):
    provider: Provider


class ChatError(Exception):
    def __init__(self, status_code: int, detail: str):
        self.status_code = status_code
        self.detail = detail
        super().__init__(detail)


def turn_view(turn: Turn) -> dict:
    return {
        "id": str(turn.id), "text": turn.text, "channel": turn.channel,
        "status": turn.status, "created_at": turn.created_at.isoformat(),
        "segments": turn.segments or [], "news": turn.news, "error": turn.error,
    }


def change_view(change: Change) -> dict:
    return {"id": change.id, "at": change.at.isoformat(), **change.payload}


async def lock_conversation(db: AsyncSession, conversation_id: UUID) -> Conversation:
    return (await db.scalars(
        select(Conversation).where(Conversation.id == conversation_id).with_for_update()
    )).one()


def change_mood(
    db: AsyncSession, conversation: Conversation, delta: int, reason: str, now: datetime, origin: str,
) -> None:
    before = conversation.mood
    after = bounded(before + delta, 15, 85)
    if after == before:
        return
    conversation.mood = after
    db.add(Change(
        conversation_id=conversation.id, kind="mood", at=now,
        payload={"before": before, "after": after, "reason": reason, "origin": origin},
    ))


def advance_episodes(db: AsyncSession, conversation: Conversation, now: datetime) -> None:
    for episode in EPISODES[conversation.episode_count:]:
        due_at = conversation.created_at + episode.delay
        if due_at > now:
            break
        db.add(Change(
            conversation_id=conversation.id, kind="episode", at=due_at,
            payload={"key": episode.key, "title": episode.title, "body": episode.body, "message": episode.message},
        ))
        change_mood(db, conversation, episode.mood_delta, episode.body, now, "life")
        conversation.episode_count += 1


def apply_preference(
    db: AsyncSession, conversation: Conversation, request: PreferenceInput,
    reason: str, now: datetime,
) -> None:
    prefs = conversation.preferences.copy()
    action = request.action
    if action == "reset":
        conversation.preferences = START_PREFERENCES.copy()
        payload = {"label": "Сброс предпочтений", "before": None, "after": None, "reason": reason}
    else:
        if action.startswith("initiative_"):
            field, delta, bounds = "initiative", 10 if action.endswith("more") else -10, (10, 80)
        elif action in ("shorter", "longer"):
            field, delta, bounds = "brevity", 10 if action == "shorter" else -10, (20, 80)
        else:
            field, delta, bounds = request.topic, 10 if action.endswith("more") else -10, (20, 80)
        before = prefs[field]
        after = bounded(before + delta, *bounds)
        if after == before:
            return
        prefs[field] = after
        conversation.preferences = prefs
        payload = {"label": PREFERENCE_LABELS[field], "before": before, "after": after, "reason": reason}
    db.add(Change(conversation_id=conversation.id, kind="preference", at=now, payload=payload))


async def expire_turns(db: AsyncSession, conversation: Conversation, now: datetime) -> list[Turn]:
    active = (await db.scalars(select(Turn).where(
        Turn.conversation_id == conversation.id, Turn.status == "pending"
    ))).all()
    live = []
    for turn in active:
        if now - turn.updated_at < TURN_LEASE:
            live.append(turn)
        else:
            turn.status, turn.lease = "failed", None
            turn.error = "Ответ прервался. Попробуй ещё раз."
    return live


class ChatService:
    def __init__(self, sessions: async_sessionmaker, models: LanguageModels):
        self.sessions = sessions
        self.models = models

    async def session(self, cookie: str | None) -> tuple[UUID, bool]:
        if cookie:
            try:
                session_id = UUID(cookie)
            except ValueError:
                session_id = None
            if session_id:
                async with self.sessions() as db:
                    if await db.get(Conversation, session_id):
                        return session_id, False
        async with self.sessions.begin() as db:
            conversation = Conversation()
            db.add(conversation)
            await db.flush()
            return conversation.id, True

    async def state(self, session_id: UUID, now: datetime | None = None) -> dict:
        now = now or utcnow()
        async with self.sessions.begin() as db:
            conv = await lock_conversation(db, session_id)
            advance_episodes(db, conv, now)
            await expire_turns(db, conv, now)
            await db.flush()
            turns = (await db.scalars(select(Turn).where(
                Turn.conversation_id == conv.id
            ).order_by(Turn.created_at.desc()).limit(100))).all()
            facts = (await db.scalars(select(Fact).where(
                Fact.conversation_id == conv.id
            ).order_by(Fact.updated_at.desc()).limit(40))).all()
            logs = {}
            for kind, limit in (("mood", 10), ("preference", 12), ("episode", len(EPISODES))):
                changes = (await db.scalars(select(Change).where(
                    Change.conversation_id == conv.id, Change.kind == kind
                ).order_by(Change.at.desc(), Change.id.desc()).limit(limit))).all()
                logs[kind] = [change_view(change) for change in changes]
            mood_log = logs["mood"]
            options = self.models.options()
            provider = conv.provider or self.models.settings.llm_provider
            label = mood_label(conv.mood)
            return {
                "character": CHARACTER,
                "mood": {"level": conv.mood, "label": label, "emotion": AVATAR_FOR_MOOD[label],
                         "last_change": mood_log[0] if mood_log else None, "history": mood_log},
                "preferences": conv.preferences,
                "topics": TOPICS,
                "preference_history": logs["preference"],
                "episodes": list(reversed(logs["episode"])),
                "facts": [{"key": fact.key, "text": fact.text} for fact in facts],
                "turns": [turn_view(turn) for turn in reversed(turns)],
                "providers": options,
                "provider": provider,
                "voice_enabled": self.models.settings.voice_enabled,
            }

    async def preferences(self, session_id: UUID, request: PreferenceInput) -> dict:
        async with self.sessions.begin() as db:
            conv = await lock_conversation(db, session_id)
            apply_preference(db, conv, request, "Обратная связь в настройках общения", utcnow())
        return await self.state(session_id)

    async def select_provider(self, session_id: UUID, provider: Provider) -> dict:
        key, _ = self.models.settings.credentials(provider)
        if not key:
            raise ChatError(409, "Для этой модели нужен ключ в .env.")
        async with self.sessions.begin() as db:
            conv = await lock_conversation(db, session_id)
            conv.provider = provider
        return await self.state(session_id)

    async def send(self, session_id: UUID, request: TurnInput) -> dict:
        preparation = await self.prepare_turn(session_id, request)
        if preparation:
            provider, lease, context = preparation
            try:
                reply = await self.models.reply(provider, context)
            except ProviderError as exc:
                await self.finish_turn(session_id, request.id, lease, None, str(exc))
            else:
                await self.finish_turn(session_id, request.id, lease, reply, None)
        return await self.state(session_id)

    async def prepare_turn(self, session_id: UUID, request: TurnInput) -> tuple[Provider, UUID, dict] | None:
        now = utcnow()
        async with self.sessions.begin() as db:
            conv = await lock_conversation(db, session_id)
            advance_episodes(db, conv, now)
            active = await expire_turns(db, conv, now)
            turn = await db.get(Turn, (conv.id, request.id))
            if turn:
                expected_news = turn.news["id"] if turn.news else None
                if (turn.text, turn.channel, expected_news) != (request.text, request.channel, request.news_id):
                    raise ChatError(409, "Идентификатор уже принадлежит другой реплике.")
                if turn.status == "complete" or turn in active:
                    return None
                later_turn = await db.scalar(select(Turn.id).where(
                    Turn.conversation_id == conv.id, Turn.created_at > turn.created_at
                ).limit(1))
                if later_turn:
                    raise ChatError(409, "Для этой реплики уже есть более свежий ход. Отправь её заново.")
            if active:
                raise ChatError(409, "Кэри ещё отвечает на предыдущую реплику.")
            if turn is None:
                article = await db.get(NewsArticle, request.news_id) if request.news_id else None
                if request.news_id and article is None:
                    raise ChatError(404, "Новость не найдена. Обнови ленту.")
                turn = Turn(
                    id=request.id, conversation_id=conv.id, text=request.text, channel=request.channel,
                    created_at=now, news=article.view() if article else None,
                )
                db.add(turn)
                action = style_request(turn.text)
                if action:
                    apply_preference(
                        db, conv, PreferenceInput(action=action), f"Реплика «{turn.text}»", now,
                    )
            lease = uuid4()
            turn.status, turn.lease, turn.updated_at, turn.error = "pending", lease, now, None
            return conv.provider or self.models.settings.llm_provider, lease, await self.context(db, conv, turn)

    async def context(self, db: AsyncSession, conv: Conversation, turn: Turn) -> dict:
        previous = (await db.scalars(select(Turn).where(
            Turn.conversation_id == conv.id, Turn.id != turn.id
        ).order_by(Turn.created_at.desc()).limit(12))).all()
        facts = (await db.scalars(select(Fact).where(
            Fact.conversation_id == conv.id
        ).order_by(Fact.updated_at.desc()).limit(24))).all()
        return {
            "persona": CHARACTER,
            "character_mood": {"level": conv.mood, "label": mood_label(conv.mood)},
            "character_events": [
                {"title": event.title, "facts": event.body} for event in EPISODES[:conv.episode_count]
            ],
            "preferences": {
                "initiative": conv.preferences["initiative"],
                "brevity": conv.preferences["brevity"],
                "topic_weights": {label: conv.preferences[key] for key, label in TOPICS.items()},
            },
            "may_propose_new_topic": turn.id.int % 100 < conv.preferences["initiative"],
            "user_memories": {fact.key: fact.text for fact in facts},
            "recent_dialogue": [
                {"user": item.text, "kaeri": " ".join(part["text"] for part in item.segments or []),
                 "news": item.news}
                for item in reversed(previous)
            ],
            "current_message": turn.text,
            "channel": turn.channel,
            "selected_news": turn.news,
        }

    async def finish_turn(
        self, session_id: UUID, turn_id: UUID, lease: UUID,
        reply: ModelReply | None, error: str | None,
    ) -> None:
        now = utcnow()
        async with self.sessions.begin() as db:
            conv = await lock_conversation(db, session_id)
            turn = await db.get(Turn, (conv.id, turn_id))
            if turn is None or turn.status != "pending" or turn.lease != lease:
                return
            advance_episodes(db, conv, now)
            turn.status, turn.lease, turn.updated_at = ("complete" if reply else "failed"), None, now
            turn.error = error
            if reply is None:
                return
            turn.segments = [part.model_dump() for part in reply.segments]
            delta, reason = MOOD_SIGNALS[reply.mood_signal]
            change_mood(db, conv, delta, reason, now, "conversation")
            for candidate in {fact.key: fact for fact in reply.memories}.values():
                fact = await db.get(Fact, (conv.id, candidate.key))
                if fact is None:
                    fact = Fact(conversation_id=conv.id, key=candidate.key)
                    db.add(fact)
                fact.text, fact.origin, fact.updated_at = candidate.text, turn.id, now
