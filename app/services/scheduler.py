"""
Daily background scheduler using APScheduler.

Runs once per day at the configured local time (default 08:00):
  1. Optionally triggers a background crawl of skill sources and rebuilds the FAISS index.
  2. Generates fresh daily interesting skill picks for the new day.
"""
from __future__ import annotations

from datetime import datetime
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from sqlalchemy import select

from app.config import settings
from app.database import AsyncSessionLocal
from app.models.skill import Skill
from app.services import crawl_progress as cp
from app.services.daily import generate_daily_picks, today_str

_scheduler: AsyncIOScheduler | None = None
_last_run_at: str | None = None
_last_run_status: str = "idle"


async def run_daily_job(crawl_first: bool | None = None):
    """Daily task: optionally crawl + rebuild index, then pick today's interesting skills."""
    global _last_run_at, _last_run_status
    should_crawl = settings.daily_auto_crawl if crawl_first is None else crawl_first
    _last_run_status = "running"
    print(f"[daily-scheduler] running daily job for {today_str()} (crawl={should_crawl})")

    try:
        if should_crawl and not cp.is_running():
            from app.routers.admin import _run_all_crawls
            from app.services.index import build_index

            async with AsyncSessionLocal() as db:
                total_before = len((await db.execute(select(Skill.id))).scalars().all())
            cp.reset(total_before)
            await _run_all_crawls()

            # Rebuild FAISS index with any newly crawled skills
            async with AsyncSessionLocal() as db:
                skills = (await db.execute(select(Skill))).scalars().all()
                if skills:
                    ids = [s.id for s in skills]
                    texts = [f"{s.name} {s.description} {s.tags}" for s in skills]
                    build_index(ids, texts)

        async with AsyncSessionLocal() as db:
            picks = await generate_daily_picks(
                db,
                pick_date=today_str(),
                limit=settings.daily_pick_count,
                replace=True,
                salt=datetime.now().isoformat(),
            )
            print(f"[daily-scheduler] generated {len(picks)} daily picks for {today_str()}")

        _last_run_at = datetime.now().isoformat(timespec="seconds")
        _last_run_status = "done"
    except Exception as exc:
        _last_run_status = f"error: {exc}"
        print(f"[daily-scheduler] error: {exc}")


def start_scheduler():
    global _scheduler
    if _scheduler is not None and _scheduler.running:
        return
    _scheduler = AsyncIOScheduler()
    _scheduler.add_job(
        run_daily_job,
        CronTrigger(
            hour=settings.daily_schedule_hour,
            minute=settings.daily_schedule_minute,
        ),
        id="daily_skill_refresh",
        replace_existing=True,
        coalesce=True,
        misfire_grace_time=3600,
    )
    _scheduler.start()
    print(
        f"[daily-scheduler] scheduled daily refresh at "
        f"{settings.daily_schedule_hour:02d}:{settings.daily_schedule_minute:02d}"
    )


def stop_scheduler():
    global _scheduler
    if _scheduler is not None and _scheduler.running:
        _scheduler.shutdown(wait=False)
        _scheduler = None


def scheduler_info() -> dict:
    next_run = None
    if _scheduler is not None and _scheduler.running:
        job = _scheduler.get_job("daily_skill_refresh")
        if job and job.next_run_time:
            next_run = job.next_run_time.isoformat()
    return {
        "enabled": _scheduler is not None and _scheduler.running,
        "schedule_time": f"{settings.daily_schedule_hour:02d}:{settings.daily_schedule_minute:02d}",
        "auto_crawl": settings.daily_auto_crawl,
        "next_run": next_run,
        "last_run_at": _last_run_at,
        "last_run_status": _last_run_status,
    }
