import asyncio
import hashlib
import re
import time
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html import unescape
from urllib.parse import urlparse

import httpx
from defusedxml.ElementTree import fromstring
from defusedxml.common import DefusedXmlException
from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import async_sessionmaker
from xml.etree.ElementTree import ParseError

from .database import NewsArticle
from .domain import utcnow

FEED_URL = "https://www.mos.ru/rss"
SOURCE = "Портал Москвы"
REFRESH_SECONDS = 600
NEWS_PATHS = ("/news/item/", "/mayor/themes/")
NEWS_HOSTS = ("www.mos.ru", "mos.ru")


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


class NewsService:
    def __init__(self, client: httpx.AsyncClient, sessions: async_sessionmaker):
        self.client = client
        self.sessions = sessions
        self.lock = asyncio.Lock()
        self.last_attempt = -REFRESH_SECONDS
        self.stale = False

    async def refresh(self) -> None:
        async with self.lock:
            if time.monotonic() - self.last_attempt < (60 if self.stale else REFRESH_SECONDS):
                return
            self.last_attempt = time.monotonic()
            try:
                response = await self.client.get(FEED_URL, timeout=7, headers={"User-Agent": "Kaeri/0.1 (Moscow news reader)"})
                response.raise_for_status()
                if len(response.content) > 2_000_000:
                    raise ValueError("Unexpected RSS size")
                items = parse_feed(response.content, utcnow())
                if not items:
                    raise ValueError("Moscow RSS yielded no items")
            except (httpx.HTTPError, ParseError, DefusedXmlException, ValueError):
                self.stale = True
                return
            async with self.sessions.begin() as db:
                stmt = insert(NewsArticle).values(items)
                await db.execute(stmt.on_conflict_do_update(
                    index_elements=["id"],
                    set_={field: getattr(stmt.excluded, field) for field in (
                        "title", "description", "published_at", "retrieved_at"
                    )},
                ))
            self.stale = False

    async def latest(self) -> dict:
        await self.refresh()
        async with self.sessions() as db:
            records = (await db.scalars(
                select(NewsArticle).where(
                    or_(*(NewsArticle.url.startswith(f"https://{host}{path}")
                          for host in NEWS_HOSTS for path in NEWS_PATHS)),
                    NewsArticle.published_at <= utcnow() + timedelta(minutes=10),
                ).order_by(NewsArticle.published_at.desc()).limit(16)
            )).all()
            return {"articles": [record.view() for record in records], "stale": self.stale}
