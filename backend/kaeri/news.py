import asyncio
import hashlib
import logging
import re
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html import unescape
from html.parser import HTMLParser
from time import monotonic
from urllib.parse import urlparse, urlunparse
from uuid import UUID

import httpx
from defusedxml.ElementTree import fromstring
from defusedxml.common import DefusedXmlException
from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from xml.etree.ElementTree import ParseError

from .database import NewsArticle, Turn
from .domain import asks_for_details, normalized, utcnow

FEED_URL = "https://www.mos.ru/rss"
SOURCE = "Портал Москвы"
MOSCOW = timezone(timedelta(hours=3))
FRESH_FOR = timedelta(hours=48)
NEWS_PATHS = ("/news/item/", "/mayor/themes/")
NEWS_HOSTS = ("www.mos.ru", "mos.ru")
NEWS_HEADERS = {"User-Agent": "Kaeri/0.1 (Moscow news reader)"}
ARTICLE_LIMIT = 1_500_000
ARTICLE_TEXT_LIMIT = 6000
ARTICLE_REFERENCE = re.compile(
    r"\b(?:об этой|про эту|повтори|разбери эту) новост\w*\b|\b(?:эту|этой|саму) стать\w*\b|"
    r"\b(?:читала|прочитала|открывала)\b[^.!?]{0,40}\b(?:стать\w*|материал\w*|новост\w*)\b|"
    r"\b(?:дай|открой|покажи)\b[^.!?]{0,25}\b(?:ссылк\w*|источник)\b"
)
logger = logging.getLogger(__name__)


def refresh_window(at: datetime) -> datetime:
    local = at.astimezone(MOSCOW)
    return local.replace(hour=(local.hour // 12) * 12, minute=0, second=0, microsecond=0)


def refers_to_article(text: str) -> bool:
    return bool(ARTICLE_REFERENCE.search(normalized(text)))


def news_intent(text: str) -> str | None:
    words = normalized(text)
    if refers_to_article(words):
        return "followup"
    personal = re.search(r"\b(?:у тебя|из твоей жизни|твои)\b", words)
    city = re.search(r"\b(?:москв\w*|город\w*)\b", words)
    if (personal and not city) or words.startswith(("у меня ", "мои новости")):
        return None
    if re.search(r"\b(?:еще|другую|следующую) новост\w*\b", words) or re.fullmatch(
        r"(?:а )?(?:еще|что еще|давай другую)[?.! ]*", words,
    ):
        return "more"
    if re.search(
        r"\b(?:(?:что (?:нового|происходит|случилось|сегодня произошло))\s+(?:в|по)\s+(?:москв\w*|город\w*)|"
        r"(?:какие|есть|слышала|расскажи|рассказать|покажи|показать|скажи|сказать|знаешь|обсудим|что по|дай)\b[^.!?]{0,40}\bновост\w*|"
        r"^(?:свеж\w+|последн\w+) новост\w*)\b", words,
    ) or re.fullmatch(r"(?:а )?новости(?: москвы)?[?.! ]*", words):
        return "fresh"
    if asks_for_details(words) or re.search(
        r"\b(?:а подробности|где это|что это значит|когда это|что думаешь (?:про них|об этом|про это)|"
        r"а почему (?:так|это|там)|а кто (?:там|победил))\b", words,
    ):
        return "followup"
    return None


def fresh_articles(now: datetime):
    return select(NewsArticle).where(
        or_(*(NewsArticle.url.startswith(f"https://{host}{path}")
              for host in NEWS_HOSTS for path in NEWS_PATHS)),
        NewsArticle.published_at.between(now - FRESH_FOR, now + timedelta(minutes=10)),
    ).order_by(NewsArticle.published_at.desc(), NewsArticle.id)


def plain(text: str, limit: int) -> str:
    return " ".join(re.sub(r"<[^>]*>", " ", unescape(text)).split())[:limit]


def parse_feed(content: bytes, now: datetime) -> list[dict]:
    articles = {}
    for item in fromstring(content).findall("./channel/item")[:40]:
        url = (item.findtext("link") or "").strip()
        parsed = urlparse(url)
        title = plain(item.findtext("title") or "", 260)
        if (
            parsed.scheme != "https" or parsed.netloc not in NEWS_HOSTS or not title
            or not parsed.path.startswith(NEWS_PATHS)
        ):
            continue
        try:
            published = parsedate_to_datetime(item.findtext("pubDate") or "")
        except (ValueError, TypeError):
            continue
        if published.tzinfo is None:
            published = published.replace(tzinfo=timezone.utc)
        if published > now + timedelta(minutes=10):
            continue
        url = urlunparse((parsed.scheme, "www.mos.ru", parsed.path.rstrip("/") + "/", "", "", ""))
        article_id = hashlib.sha256(url.encode()).hexdigest()[:24]
        articles[article_id] = {
            "id": article_id,
            "title": title,
            "description": plain(item.findtext("description") or "", 1100),
            "url": url,
            "source": SOURCE,
            "published_at": published,
            "retrieved_at": now,
        }
    return list(articles.values())


class ArticleText(HTMLParser):
    """Collect visible text inside the Moscow portal's article body."""

    blocks = {"p", "br", "li", "blockquote", "h2", "h3"}
    hidden = {"script", "style", "noscript", "svg"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tag: str | None = None
        self.depth = 0
        self.skipping: str | None = None
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self.skipping:
            return
        if self.tag is None:
            if "news-article__text" in (dict(attrs).get("class") or "").split():
                self.tag, self.depth = tag, 1
        elif self.depth:
            if tag == self.tag:
                self.depth += 1
            if tag in self.hidden:
                self.skipping = tag
            if tag in self.blocks:
                self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if self.skipping:
            if tag == self.skipping:
                self.skipping = None
            return
        if self.depth and tag in self.blocks:
            self.parts.append("\n")
        if self.depth and tag == self.tag:
            self.depth -= 1

    def handle_data(self, data: str) -> None:
        if self.depth and not self.skipping:
            self.parts.append(data)

    def text(self) -> str:
        lines = (" ".join(line.split()) for line in "".join(self.parts).splitlines())
        return "\n".join(line for line in lines if line)[:ARTICLE_TEXT_LIMIT]


class NewsService:
    def __init__(self, client: httpx.AsyncClient, sessions: async_sessionmaker):
        self.client = client
        self.sessions = sessions
        self.lock = asyncio.Lock()
        self.last_attempt: datetime | None = None
        self.stale = False
        self.article_cache: OrderedDict[str, tuple[float, str | None]] = OrderedDict()

    async def refresh(self, now: datetime | None = None) -> None:
        now = now or utcnow()
        window = refresh_window(now)
        async with self.lock:
            if self.last_attempt == window:
                return
            async with self.sessions() as db:
                last_success = await db.scalar(select(func.max(NewsArticle.retrieved_at)))
            self.last_attempt = window
            if last_success and last_success >= window:
                return
            try:
                response = await self.client.get(FEED_URL, timeout=7, headers=NEWS_HEADERS)
                response.raise_for_status()
                if len(response.content) > 2_000_000:
                    raise ValueError("Unexpected RSS size")
                items = parse_feed(response.content, now)
                if not items:
                    raise ValueError("Moscow RSS yielded no items")
            except (httpx.HTTPError, ParseError, DefusedXmlException, ValueError):
                self.stale = True
                return
            async with self.sessions.begin() as db:
                stmt = insert(NewsArticle).values(items)
                await db.execute(stmt.on_conflict_do_update(
                    index_elements=["url"],
                    set_={field: getattr(stmt.excluded, field) for field in (
                        "title", "description", "published_at", "retrieved_at"
                    )},
                ))
            self.stale = False

    async def with_article_text(self, article: dict) -> dict:
        url = article["url"]
        parsed = urlparse(url)
        if (parsed.scheme != "https" or parsed.netloc not in NEWS_HOSTS
                or not re.fullmatch(r"/(?:news/item|mayor/themes)/\d+/?", parsed.path)):
            return article
        cached = self.article_cache.get(url)
        if cached and cached[0] > monotonic():
            self.article_cache.move_to_end(url)
            return {**article, "article_text": cached[1]} if cached[1] else article

        text = await self.fetch_article(url)
        self.article_cache[url] = (monotonic() + (43200 if text else 90), text)
        self.article_cache.move_to_end(url)
        if len(self.article_cache) > 48:
            self.article_cache.popitem(last=False)
        return {**article, "article_text": text} if text else article

    async def fetch_article(self, url: str) -> str | None:
        try:
            async with asyncio.timeout(6):
                async with self.client.stream("GET", url, headers=NEWS_HEADERS, follow_redirects=False) as response:
                    response.raise_for_status()
                    if "text/html" not in response.headers.get("content-type", "").lower():
                        return None
                    body = bytearray()
                    async for chunk in response.aiter_bytes():
                        body.extend(chunk)
                        if len(body) > ARTICLE_LIMIT:
                            return None
                    parser = ArticleText()
                    parser.feed(body.decode("utf-8", errors="replace"))
                    parser.close()
                    return parser.text() or None
        except (httpx.HTTPError, TimeoutError, ValueError):
            return None

    async def run(self) -> None:
        while True:
            try:
                await self.refresh()
            except Exception:
                logger.exception("Moscow news refresh failed")
            now = utcnow()
            next_window = refresh_window(now) + timedelta(hours=12)
            await asyncio.sleep((next_window - now).total_seconds())

    async def latest(self) -> dict:
        await self.refresh()
        async with self.sessions() as db:
            records = (await db.scalars(fresh_articles(utcnow()).limit(16))).all()
            return {"articles": [record.view() for record in records], "stale": self.stale}

    async def unseen(self, db: AsyncSession, session_id: UUID, now: datetime) -> dict | None:
        shown = select(Turn.id).where(
            Turn.conversation_id == session_id, Turn.status == "complete",
            or_(Turn.news["id"].astext == NewsArticle.id, Turn.news["url"].astext == NewsArticle.url,
                func.lower(Turn.news["title"].astext) == func.lower(NewsArticle.title)),
        ).exists()
        record = await db.scalar(fresh_articles(now).where(~shown).limit(1))
        return record.view() if record else None
