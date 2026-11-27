import asyncio
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.config import settings
from app.database import AsyncSessionLocal, init_db
from app.routers import admin, daily, recommendations, search
from app.services.daily import generate_daily_picks
from app.services.embeddings import _load_model, is_model_ready
from app.services.index import load_index
from app.services.scheduler import scheduler_info, start_scheduler, stop_scheduler


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup
    Path(settings.db_path).parent.mkdir(parents=True, exist_ok=True)
    await init_db()
    load_index()
    # Ensure today's daily interesting skills are ready immediately on startup
    async with AsyncSessionLocal() as db:
        await generate_daily_picks(db, limit=settings.daily_pick_count)
    # Start daily background scheduler (auto-crawl + daily pick refresh)
    start_scheduler()
    # Pre-load embedding model in the background so startup is fast and resilient
    async def _preload_embeddings():
        try:
            await asyncio.to_thread(_load_model)
            print("[startup] embedding model ready")
        except Exception as exc:
            print(f"[startup] embedding model preload skipped: {exc}")

    preload_task = asyncio.create_task(_preload_embeddings())
    yield
    # Shutdown
    preload_task.cancel()
    stop_scheduler()


app = FastAPI(title="skill-finder", version="0.2.0", lifespan=lifespan)

app.include_router(search.router)
app.include_router(recommendations.router)
app.include_router(daily.router)
app.include_router(admin.router)

# Serve frontend
frontend_dir = Path(__file__).parent / "frontend"
if frontend_dir.exists():
    app.mount("/static", StaticFiles(directory=str(frontend_dir)), name="static")

    @app.get("/")
    async def index():
        return FileResponse(str(frontend_dir / "index.html"))


@app.get("/health")
async def health():
    return {
        "status": "ok",
        "embedding_ready": is_model_ready(),
        "daily_scheduler": scheduler_info(),
    }


if __name__ == "__main__":
    display_host = "127.0.0.1" if settings.host == "0.0.0.0" else settings.host
    print(f"Starting skill-finder at http://{display_host}:{settings.port}")
    uvicorn.run(
        "main:app",
        host=settings.host,
        port=settings.port,
        proxy_headers=True,
        forwarded_allow_ips="*",
        reload=False,
    )
