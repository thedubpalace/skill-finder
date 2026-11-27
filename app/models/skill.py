from sqlalchemy import Column, Integer, String, Text, DateTime, Float, Index, ForeignKey, UniqueConstraint
from sqlalchemy.sql import func
from app.database import Base


class Skill(Base):
    __tablename__ = "skills"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(255), nullable=False, index=True)
    description = Column(Text, default="")
    source = Column(String(64), nullable=False)          # "github" | "marketplace" | "web"
    source_url = Column(String(512), default="")
    category = Column(String(128), default="")
    tags = Column(Text, default="")                      # comma-separated
    platform = Column(Text, default="")                  # comma-separated: "claude-code", "gemini", "cursor", "codex"
    embedding_id = Column(Integer, nullable=True)        # row index in FAISS index
    stars = Column(Integer, default=0)
    forks = Column(Integer, default=0)
    likes = Column(Integer, default=0)                   # likes / reactions / upvotes / points
    views = Column(Integer, default=0)                   # views / downloads / installs
    comments = Column(Integer, default=0)                # comments / discussions
    last_pushed = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    __table_args__ = (Index("ix_skills_source", "source"),)


class UserInterest(Base):
    __tablename__ = "user_interests"

    id = Column(Integer, primary_key=True, index=True)
    query = Column(Text, nullable=False)                 # raw query the user typed
    top_skill_ids = Column(Text, default="")             # comma-separated skill IDs returned
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class DailyPick(Base):
    __tablename__ = "daily_picks"

    id = Column(Integer, primary_key=True, index=True)
    pick_date = Column(String(10), nullable=False, index=True)   # YYYY-MM-DD (local date)
    skill_id = Column(Integer, ForeignKey("skills.id", ondelete="CASCADE"), nullable=False)
    rank = Column(Integer, nullable=False)
    highlight_reason = Column(String(255), default="")
    daily_score = Column(Float, default=0.0)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint("pick_date", "skill_id", name="uq_daily_picks_date_skill"),
    )
