import asyncio
import re
from datetime import datetime, timedelta
from difflib import SequenceMatcher
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.background import BackgroundTasks

from .config import Provider
from .database import Change, Conversation, Fact, NewsArticle, Turn
from .domain import (
    APOLOGY_COOLDOWN, AVATAR_FOR_MOOD, CHARACTER, EPISODES, MIN_MOOD, MOOD_RECOVERY_INTERVAL,
    MOOD_RECOVERY_STEP, MOOD_SIGNALS, MOOD_STYLE, REACTION_DURATION, REACTIONS, START_MOOD,
    START_PREFERENCES, TOPICS, Channel, ModelReply, MoodSignal, StyleAction, Topic,
    asks_for_details, bounded, direct_signal, friends_in_context, is_compliment, mood_after,
    mood_label, normalized, story_mode, style_request, utcnow,
)
from .news import NewsService, news_intent, refers_to_article
from .providers import LanguageModels, ProviderError

TURN_LEASE = timedelta(seconds=115)
UPSET_REPLY_DELAY = timedelta(seconds=15)
ACTIVE_TURN_STATUSES = ("pending", "waiting")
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
    waiting_until = turn.updated_at + UPSET_REPLY_DELAY if turn.status == "waiting" else None
    return {
        "id": str(turn.id), "text": turn.text, "channel": turn.channel,
        "status": "pending" if waiting_until else turn.status, "created_at": turn.created_at.isoformat(),
        "waiting_until": waiting_until.isoformat() if waiting_until else None,
        "segments": turn.segments or [], "news": turn.news, "error": turn.error,
    }


def repeated_compliment_reply(reply: ModelReply, dialogue: list[dict]) -> bool:
    text = normalized(" ".join(part.text for part in reply.segments))
    if re.search(r"\b(?:это приняла|приняла это|спасибо[,. ]+(?:я )?приняла)\b", text):
        return True
    words = " ".join(re.findall(r"\w+", text))
    for entry in dialogue[-3:]:
        previous = " ".join(re.findall(r"\w+", normalized(entry["kaeri"])))
        if not previous:
            continue
        if words.partition(" ")[0] == previous.partition(" ")[0] == "спасибо":
            return True
        if SequenceMatcher(None, words, previous).ratio() >= 0.78:
            return True
    return False


def active_reaction(turns: list[Turn], now: datetime) -> dict | None:
    for turn in turns:
        if turn.status == "complete" and turn.segments and turn.segments[0]["emotion"] != "calm":
            expires_at = turn.updated_at + REACTION_DURATION
            if expires_at > now:
                return {"emotion": turn.segments[0]["emotion"], "expires_at": expires_at.isoformat()}
    return None


def change_view(change: Change) -> dict:
    return {"id": change.id, "at": change.at.isoformat(), **change.payload}


async def lock_conversation(db: AsyncSession, conversation_id: UUID) -> Conversation:
    return (await db.scalars(
        select(Conversation).where(Conversation.id == conversation_id).with_for_update()
    )).one()


def change_mood(
    db: AsyncSession, conversation: Conversation, delta: int, reason: str, now: datetime, origin: str,
    signal: MoodSignal | None = None,
) -> None:
    before = conversation.mood
    after = bounded(before + delta, MIN_MOOD, 85)
    if after == before:
        return
    conversation.mood = after
    payload = {"before": before, "after": after, "reason": reason, "origin": origin}
    if signal:
        payload["signal"] = signal
    db.add(Change(
        conversation_id=conversation.id, kind="mood", at=now,
        payload=payload,
    ))


def recover_mood(db: AsyncSession, conversation: Conversation, since: datetime, until: datetime) -> None:
    steps = (until - since) // MOOD_RECOVERY_INTERVAL
    if steps <= 0 or conversation.mood >= START_MOOD:
        return
    amount = min(START_MOOD - conversation.mood, steps * MOOD_RECOVERY_STEP)
    steps_used = (amount + MOOD_RECOVERY_STEP - 1) // MOOD_RECOVERY_STEP
    at = since + steps_used * MOOD_RECOVERY_INTERVAL
    change_mood(db, conversation, amount, "За время паузы Кэри немного отошла.", at, "time")


async def advance_life_and_mood(db: AsyncSession, conversation: Conversation, now: datetime) -> None:
    created = conversation.created_at
    upcoming = EPISODES[conversation.episode_count:]
    if conversation.mood >= START_MOOD and (not upcoming or created + upcoming[0].delay > now):
        return
    last_turn_at = await db.scalar(select(Turn.updated_at).where(
        Turn.conversation_id == conversation.id,
    ).order_by(Turn.created_at.desc()).limit(1))
    last_mood_at = await db.scalar(select(Change.at).where(
        Change.conversation_id == conversation.id, Change.kind == "mood",
    ).order_by(Change.at.desc()).limit(1))
    cursor = max(created, last_turn_at or created, last_mood_at or created)
    occurred = EPISODES[:conversation.episode_count]
    if occurred:
        cursor = max(cursor, created + occurred[-1].delay)

    for episode in upcoming:
        due_at = created + episode.delay
        if due_at > now:
            break
        recover_mood(db, conversation, cursor, due_at)
        db.add(Change(
            conversation_id=conversation.id, kind="episode", at=due_at,
            payload={"key": episode.key, "title": episode.title, "body": episode.body},
        ))
        cursor = max(cursor, due_at)
        change_mood(db, conversation, episode.mood_delta, episode.body, cursor, "life")
        conversation.episode_count += 1
    recover_mood(db, conversation, cursor, now)


async def conversation_mood_after(
    db: AsyncSession, conv: Conversation, signal: MoodSignal, now: datetime,
) -> int:
    level = mood_after(conv.mood, signal)
    if signal != "apology" or level == conv.mood:
        return level
    credited = await db.scalar(select(Change.id).where(
        Change.conversation_id == conv.id, Change.kind == "mood", Change.at > now - APOLOGY_COOLDOWN,
        or_(Change.payload["signal"].astext == "apology", Change.payload["reason"].astext == MOOD_SIGNALS["apology"][1]),
    ).limit(1))
    return conv.mood if credited is not None else level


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
        Turn.conversation_id == conversation.id, Turn.status.in_(ACTIVE_TURN_STATUSES)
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
    def __init__(self, sessions: async_sessionmaker, models: LanguageModels, news: NewsService):
        self.sessions = sessions
        self.models = models
        self.news = news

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
            await advance_life_and_mood(db, conv, now)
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
            settings = self.models.settings
            provider = conv.provider or settings.llm_provider
            label = mood_label(conv.mood)
            return {
                "character": CHARACTER,
                "mood": {"level": conv.mood, "label": label, "emotion": AVATAR_FOR_MOOD[label],
                         "last_change": mood_log[0] if mood_log else None, "history": mood_log},
                "reaction": active_reaction(turns, now),
                "preferences": conv.preferences,
                "topics": TOPICS,
                "preference_history": logs["preference"],
                "episodes": list(reversed(logs["episode"])),
                "facts": [{"key": fact.key, "text": fact.text} for fact in facts],
                "turns": [turn_view(turn) for turn in reversed(turns)],
                "providers": options,
                "provider": provider,
                "voice_enabled": settings.voice_enabled,
                "voice_tts": {
                    "provider": settings.voice_tts_provider,
                    "model": settings.voicestudio_tts_model if settings.voice_tts_provider == "voicestudio" else "Supertonic 3",
                },
            }

    async def preferences(self, session_id: UUID, request: PreferenceInput) -> dict:
        async with self.sessions.begin() as db:
            conv = await lock_conversation(db, session_id)
            apply_preference(db, conv, request, "Обратная связь в настройках общения", utcnow())
        return await self.state(session_id)

    async def select_provider(self, session_id: UUID, provider: Provider) -> dict:
        if not self.models.settings.provider_configured(provider):
            setting = "адрес LOCAL_MODEL_URL" if provider == "local" else "ключ провайдера"
            raise ChatError(409, f"Добавь {setting} в .env.")
        async with self.sessions.begin() as db:
            conv = await lock_conversation(db, session_id)
            conv.provider = provider
        return await self.state(session_id)

    async def send(self, session_id: UUID, request: TurnInput, background: BackgroundTasks) -> dict:
        intent = news_intent(request.text)
        if intent in ("fresh", "more"):
            await self.news.refresh()
        preparation = await self.prepare_turn(session_id, request, intent)
        if preparation:
            provider, lease, context, waiting_until = preparation
            if waiting_until:
                background.add_task(self.answer, session_id, request.id, provider, lease, context, waiting_until)
            else:
                await self.answer(session_id, request.id, provider, lease, context, None)
        return await self.state(session_id)

    async def answer(
        self, session_id: UUID, turn_id: UUID, provider: Provider, lease: UUID,
        context: dict, waiting_until: datetime | None,
    ) -> None:
        if context["selected_news"]:
            context["selected_news"] = await self.news.with_article_text(context["selected_news"])
        error = None
        try:
            reply = await self.models.reply(provider, context)
        except ProviderError as exc:
            reply, error = None, str(exc)
        else:
            if context["compliment"] and repeated_compliment_reply(reply, context["recent_dialogue"]):
                try:
                    async with asyncio.timeout(7):
                        alternative = await self.models.reply(provider, {
                            **context,
                            "rewrite_reply": " ".join(part.text for part in reply.segments),
                        })
                except (ProviderError, TimeoutError):
                    pass
                else:
                    if not repeated_compliment_reply(alternative, context["recent_dialogue"]):
                        reply = alternative
        if waiting_until:
            await asyncio.sleep(max(0, (waiting_until - utcnow()).total_seconds()))
        await self.finish_turn(session_id, turn_id, lease, reply, error)

    async def prepare_turn(
        self, session_id: UUID, request: TurnInput, intent: str | None,
    ) -> tuple[Provider, UUID, dict, datetime | None] | None:
        now = utcnow()
        async with self.sessions.begin() as db:
            conv = await lock_conversation(db, session_id)
            await advance_life_and_mood(db, conv, now)
            active = await expire_turns(db, conv, now)
            turn = await db.get(Turn, (conv.id, request.id))
            if turn:
                expected_news = turn.news["id"] if turn.news else None
                if (turn.text, turn.channel) != (request.text, request.channel) or (
                    request.news_id and request.news_id != expected_news
                ):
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
            previous = (await db.scalars(select(Turn).where(
                Turn.conversation_id == conv.id, Turn.id != request.id, Turn.status == "complete",
            ).order_by(Turn.created_at.desc()).limit(12))).all()
            previous_article = previous[0].news if previous else None
            article_reference = refers_to_article(request.text)
            if intent == "followup" and article_reference and not previous_article:
                previous_article = next((item.news for item in previous[:3] if item.news), None)
            if (intent in ("more", "followup") and not previous_article and not article_reference
                    and "новост" not in request.text.casefold()):
                intent = None
            if turn is None:
                article = await db.get(NewsArticle, request.news_id) if request.news_id else None
                if request.news_id and article is None:
                    raise ChatError(404, "Источник новости больше недоступен.")
                if article:
                    chosen_news = article.view()
                elif intent == "followup":
                    chosen_news = previous_article
                elif intent in ("fresh", "more"):
                    chosen_news = await self.news.unseen(db, conv.id, now)
                else:
                    chosen_news = None
                turn = Turn(
                    id=request.id, conversation_id=conv.id, text=request.text, channel=request.channel,
                    created_at=now, news=chosen_news,
                )
                db.add(turn)
                action = style_request(turn.text)
                if action:
                    apply_preference(
                        db, conv, PreferenceInput(action=action), f"Реплика «{turn.text}»", now,
                    )
            lease = uuid4()
            signal = direct_signal(turn.text)
            low_mood = conv.mood <= MIN_MOOD or (signal == "insult" and mood_after(conv.mood, signal) <= MIN_MOOD)
            waiting_until = now + UPSET_REPLY_DELAY if turn.channel == "text" and low_mood else None
            turn.status = "waiting" if waiting_until else "pending"
            turn.lease, turn.updated_at, turn.error = lease, now, None
            context = await self.context(db, conv, turn, previous, intent)
            return conv.provider or self.models.settings.llm_provider, lease, context, waiting_until

    async def context(
        self, db: AsyncSession, conv: Conversation, turn: Turn, previous: list[Turn], intent: str | None,
    ) -> dict:
        facts = (await db.scalars(select(Fact).where(
            Fact.conversation_id == conv.id
        ).order_by(Fact.updated_at.desc()).limit(24))).all()
        dialogue = [
            {"user": item.text[:1000], "kaeri": " ".join(part["text"] for part in item.segments or [])[:1100]}
            for item in reversed(previous)
        ]
        signal = direct_signal(turn.text)
        level = await conversation_mood_after(db, conv, signal, turn.updated_at) if signal else conv.mood
        mood = mood_label(level)
        last_topic = f"{dialogue[-1]['user']} {dialogue[-1]['kaeri']}" if dialogue else ""
        personal_story = "off" if intent or turn.news or signal else story_mode(
            turn.text, last_topic, conv.preferences["initiative"], conv.preferences["audio"],
        )
        friend_updates = {
            name: update for event in EPISODES[:conv.episode_count] for name, update in event.friend_updates
        } if personal_story != "off" and friends_in_context(turn.text, last_topic) else {}
        words = normalized(turn.text).strip(".!? ")
        already_said = sum(normalized(entry["user"]).strip(".!? ") == words for entry in dialogue[-4:])
        return {
            "persona": CHARACTER,
            "character_mood": {"level": level, "label": mood, "reply_style": MOOD_STYLE[mood]},
            "direct_signal": signal,
            "personal_story": personal_story,
            "character_events": [
                {"title": event.title, "facts": event.body} for event in EPISODES[:conv.episode_count]
            ] if personal_story != "off" else [],
            "friend_updates": friend_updates,
            "preferences": {
                "initiative": conv.preferences["initiative"],
                "brevity": conv.preferences["brevity"],
                "topic_weights": {label: conv.preferences[key] for key, label in TOPICS.items()},
            },
            "user_memories": {fact.key: fact.text for fact in facts},
            "recent_dialogue": dialogue,
            "compliment": is_compliment(turn.text),
            "repeated_message": already_said == 1,
            "asked_for_details": asks_for_details(turn.text),
            "current_message": turn.text,
            "channel": turn.channel,
            "news_intent": intent,
            "selected_news": turn.news,
            "news_feed_stale": self.news.stale if intent else False,
        }

    async def finish_turn(
        self, session_id: UUID, turn_id: UUID, lease: UUID,
        reply: ModelReply | None, error: str | None,
    ) -> None:
        now = utcnow()
        async with self.sessions.begin() as db:
            conv = await lock_conversation(db, session_id)
            turn = await db.get(Turn, (conv.id, turn_id))
            if turn is None or turn.status not in ACTIVE_TURN_STATUSES or turn.lease != lease:
                return
            await advance_life_and_mood(db, conv, now)
            turn.status, turn.lease, turn.updated_at = ("complete" if reply else "failed"), None, now
            turn.error = error
            if reply is None:
                return
            signal = direct_signal(turn.text) or reply.mood_signal
            emotion = REACTIONS[signal]
            turn.segments = [{"text": part.text, "emotion": emotion} for part in reply.segments]
            _, reason = MOOD_SIGNALS[signal]
            level = await conversation_mood_after(db, conv, signal, now)
            change_mood(db, conv, level - conv.mood, reason, now, "conversation", signal)
            for candidate in {fact.key: fact for fact in reply.memories}.values():
                fact = await db.get(Fact, (conv.id, candidate.key))
                if fact is None:
                    fact = Fact(conversation_id=conv.id, key=candidate.key)
                    db.add(fact)
                fact.text, fact.origin, fact.updated_at = candidate.text, turn.id, now
