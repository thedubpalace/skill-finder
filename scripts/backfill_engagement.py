"""
Backfill real engagement metrics (stars, forks, likes/upvotes/points, views, comments)
for existing skills in data/skills.db.

Run with: .venv/Scripts/python.exe scripts/backfill_engagement.py
"""
from __future__ import annotations

import asyncio
import re
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).parent.parent))

import httpx
from sqlalchemy import delete, select

from app.config import settings
from app.database import AsyncSessionLocal, init_db
from app.models.skill import DailyPick, Skill
from crawler.hn_crawler import crawl_hn
from crawler.social_crawler import _crawl_devto, _crawl_producthunt
from crawler.youtube_crawler import _fetch_video_stats

_YT_ID_RE = re.compile(r"(?:v=|youtu\.be/)([A-Za-z0-9_-]{11})")


def _github_repo_key(url: str) -> str | None:
    try:
        parsed = urlparse(url)
        if parsed.netloc.lower() in ("github.com", "www.github.com", "raw.githubusercontent.com"):
            parts = [p for p in parsed.path.split("/") if p]
            if len(parts) >= 2:
                return f"{parts[0].lower()}/{parts[1].lower()}"
    except Exception:
        pass
    return None


async def backfill_github_from_siblings(db) -> int:
    """Propagate known stars/forks/last_pushed across rows belonging to the same GitHub repo."""
    rows = (await db.execute(select(Skill))).scalars().all()
    repo_best: dict[str, tuple[int, int, object]] = {}
    for s in rows:
        rk = _github_repo_key(s.source_url or "")
        if not rk:
            continue
        cur = repo_best.get(rk)
        if cur is None or (s.stars or 0) > cur[0]:
            repo_best[rk] = (s.stars or 0, s.forks or 0, s.last_pushed)

    updated = 0
    for s in rows:
        if (s.stars or 0) > 0:
            continue
        rk = _github_repo_key(s.source_url or "")
        if not rk or rk not in repo_best:
            continue
        st, fk, lp = repo_best[rk]
        if st > 0:
            s.stars = st
            if fk > 0 and not (s.forks or 0):
                s.forks = fk
            if lp and not s.last_pushed:
                s.last_pushed = lp
            updated += 1
    if updated:
        await db.commit()
    return updated


async def backfill_youtube(client: httpx.AsyncClient, db) -> int:
    key = settings.youtube_api_key
    if not key:
        print("[backfill/youtube] no YOUTUBE_API_KEY — skipped")
        return 0
    rows = (await db.execute(select(Skill).where(Skill.source == "youtube"))).scalars().all()
    id_to_rows: dict[str, list[Skill]] = {}
    for s in rows:
        m = _YT_ID_RE.search(s.source_url or "")
        if m:
            id_to_rows.setdefault(m.group(1), []).append(s)

    vids = list(id_to_rows.keys())
    if not vids:
        return 0
    stats = await _fetch_video_stats(client, vids, key)
    updated = 0
    for vid, (views, likes, comments) in stats.items():
        for s in id_to_rows.get(vid, []):
            s.views = max(s.views or 0, views)
            s.likes = max(s.likes or 0, likes)
            s.comments = max(s.comments or 0, comments)
            updated += 1
    await db.commit()
    return updated


async def backfill_devto_by_url(client: httpx.AsyncClient, db) -> int:
    """Refresh Dev.to engagement via public tag listings + top articles."""
    await _crawl_devto(client, db)
    # Also fetch top articles across tags for broader coverage of existing rows
    updated = 0
    rows = (
        await db.execute(select(Skill).where(Skill.source == "devto", Skill.likes == 0))
    ).scalars().all()
    url_map = {(s.source_url or "").rstrip("/"): s for s in rows}
    if not url_map:
        return 0

    for tag in ("claudecode", "claude-code", "aiagents", "mcp", "llmtools", "ai", "claude"):
        for page in (1, 2):
            try:
                resp = await client.get(
                    "https://dev.to/api/articles",
                    params={"tag": tag, "per_page": 100, "page": page, "top": 365},
                    headers={"User-Agent": "skill-finder/1.0"},
                    timeout=15.0,
                )
                if resp.status_code != 200:
                    continue
                for a in resp.json():
                    u = (a.get("url") or "").rstrip("/")
                    row = url_map.get(u)
                    if row:
                        row.likes = max(
                            row.likes or 0,
                            int(a.get("public_reactions_count") or a.get("positive_reactions_count") or 0),
                        )
                        row.comments = max(row.comments or 0, int(a.get("comments_count") or 0))
                        updated += 1
            except Exception:
                continue
        await asyncio.sleep(0.3)
    await db.commit()
    return updated


async def main():
    await init_db()
    async with AsyncSessionLocal() as db:
        gh_n = await backfill_github_from_siblings(db)
        print(f"[backfill] GitHub sibling propagation: {gh_n} rows updated")

        async with httpx.AsyncClient(follow_redirects=True) as client:
            yt_n = await backfill_youtube(client, db)
            print(f"[backfill] YouTube stats: {yt_n} rows updated")

            print("[backfill] Hacker News points & comments...")
            await crawl_hn(db)

            print("[backfill] Dev.to reactions & comments...")
            dt_n = await backfill_devto_by_url(client, db)
            print(f"[backfill] Dev.to extra matches: {dt_n}")

            print("[backfill] Product Hunt votes & comments...")
            await _crawl_producthunt(client, db)

        # Clear today's daily_picks so they regenerate with the new real engagement data
        await db.execute(delete(DailyPick))
        await db.commit()
        print("[backfill] Cleared daily_picks cache for fresh regeneration")

        # Print summary
        rows = (await db.execute(select(Skill))).scalars().all()
        by_src: dict[str, list[int]] = {}
        for s in rows:
            st = by_src.setdefault(s.source, [0, 0, 0, 0])  # total, has_stars, has_likes, has_views
            st[0] += 1
            if (s.stars or 0) > 0:
                st[1] += 1
            if (s.likes or 0) > 0:
                st[2] += 1
            if (s.views or 0) > 0:
                st[3] += 1
        print("--- Engagement coverage after backfill ---")
        for src, (tot, hs, hl, hv) in sorted(by_src.items(), key=lambda kv: -kv[1][0]):
            print(f"  {src:14s} total={tot:4d} | stars>0: {hs:4d} | likes>0: {hl:4d} | views>0: {hv:4d}")


if __name__ == "__main__":
    asyncio.run(main())
