"""Admin endpoints — trigger crawl, rebuild index, source status."""
from __future__ import annotations
from fastapi import APIRouter, BackgroundTasks, Depends
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func
from app.database import get_db
from app.models.skill import Skill
from app.services import crawl_progress as cp

router = APIRouter(prefix="/admin", tags=["admin"])

# ── source registry ───────────────────────────────────────────────────────────
# count_by "source" → WHERE source = count_val
# count_by "tags"   → WHERE tags CONTAINS count_val

SOURCES: list[dict] = [
    {"key": "github",            "crawler": "github",      "name": "GitHub",               "url": "https://github.com",                               "count_by": "source", "count_val": "github"},
    {"key": "marketplace",       "crawler": "marketplace", "name": "Marketplace",          "url": "https://mcp.so",                                   "count_by": "source", "count_val": "marketplace"},
    {"key": "hn",                "crawler": "hn",          "name": "Hacker News",          "url": "https://news.ycombinator.com",                     "count_by": "source", "count_val": "hn"},
    {"key": "npm",               "crawler": "npm",         "name": "npm",                  "url": "https://npmjs.com",                                "count_by": "source", "count_val": "npm"},
    {"key": "pypi",              "crawler": "pypi",        "name": "PyPI",                 "url": "https://pypi.org",                                 "count_by": "source", "count_val": "pypi"},
    {"key": "reddit",            "crawler": "reddit",      "name": "Reddit",               "url": "https://reddit.com",                               "count_by": "source", "count_val": "reddit"},
    {"key": "youtube",           "crawler": "youtube",     "name": "YouTube",              "url": "https://youtube.com",                              "count_by": "source", "count_val": "youtube"},
    {"key": "devto",             "crawler": "social",      "name": "Dev.to",               "url": "https://dev.to",                                   "count_by": "source", "count_val": "devto"},
    {"key": "bluesky",           "crawler": "social",      "name": "Bluesky",              "url": "https://bsky.app",                                 "count_by": "source", "count_val": "bluesky"},
    {"key": "twitter",           "crawler": "social",      "name": "Twitter / X",          "url": "https://twitter.com",                              "count_by": "source", "count_val": "twitter"},
    {"key": "producthunt",       "crawler": "social",      "name": "Product Hunt",         "url": "https://producthunt.com",                          "count_by": "source", "count_val": "producthunt"},
    {"key": "skillsllm",         "crawler": "skillsllm",   "name": "SkillsLLM",            "url": "https://skillsllm.com",                            "count_by": "source", "count_val": "skillsllm"},
    {"key": "skillsdirectory",   "crawler": "extras",      "name": "skillsdirectory.com",  "url": "https://www.skillsdirectory.com",                  "count_by": "tags",   "count_val": "skillsdirectory"},
    {"key": "officialskills",    "crawler": "extras",      "name": "officialskills.sh",    "url": "https://officialskills.sh",                        "count_by": "tags",   "count_val": "officialskills"},
    {"key": "volt_awesome",      "crawler": "extras",      "name": "VoltAgent/awesome",    "url": "https://github.com/VoltAgent/awesome-agent-skills", "count_by": "tags",   "count_val": "awesome-agent-skills"},
    {"key": "agentskillshub",    "crawler": "web_skills",  "name": "agentskillshub.dev",   "url": "https://agentskillshub.dev",                       "count_by": "tags",   "count_val": "agentskillshub"},
    {"key": "ai_sdk",            "crawler": "web_skills",  "name": "ai-sdk.dev/tools",     "url": "https://ai-sdk.dev/resources/tools",               "count_by": "tags",   "count_val": "ai-sdk"},
    {"key": "aiagentsdirectory", "crawler": "web_skills",  "name": "aiagentsdirectory.com","url": "https://aiagentsdirectory.com",                    "count_by": "tags",   "count_val": "aiagentsdirectory"},
]


async def _count_source(db: AsyncSession, s: dict) -> int:
    if s["count_by"] == "source":
        return await db.scalar(
            select(func.count(Skill.id)).where(Skill.source == s["count_val"])
        ) or 0
    return await db.scalar(
        select(func.count(Skill.id)).where(Skill.tags.contains(s["count_val"]))
    ) or 0


# ── endpoints ─────────────────────────────────────────────────────────────────

@router.get("/sources")
async def list_sources(db: AsyncSession = Depends(get_db)):
    """Return all sources with current DB skill counts and crawl statuses."""
    statuses = cp.all_statuses()
    items = []
    for s in SOURCES:
        crawler_st = statuses.get(s["crawler"], {})
        items.append({
            "key":         s["key"],
            "crawler":     s["crawler"],
            "name":        s["name"],
            "url":         s["url"],
            "skill_count": await _count_source(db, s),
            "status":      crawler_st.get("status", "idle"),
            "error":       crawler_st.get("error", ""),
        })
    return {"sources": items, "crawl_running": cp.is_running()}


@router.get("/crawl-status")
async def crawl_status(db: AsyncSession = Depends(get_db)):
    """Lightweight poll — returns progress + counts only for finished crawlers."""
    statuses = cp.all_statuses()
    items = []
    for s in SOURCES:
        crawler_st = statuses.get(s["crawler"], {})
        status = crawler_st.get("status", "idle")
        # Use count_after if available (more accurate), else query DB if done
        if status == "done" and crawler_st.get("count_after", 0) > 0:
            count = crawler_st.get("count_after", 0)
        else:
            count = await _count_source(db, s) if status == "done" else 0
        items.append({
            "key":           s["key"],
            "skill_count":   count,
            "count_added":   max(0, crawler_st.get("count_added", 0)),
            "count_before":  crawler_st.get("count_before", 0),
            "status":        status,
            "error":         crawler_st.get("error", ""),
        })
    return {
        "sources": items,
        "crawl_running": cp.is_running(),
        "total_added": cp.total_added(),
    }


@router.post("/crawl")
async def trigger_crawl(background_tasks: BackgroundTasks, db: AsyncSession = Depends(get_db)):
    """Start a sequential background crawl of all sources."""
    if cp.is_running():
        return {"status": "already running"}
    total_before = await db.scalar(select(func.count(Skill.id))) or 0
    cp.reset(total_before)
    background_tasks.add_task(_run_all_crawls)
    return {"status": "crawl started"}


@router.post("/rebuild-index")
async def rebuild_index(db: AsyncSession = Depends(get_db)):
    """Rebuild FAISS index from current DB contents."""
    from app.services.index import build_index
    result = await db.execute(select(Skill))
    skills = result.scalars().all()
    ids   = [s.id for s in skills]
    texts = [f"{s.name} {s.description} {s.tags}" for s in skills]
    build_index(ids, texts)
    return {"status": "index rebuilt", "skill_count": len(ids)}


# ── sequential crawl runner ───────────────────────────────────────────────────

async def _run_all_crawls():
    import asyncio
    from app.database import AsyncSessionLocal
    from crawler.github_crawler import crawl_github
    from crawler.marketplace_crawler import crawl_marketplace
    from crawler.hn_crawler import crawl_hn
    from crawler.npm_crawler import crawl_npm
    from crawler.pypi_crawler import crawl_pypi
    from crawler.reddit_crawler import crawl_reddit
    from crawler.youtube_crawler import crawl_youtube
    from crawler.social_crawler import crawl_social
    from crawler.extras_crawler import crawl_extras
    from crawler.skillsllm_crawler import crawl_skillsllm
    from crawler.web_skills_crawler import crawl_web_skills

    CRAWLER_TIMEOUT = 300  # 5 min cap per crawler

    async def _run(key: str, fn):
        cp.mark_running(key)
        print(f"[crawl] starting {key}…")
        try:
            async with AsyncSessionLocal() as db:
                await asyncio.wait_for(fn(db), timeout=CRAWLER_TIMEOUT)
                # Count skills after crawl
                count = await db.scalar(select(func.count(Skill.id))) or 0
                cp.set_count_after(key, count)
            cp.mark_done(key)
            print(f"[crawl] {key} done")
        except asyncio.TimeoutError:
            cp.mark_error(key, f"timeout after {CRAWLER_TIMEOUT}s")
            print(f"[crawl] {key} timed out")
        except Exception as e:
            cp.mark_error(key, str(e))
            print(f"[crawl] {key} error: {e}")

    await _run("github",      crawl_github)
    await _run("marketplace", crawl_marketplace)
    await _run("hn",          crawl_hn)
    await _run("npm",         crawl_npm)
    await _run("pypi",        crawl_pypi)
    await _run("reddit",      crawl_reddit)
    await _run("youtube",     crawl_youtube)
    await _run("social",      crawl_social)
    await _run("skillsllm",   crawl_skillsllm)
    await _run("extras",      crawl_extras)
    await _run("web_skills",  crawl_web_skills)
    cp.finish()
    print("[crawl] all done")
