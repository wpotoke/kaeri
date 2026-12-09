from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Emotion = Literal["calm", "concern", "warm", "joy", "thoughtful"]
Channel = Literal["text", "voice"]
MoodSignal = Literal["neutral", "difficult_news", "good_news", "support", "disagreement"]
StyleAction = Literal["initiative_more", "initiative_less", "shorter", "longer", "topic_more", "topic_less", "reset"]
Topic = Literal["city", "study", "audio", "everyday"]
TOPICS = {"city": "Москва", "study": "Учёба", "audio": "Звуки и музыка", "everyday": "Повседневное"}
START_MOOD = 55
START_PREFERENCES = {"initiative": 50, "brevity": 50, **{key: 50 for key in TOPICS}}
MOOD_SIGNALS = {
    "neutral": (0, ""),
    "difficult_news": (-5, "Кэри откликнулась на трудную новость в разговоре."),
    "good_news": (6, "Кэри порадовалась хорошей новости в разговоре."),
    "support": (4, "Кэри почувствовала поддержку в разговоре."),
    "disagreement": (-3, "После несогласия Кэри стала немного сдержаннее."),
}
AVATAR_FOR_MOOD: dict[str, Emotion] = {"Воодушевлена": "joy", "Задумчива": "thoughtful", "Спокойна": "calm"}
CHARACTER = {
    "name": "Кэри",
    "age": 21,
    "city": "Москва, Россия",
    "study": "МГУ · факультет журналистики",
    "bio": (
        "Кэри учится на втором курсе журфака МГУ и собирает звуковую карту Москвы. "
        "Вместо фотографий она записывает трамваи, шаги на лестницах и голоса дворов."
    ),
    "traits": "Любопытная, наблюдательная, тёплая. С суховатым юмором. Умеет спорить спокойно.",
    "habits": ["Записывает один городской звук в день", "Рисует маршруты от руки", "Берёт в дорогу чай с чабрецом"],
    "friends": [
        {"name": "Яна", "about": "Подруга с журфака. Верстает карту и иногда зовёт Кэри в кино."},
        {"name": "Илья", "about": "Друг из студенческого радио. Помогает с монтажом и даёт ей диктофон."},
    ],
}


@dataclass(frozen=True)
class Episode:
    key: str
    delay: timedelta
    title: str
    body: str
    message: str
    mood_delta: int


EPISODES = (
    Episode(
        "recording",
        timedelta(),
        "Город на слух",
        "Кэри и Яна начали карту повседневных звуков Москвы. Первая запись сделана у метро «Университет».",
        "Привет! Мы с Яной собираем звуковую карту Москвы. Я уже записала двери поезда на «Университете». А ты по какому звуку узнал бы свой район?",
        0,
    ),
    Episode(
        "wind",
        timedelta(minutes=2),
        "Ветер в микрофоне",
        "Илья прослушал дорожку. Ветер заглушил запись во дворе, и её придётся сделать ещё раз.",
        "Илья послушал мою запись из двора. Там ветер так победил диктофон, что город почти пропал. Пойду ещё раз, уже с ветрозащитой.",
        -11,
    ),
    Episode(
        "courtyard",
        timedelta(minutes=12),
        "Повторная запись",
        "Илья одолжил ветрозащиту. Во второй записи отчётливо слышны шаги по железной лестнице.",
        "Перезаписала двор с Ильиной ветрозащитой. Теперь там слышно, как кто-то поднимается по железной лестнице. Я этого звука будто всю жизнь ждала.",
        13,
    ),
    Episode(
        "layout",
        timedelta(days=1),
        "Первая версия карты",
        "Яна добавила дорожки в макет. Она предложила открывать карту звуком лестницы, и Кэри согласилась.",
        "Яна собрала первый макет! Мы открыли карту звуком лестницы. Обычный двор, а с хорошими наушниками будто заново его видишь.",
        8,
    ),
    Episode(
        "listening",
        timedelta(days=3),
        "Прослушивание в студии",
        "Кэри, Яна и Илья дали однокурсникам послушать макет. Следующую запись хотят сделать вместе.",
        "Мы включили карту на студенческом радио. Кто-то узнал двор раньше, чем прочёл адрес. Вот ради такого я и таскала диктофон.",
        7,
    ),
)


class Segment(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    text: str = Field(min_length=1, max_length=700)
    emotion: Emotion


class MemoryCandidate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    key: str = Field(min_length=1, max_length=50, pattern=r"^[a-z][a-z0-9_]*$")
    text: str = Field(min_length=1, max_length=260)


class ModelReply(BaseModel):
    model_config = ConfigDict(extra="forbid")
    segments: list[Segment] = Field(min_length=1, max_length=3)
    mood_signal: MoodSignal
    memories: list[MemoryCandidate] = Field(max_length=3)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def mood_label(level: int) -> str:
    if level >= 64:
        return "Воодушевлена"
    if level <= 47:
        return "Задумчива"
    return "Спокойна"


def bounded(value: int, low: int, high: int) -> int:
    return max(low, min(high, value))


def style_request(text: str) -> StyleAction | None:
    words = " ".join(text.lower().replace("ё", "е").split()).rstrip(".!?")
    if len(words) > 160:
        return None
    for action, phrases in (
        ("initiative_less", ("реже предлагай новые темы", "реже меняй тему", "реже начинай новые темы")),
        ("initiative_more", ("чаще предлагай новые темы", "чаще начинай новые темы")),
        ("shorter", ("отвечай короче", "пиши короче", "давай покороче")),
        ("longer", ("отвечай подробнее", "пиши подробнее", "давай подробнее")),
    ):
        if words in phrases or words in {f"{phrase}, пожалуйста" for phrase in phrases}:
            return action
    return None
