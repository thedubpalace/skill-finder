"""
YouTube crawler — searches the YouTube Data API v3 for agent skill tutorials.

Requires YOUTUBE_API_KEY env var. If absent, logs a warning and skips (no crash).
API: https://www.googleapis.com/youtube/v3/search
Rate limit: tenacity retry + exponential back-off; 1s sleep between keywords.
"""
from __future__ import annotations
import asyncio
import os
import httpx
from tenacity import retry, wait_exponential, stop_after_attempt, retry_if_exception_type
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from app.config import settings
from app.models.skill import Skill

YOUTUBE_API = "https://www.googleapis.com/youtube/v3/search"
YOUTUBE_VIDEOS_API = "https://www.googleapis.com/youtube/v3/videos"

KEYWORDS = [
    "claude code skill tutorial",
    "claude code agent plugin",
    "MCP server build tutorial",
    "claude code slash command",
    "AI agent skill build",
    "LLM tool plugin tutorial",
]


def _api_key() -> str:
    return getattr(settings, "youtube_api_key", "") or os.getenv("YOUTUBE_API_KEY", "")


@retry(
    retry=retry_if_exception_type(httpx.HTTPStatusError),
    wait=wait_exponential(multiplier=1, min=4, max=60),
    stop=stop_after_attempt(5),
)
async def _search_keyword(
    client: httpx.AsyncClient, keyword: str, key: str, max_results: int = 20
) -> list[dict]:
    resp = await client.get(
        YOUTUBE_API,
        params={
            "part": "snippet",
            "q": keyword,
            "type": "video",
            "order": "relevance",
            "maxResults": max_results,
            "key": key,
        },
        headers={"User-Agent": "skill-finder/1.0"},
        timeout=15.0,
    )
    resp.raise_for_status()
    return resp.json().get("items", [])


async def _fetch_video_stats(
    client: httpx.AsyncClient, video_ids: list[str], key: str
) -> dict[str, tuple[int, int, int]]:
    """Return {video_id: (views, likes, comments)} using batched videos.list calls."""
    stats_map: dict[str, tuple[int, int, int]] = {}
    for start in range(0, len(video_ids), 50):
        batch = video_ids[start:start + 50]
        if not batch:
            continue
        try:
            resp = await client.get(
                YOUTUBE_VIDEOS_API,
                params={"part": "statistics", "id": ",".join(batch), "key": key},
                headers={"User-Agent": "skill-finder/1.0"},
                timeout=15.0,
            )
            resp.raise_for_status()
            for v in resp.json().get("items", []):
                vid = v.get("id")
                st = v.get("statistics") or {}
                if vid:
                    stats_map[vid] = (
                        int(st.get("viewCount") or 0),
                        int(st.get("likeCount") or 0),
                        int(st.get("commentCount") or 0),
                    )
        except Exception as e:
            print(f"[youtube_crawler] stats batch error: {e}")
    return stats_map


async def crawl_youtube(db: AsyncSession):
    """Search YouTube for agent skill tutorials and upsert into DB."""
    key = _api_key()
    if not key:
        print("[youtube_crawler] YOUTUBE_API_KEY not set — skipping YouTube crawl")
        return

    async with httpx.AsyncClient() as client:
        for i, keyword in enumerate(KEYWORDS):
            if i > 0:
                await asyncio.sleep(1)
            try:
                items = await _search_keyword(client, keyword, key)
            except Exception as e:
                print(f"[youtube_crawler] keyword={keyword!r} error: {e}")
                continue

            vids = [
                (item.get("id") or {}).get("videoId")
                for item in items
                if (item.get("id") or {}).get("videoId")
            ]
            stats_map = await _fetch_video_stats(client, vids, key) if vids else {}

            for item in items:
                video_id = (item.get("id") or {}).get("videoId")
                snippet = item.get("snippet") or {}
                if not video_id:
                    continue

                views, likes, comments = stats_map.get(video_id, (0, 0, 0))
                url = f"https://youtube.com/watch?v={video_id}"
                existing = await db.execute(select(Skill).where(Skill.source_url == url))
                row = existing.scalar_one_or_none()
                if row:
                    row.views = max(row.views or 0, views)
                    row.likes = max(row.likes or 0, likes)
                    row.comments = max(row.comments or 0, comments)
                    continue

                title = snippet.get("title") or ""
                description = (snippet.get("description") or "")[:300]
                channel = snippet.get("channelTitle") or "youtube"

                db.add(Skill(
                    name=title[:100],
                    description=description or title,
                    source="youtube",
                    source_url=url,
                    category=channel,
                    tags=f"youtube,{channel},social",
                    views=views,
                    likes=likes,
                    comments=comments,
                ))

            await db.commit()
    print("[youtube_crawler] done")
