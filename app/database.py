from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession
from sqlalchemy.orm import sessionmaker, declarative_base
from sqlalchemy import text
from app.config import settings

DATABASE_URL = f"sqlite+aiosqlite:///{settings.db_path}"

engine = create_async_engine(DATABASE_URL, echo=False)
AsyncSessionLocal = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
Base = declarative_base()


async def get_db():
    async with AsyncSessionLocal() as session:
        yield session


async def init_db():
    # Ensure all ORM models are registered on Base.metadata before create_all
    import app.models.skill  # noqa: F401

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    # Add platform column if not exists (SQLite ALTER TABLE)
    async with engine.begin() as conn:
        try:
            await conn.execute(text("ALTER TABLE skills ADD COLUMN platform TEXT DEFAULT ''"))
        except Exception:
            pass  # column already exists

    # Add popularity / freshness / engagement columns if not exists
    async with engine.begin() as conn:
        for col_def in [
            "stars INTEGER DEFAULT 0",
            "forks INTEGER DEFAULT 0",
            "likes INTEGER DEFAULT 0",
            "views INTEGER DEFAULT 0",
            "comments INTEGER DEFAULT 0",
            "last_pushed TIMESTAMP",
        ]:
            try:
                await conn.execute(text(f"ALTER TABLE skills ADD COLUMN {col_def}"))
            except Exception:
                pass  # column already exists
