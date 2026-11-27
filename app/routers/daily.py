"""Daily interesting skills endpoints."""
from __future__ import annotations

from datetime import datetime
from fastapi import APIRouter, BackgroundTasks, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import get_db
from app.services import crawl_progress as cp
from app.services.daily import generate_daily_picks, get_daily_payload, today_str
from app.services.scheduler import run_daily_job, scheduler_info

router = APIRouter(prefix="/api", tags=["daily"])


@router.get("/daily")
async def get_daily_skills(
    date: str | None = Query(None, description="วันที่ในรูปแบบ YYYY-MM-DD (ค่าเริ่มต้นคือวันนี้)"),
    limit: int = Query(default=8, ge=1, le=24),
    db: AsyncSession = Depends(get_db),
):
    """คืนรายการ skill ที่น่าสนใจประจำวัน (สร้างอัตโนมัติหากวันนี้ยังไม่มี)."""
    payload = await get_daily_payload(db, pick_date=date, limit=limit)
    payload["scheduler"] = scheduler_info()
    return payload


@router.post("/daily/refresh")
async def refresh_daily_skills(
    background_tasks: BackgroundTasks,
    crawl: bool = Query(False, description="ให้ดึงข้อมูลจากแหล่งภายนอกก่อนรีเฟรชหรือไม่"),
    limit: int = Query(default=8, ge=1, le=24),
    db: AsyncSession = Depends(get_db),
):
    """สุ่ม/คัดสรรชุด skill ประจำวันใหม่ หรือสั่ง crawl ข้อมูลล่าสุดในพื้นหลัง."""
    if crawl:
        if cp.is_running():
            return {"status": "crawl_already_running", "scheduler": scheduler_info()}
        background_tasks.add_task(run_daily_job, True)
        return {"status": "sync_started", "scheduler": scheduler_info()}

    await generate_daily_picks(
        db,
        pick_date=today_str(),
        limit=limit or settings.daily_pick_count,
        replace=True,
        salt=datetime.now().isoformat(),
    )
    payload = await get_daily_payload(db, pick_date=today_str(), limit=limit)
    payload["scheduler"] = scheduler_info()
    return payload
