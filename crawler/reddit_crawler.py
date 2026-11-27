"""
Reddit crawler — fetches hot posts from AI/Claude subreddits.

Uses official Reddit OAuth2 (`oauth.reddit.com`) when REDDIT_CLIENT_ID and
REDDIT_CLIENT_SECRET are set in .env (free "script" app at https://www.reddit.com/prefs/apps).
Falls back to public JSON API if unset (may receive 403/429 from Reddit for anonymous clients).
"""
from __future__ import annotations

import asyncio
import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.skill import Skill

SUBREDDITS = ["ClaudeCode", "ClaudeAI", "mcp"]
KEYWORDS = ["skill", "plugin", "agent", "tool", "extension", "slash command", "mcp", "workflow", "hook"]
REDDIT_UA = "python:skill-finder:1.0 (catalog aggregator)"


async def _get_oauth_token(client: httpx.AsyncClient) -> str | None:
    cid = getattr(settings, "reddit_client_id", "") or ""
    csec = getattr(settings, "reddit_client_secret", "") or ""
    if not cid or not csec:
        return None
    resp = await client.post(
        "https://www.reddit.com/api/v1/access_token",
        auth=(cid, csec),
        data={"grant_type": "client_credentials"},
        headers={"User-Agent": REDDIT_UA},
        timeout=15.0,
    )
    resp.raise_for_status()
    return resp.json().get("access_token")


async def _fetch_subreddit(
    client: httpx.AsyncClient, subreddit: str, token: str | None, limit: int = 30
) -> list[dict]:
    if token:
        url = f"https://oauth.reddit.com/r/{subreddit}/hot"
        headers = {"Authorization": f"Bearer {token}", "User-Agent": REDDIT_UA}
    else:
        url = f"https://www.reddit.com/r/{subreddit}/hot.json"
        headers = {"User-Agent": REDDIT_UA}

    resp = await client.get(url, params={"limit": limit}, headers=headers, timeout=15.0)
    if resp.status_code in (401, 403, 429):
        hint = (
            "Set REDDIT_CLIENT_ID and REDDIT_CLIENT_SECRET in .env (free at https://www.reddit.com/prefs/apps)"
            if not token
            else "Check REDDIT_CLIENT_ID/SECRET credentials"
        )
        raise PermissionError(f"Reddit returned {resp.status_code} ({hint})")
    resp.raise_for_status()
    children = resp.json().get("data", {}).get("children", [])
    return [c.get("data", {}) for c in children]


def _matches_keyword(title: str) -> bool:
    lower = title.lower()
    return any(kw in lower for kw in KEYWORDS)


async def crawl_reddit(db: AsyncSession):
    """Fetch hot posts from AI subreddits and upsert matching ones into DB."""
    async with httpx.AsyncClient(follow_redirects=True) as client:
        token: str | None = None
        try:
            token = await _get_oauth_token(client)
        except Exception as e:
            print(f"[reddit_crawler] OAuth token error: {e}")

        for i, subreddit in enumerate(SUBREDDITS):
            if i > 0:
                await asyncio.sleep(1.5)

            try:
                posts = await _fetch_subreddit(client, subreddit, token)
            except PermissionError as e:
                print(f"[reddit_crawler] {e} — skipping remaining subreddits")
                return
            except Exception as e:
                print(f"[reddit_crawler] subreddit={subreddit!r} error: {e}")
                continue

            for post in posts:
                title = (post.get("title") or "").strip()
                if not title or not _matches_keyword(title):
                    continue

                permalink = post.get("permalink") or ""
                url = f"https://reddit.com{permalink}" if permalink else (post.get("url") or "")
                if not url:
                    continue

                ups = int(post.get("ups") or post.get("score") or 0)
                num_comments = int(post.get("num_comments") or 0)

                existing = await db.execute(select(Skill).where(Skill.source_url == url))
                row = existing.scalar_one_or_none()
                if row:
                    row.likes = max(row.likes or 0, ups)
                    row.comments = max(row.comments or 0, num_comments)
                    continue

                selftext = (post.get("selftext") or "").strip()
                description = selftext[:350] if selftext else title

                db.add(
                    Skill(
                        name=title[:120],
                        description=description,
                        source="reddit",
                        source_url=url,
                        category=subreddit,
                        tags=f"reddit,{subreddit}",
                        likes=ups,
                        comments=num_comments,
                    )
                )

            await db.commit()
    print("[reddit_crawler] done")
