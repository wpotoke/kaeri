import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Emotion = Literal["calm", "concern", "warm", "joy", "thoughtful", "upset"]
Channel = Literal["text", "voice"]
MoodSignal = Literal["neutral", "difficult_news", "good_news", "support", "disagreement", "insult", "apology"]
StyleAction = Literal["initiative_more", "initiative_less", "shorter", "longer", "topic_more", "topic_less", "reset"]
Topic = Literal["city", "study", "audio", "everyday"]
TOPICS = {"city": "Москва", "study": "Учёба", "audio": "Звуки и музыка", "everyday": "Повседневное"}
START_MOOD = 55
MIN_MOOD = 15
START_PREFERENCES = {"initiative": 50, "brevity": 50, **{key: 50 for key in TOPICS}}
REACTION_DURATION = timedelta(minutes=3)
MOOD_RECOVERY_INTERVAL = timedelta(minutes=15)
MOOD_RECOVERY_STEP = 3
APOLOGY_COOLDOWN = timedelta(minutes=15)
MOOD_SIGNALS: dict[MoodSignal, tuple[int, str]] = {
    "neutral": (0, ""),
    "difficult_news": (-7, "Кэри посочувствовала собеседнику после трудной новости."),
    "good_news": (6, "Кэри порадовалась хорошей новости в разговоре."),
    "support": (4, "Кэри почувствовала поддержку в разговоре."),
    "disagreement": (-3, "После несогласия Кэри стала немного сдержаннее."),
    "insult": (-18, "Кэри расстроилась из-за грубости в свой адрес."),
    "apology": (12, "После извинения Кэри стало немного легче."),
}
REACTIONS: dict[MoodSignal, Emotion] = {
    "neutral": "calm", "difficult_news": "concern", "good_news": "joy", "support": "warm",
    "disagreement": "thoughtful", "insult": "upset", "apology": "warm",
}
AVATAR_FOR_MOOD: dict[str, Emotion] = {
    "Воодушевлена": "joy", "Задумчива": "thoughtful", "Спокойна": "calm", "Расстроена": "upset",
}
MOOD_STYLE = {
    "Воодушевлена": "Живые формулировки и чуть больше конкретных деталей. Возможен лёгкий юмор к месту.",
    "Спокойна": "Обычный тёплый тон, естественный ритм и спокойная готовность разговаривать.",
    "Задумчива": "Тихий, вдумчивый тон. Наблюдение или конкретная деталь вместо весёлых восклицаний.",
    "Расстроена": "На обычный вопрос ответь одной-двумя сдержанными фразами, без дежурного встречного вопроса. Оставайся отзывчивой, если просят поддержки или подробностей. Можно оттаять от доброго слова, даже если настроение пока низкое.",
}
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
    "details": {
        "Рост": "167 см",
        "День рождения": "26 сентября",
        "Музыка": "Камерный джаз и инди. Любит слушать записи живых концертов.",
        "Кино": "Любит камерные комедии и документальное кино о людях. В «Душе» ей больше всего понравилась музыка.",
        "Любимое место": "Дворы возле метро «Университет», особенно после дождя.",
    },
    "friends": [
        {"name": "Яна", "about": "Подруга с журфака, верстает звуковую карту. Рисует в блокноте в метро, не любит переделывать макет в последний момент. Обычно выбирает фильм, а Кэри выбирает сеанс."},
        {"name": "Илья", "about": "Друг из студенческого радио. Помогает с монтажом, чинит разъёмы и даёт Кэри диктофон. Со стороны тихий, но о звуке говорит часами."},
    ],
}


@dataclass(frozen=True)
class Episode:
    key: str
    delay: timedelta
    title: str
    body: str
    mood_delta: int
    friend_updates: tuple[tuple[str, str], ...] = ()


EPISODES = (
    Episode(
        "recording",
        timedelta(),
        "Город на слух",
        "Кэри и Яна начали карту повседневных звуков Москвы. Первая запись сделана у метро «Университет».",
        0,
        (("Яна", "Рада первому звуку, уже набросала маршрут на бумаге."),
         ("Илья", "Устал после вечернего эфира на студенческом радио. Всё равно попросил прислать первую запись, ему любопытно послушать.")),
    ),
    Episode(
        "wind",
        timedelta(minutes=2),
        "Ветер в микрофоне",
        "Илья прослушал дорожку. Ветер заглушил запись во дворе, и её придётся сделать ещё раз.",
        -11,
        (("Илья", "Досадно из-за ветра, но он предложил попробовать ветрозащиту."),),
    ),
    Episode(
        "courtyard",
        timedelta(minutes=12),
        "Повторная запись",
        "Илья одолжил ветрозащиту. Во второй записи отчётливо слышны шаги по железной лестнице.",
        13,
        (("Илья", "Обрадовался, что на второй дорожке слышны шаги, и предложил оставить скрип ступеней."),),
    ),
    Episode(
        "layout",
        timedelta(days=1),
        "Первая версия карты",
        "Яна добавила дорожки в макет. Она предложила открывать карту звуком лестницы, и Кэри согласилась.",
        8,
        (("Яна", "Довольна первым макетом. Долго выбирала, с какого звука начать, и остановилась на лестнице."),),
    ),
    Episode(
        "listening",
        timedelta(days=3),
        "Прослушивание в студии",
        "Кэри, Яна и Илья дали однокурсникам послушать макет. Следующую запись хотят сделать вместе.",
        7,
        (("Яна", "Выдохнула после прослушивания. Обрадовалась, что однокурсники узнали знакомые места по звуку."),
         ("Илья", "Доволен прослушиванием. Предложил всем вместе выйти за следующей записью.")),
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
    if level <= 42:
        return "Расстроена"
    if level <= 49:
        return "Задумчива"
    return "Спокойна"


def bounded(value: int, low: int, high: int) -> int:
    return max(low, min(high, value))


def mood_after(level: int, signal: MoodSignal) -> int:
    changed = level + MOOD_SIGNALS[signal][0]
    if signal == "apology":
        return min(changed, max(level, START_MOOD))
    return bounded(changed, MIN_MOOD, 42 if signal == "insult" else 85)


def normalized(text: str) -> str:
    return " ".join(text.casefold().replace("ё", "е").split())


DIRECT_INSULT = re.compile(
    r"^(?:(?:да|ну|кэри)[,\s]+)*(?:ты\s+(?:(?:просто|вообще|такая|полная|реально)\s+){0,3}"
    r"(?:дура|тупая|тупица|идиотка|мразь|уродина|безмозглая)|"
    r"(?:иди|пошла)\s+(?:на\s*)?(?:нахер|нахуй|нахрен|хер|хуй|хрен|фиг))\b"
)
INSULTING_REQUEST = re.compile(
    r"^(?:(?:да|ну|блин|блять)[,\s]+)*(?:подробнее\s+)?(?:скажи|ответь|объясни|расскажи)"
    r"[^.!?\"«»]{0,80}[,\s]+(?:дура|тупица|идиотка)[.!?\s]*$"
)
APOLOGY = re.compile(
    r"^(?:(?:кэри|слушай|ладно|ну|э{2,})[,\s]+)*(?:прости|извини)(?: меня)?"
    r"(?:[.!]+$|$|[, ]+(?:за (?:грубость|оскорбление|резкость)|(?:я )?был(?:а)? (?:груб\w*|резок|резка)))"
)
PERSONAL_QUESTION = re.compile(
    r"\b(?:как (?:у тебя дела|твои дела|ты|дела)|чем (?:ты )?занимаешься|что (?:ты )?делаешь|"
    r"что у тебя нового|какие у тебя новости|расскажи о себе|расскажи про себя|"
    r"как продвигается|как прошел (?:твой )?день|ян[ауые]|иль[яюие]|журфак\w*|звуков\w+ карт\w+)\b"
)
SHARED_TOPIC = re.compile(r"\b(?:звук\w*|запис\w*|диктофон\w*|трамва\w*|микрофон\w*|радио|музык\w*)\b")
FRIENDS = re.compile(r"\b(?:друзь\w*|подруг\w*|ян(?:а|у|е|ы|ой)|иль(?:я|ю|е|и|ей))\b")
FRIEND_FOLLOW_UP = re.compile(r"\b(?:как (?:у них|они|она|он)|что (?:с ними|у них)|про (?:них|нее|него))\b")
DETAILS = re.compile(r"\b(?:по)?подробнее\b|\b(?:подробней|поясни|разверни|поподробней)\b")
COMPLIMENT = re.compile(
    r"^(?:(?:ну|да|спасибо)[,\s]+)?(?:(?:ты|моя)[,\s]+)?"
    r"(?:(?:вообще|просто|очень|реально)[,\s]+)*"
    r"(?:умниц[аы]|золотце|(?:самая )?лучшая|мил(?:ая|ашка)|красивая|красава|молодец|зай(?:ка)?|котик|лапуля)"
    r"(?:[,\s]+(?:ты|моя|самая лучшая|зайка|котик|лапуля))*[.!?\s🙂❤️)]*$"
)
STORY_FOLLOW_UP = re.compile(
    r"^(?:(?:и|а) )?(?:(?:что (?:было )?)?(?:дальше|потом)|расскажи подробнее|как (?:это|все) было)[?!. ]*$"
)


def direct_signal(text: str) -> MoodSignal | None:
    words = normalized(text)
    if DIRECT_INSULT.match(words) or INSULTING_REQUEST.fullmatch(words):
        return "insult"
    if APOLOGY.match(words):
        return "apology"
    return None


def asks_for_details(text: str) -> bool:
    return bool(DETAILS.search(normalized(text)))


def is_compliment(text: str) -> bool:
    return bool(COMPLIMENT.fullmatch(normalized(text)))


def friends_in_context(text: str, previous_topic: str) -> bool:
    words = normalized(text)
    return bool(FRIENDS.search(words) or (
        FRIENDS.search(normalized(previous_topic)) and (FRIEND_FOLLOW_UP.search(words) or asks_for_details(words))
    ))


def story_mode(text: str, previous_reply: str, initiative: int, audio_weight: int) -> str:
    words = normalized(text)
    if friends_in_context(words, previous_reply) or PERSONAL_QUESTION.search(words) or (
        STORY_FOLLOW_UP.match(words) and SHARED_TOPIC.search(normalized(previous_reply))
    ):
        return "continue"
    if initiative >= 45 and audio_weight >= 40 and SHARED_TOPIC.search(words):
        return "mention"
    return "off"


def style_request(text: str) -> StyleAction | None:
    words = normalized(text).rstrip(".!?")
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
