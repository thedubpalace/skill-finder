"""
Daily interesting skill curation service.

Selects a diverse, high-quality set of interesting skills for each calendar day,
persists them in the `daily_picks` table, avoids repeating skills from the past
7 days, and balances popularity, freshness, source variety, and daily rotation.
"""
from __future__ import annotations

import hashlib
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlparse
from sqlalchemy import delete, distinct, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.skill import DailyPick, Skill
from app.services.scoring import freshness_score, popularity_score

RECENT_EXCLUSION_DAYS = 7


def _repo_family_key(skill: Skill) -> str:
    """Group skills coming from the same GitHub repo so one monorepo cannot dominate a day."""
    url = (skill.source_url or "").strip()
    try:
        parsed = urlparse(url)
        if parsed.netloc.lower() in ("github.com", "www.github.com", "raw.githubusercontent.com"):
            parts = [p for p in parsed.path.split("/") if p]
            if len(parts) >= 2:
                return f"gh:{parts[0].lower()}/{parts[1].lower()}"
    except Exception:
        pass
    return f"id:{skill.id}"


def today_str() -> str:
    return date.today().isoformat()


def _parse_date(date_str: str | None) -> str:
    if not date_str:
        return today_str()
    try:
        return date.fromisoformat(date_str).isoformat()
    except ValueError:
        return today_str()


def _deterministic_jitter(seed_key: str) -> float:
    """Return a deterministic float in [0.0, 1.0) from a string key."""
    digest = hashlib.sha256(seed_key.encode("utf-8")).digest()
    val = int.from_bytes(digest[:4], "big")
    return val / 0x100000000


def _interesting_score(skill: Skill, pick_date: str, salt: str = "") -> float:
    """Compute how interesting a skill is for a given day (0.0 .. 1.0)."""
    stars = skill.stars or 0
    forks = skill.forks or 0
    likes = skill.likes or 0
    views = skill.views or 0
    comments = skill.comments or 0

    pop = popularity_score(stars, forks, likes, views, comments)
    fresh = freshness_score(skill.last_pushed or skill.created_at)

    # Richness: informative description + tags + multi-platform support
    desc_len = len((skill.description or "").strip())
    desc_bonus = min(1.0, desc_len / 140.0)
    tags = [t.strip() for t in (skill.tags or "").split(",") if t.strip()]
    tag_bonus = min(1.0, len(tags) / 5.0)
    platforms = [p.strip() for p in (skill.platform or "").split(",") if p.strip()]
    platform_bonus = min(1.0, len(platforms) / 3.0)
    richness = 0.45 * desc_bonus + 0.30 * tag_bonus + 0.25 * platform_bonus

    has_engagement = any(v > 0 for v in (stars, forks, likes, views, comments))
    # Give sources without engagement data a modest baseline, while rewarding real signals
    if not has_engagement and skill.source != "github":
        pop = max(pop, 0.32)

    jitter = _deterministic_jitter(f"{pick_date}:{salt}:{skill.id}")

    score = (
        0.42 * pop
        + 0.22 * fresh
        + 0.16 * richness
        + 0.20 * jitter
    )
    return round(min(1.0, max(0.0, score)), 4)


def _fmt_compact(n: int) -> str:
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}K"
    return f"{n:,}"


def _highlight_reason(skill: Skill) -> str:
    """Produce a concise, truthful Thai highlight reason from the skill's real attributes."""
    stars = skill.stars or 0
    likes = skill.likes or 0
    views = skill.views or 0
    platforms = [p.strip() for p in (skill.platform or "").split(",") if p.strip()]

    recent_push = False
    if skill.last_pushed:
        lp = skill.last_pushed if skill.last_pushed.tzinfo else skill.last_pushed.replace(tzinfo=timezone.utc)
        recent_push = (datetime.now(timezone.utc) - lp).days <= 30

    if stars >= 10000:
        return f"ยอดนิยมสูง ({_fmt_compact(stars)} ดาว)"
    if recent_push and stars >= 200:
        return f"อัปเดตล่าสุด & มาแรง ({_fmt_compact(stars)} ดาว)"
    if stars >= 1000:
        return f"ดาวเด่น GitHub ({_fmt_compact(stars)} ดาว)"
    if skill.source == "hn" and likes >= 20:
        return f"มาแรงบน Hacker News ({_fmt_compact(likes)} pts)"
    if skill.source == "producthunt" and likes >= 20:
        return f"ยอดโหวตสูง ({_fmt_compact(likes)} โหวต)"
    if skill.source == "devto" and likes >= 10:
        return f"ถูกใจเยอะบน Dev.to ({_fmt_compact(likes)} ไลก์)"
    if skill.source == "youtube" and views >= 1000:
        return f"ยอดชมสูง ({_fmt_compact(views)} วิว)"
    if skill.source == "reddit" and likes >= 10:
        return f"ฮิตบน Reddit ({_fmt_compact(likes)} โหวต)"
    if len(platforms) >= 3:
        return f"รองรับ {len(platforms)} แพลตฟอร์ม"

    source_reasons = {
        "hn": "กำลังถูกพูดถึงบน Hacker News",
        "producthunt": "น่าสนใจจาก Product Hunt",
        "devto": "เครื่องมือแนะนำจาก Dev.to",
        "youtube": "เดโมและแนวทางจาก YouTube",
        "marketplace": "ส่วนเสริมยอดนิยมจาก Marketplace",
        "skillsllm": "คัดสรรจาก SkillsLLM",
        "web_skills": "คัดสรรจากคลัง AI Agent Skills",
        "extras": "คัดสรรจาก Awesome Agent Skills",
        "npm": "แพ็กเกจน่าสนใจบน npm",
        "pypi": "แพ็กเกจ Python น่าสนใจบน PyPI",
        "reddit": "พูดถึงในคอมมูนิตี้ Reddit",
    }
    return source_reasons.get(skill.source, "คัดสรรน่าสนใจประจำวัน")


def _serialize_pick(pick: DailyPick, skill: Skill) -> dict:
    return {
        "id": skill.id,
        "rank": pick.rank,
        "name": skill.name,
        "description": skill.description or "",
        "source": skill.source,
        "source_url": skill.source_url or "",
        "category": skill.category or "",
        "tags": [t.strip() for t in (skill.tags or "").split(",") if t.strip()],
        "platform": skill.platform or "",
        "stars": skill.stars or 0,
        "forks": skill.forks or 0,
        "likes": skill.likes or 0,
        "views": skill.views or 0,
        "comments": skill.comments or 0,
        "last_pushed": skill.last_pushed.isoformat() if skill.last_pushed else None,
        "daily_score": pick.daily_score,
        "rating": pick.daily_score,
        "highlight_reason": pick.highlight_reason or _highlight_reason(skill),
    }


async def _recent_picked_skill_ids(
    db: AsyncSession,
    target_date: str,
    extra_exclude: set[int] | None = None,
) -> set[int]:
    d = date.fromisoformat(target_date)
    start_date = (d - timedelta(days=RECENT_EXCLUSION_DAYS)).isoformat()
    result = await db.execute(
        select(DailyPick.skill_id).where(
            DailyPick.pick_date >= start_date,
            DailyPick.pick_date < target_date,
        )
    )
    excluded = set(result.scalars().all())
    if extra_exclude:
        excluded.update(extra_exclude)
    return excluded


async def generate_daily_picks(
    db: AsyncSession,
    pick_date: str | None = None,
    limit: int | None = None,
    replace: bool = False,
    salt: str = "",
) -> list[dict]:
    """Generate and persist daily interesting skills for `pick_date`."""
    target_date = _parse_date(pick_date)
    count = limit or settings.daily_pick_count

    existing_ids: set[int] = set()
    existing_rows = (
        await db.execute(
            select(DailyPick)
            .where(DailyPick.pick_date == target_date)
            .order_by(DailyPick.rank.asc())
        )
    ).scalars().all()

    if existing_rows and not replace:
        return await _load_serialized_picks(db, existing_rows)

    if existing_rows and replace:
        existing_ids = {r.skill_id for r in existing_rows}
        await db.execute(delete(DailyPick).where(DailyPick.pick_date == target_date))

    excluded_ids = await _recent_picked_skill_ids(db, target_date, extra_exclude=existing_ids)

    # Fetch all candidate skills
    all_skills = (
        await db.execute(
            select(Skill).where(Skill.source != "test")
        )
    ).scalars().all()

    def _is_quality(s: Skill) -> bool:
        name = (s.name or "").strip()
        desc = (s.description or "").strip()
        url = (s.source_url or "").strip()
        return bool(name) and len(desc) >= 20 and url.startswith("http")

    candidates = [s for s in all_skills if _is_quality(s) and s.id not in excluded_ids]
    # Fallback if exclusion removed too many (e.g. small DB)
    if len(candidates) < count:
        candidates = [s for s in all_skills if _is_quality(s)]
    if len(candidates) < count:
        candidates = list(all_skills)

    scored = [
        (s, _interesting_score(s, target_date, salt=salt))
        for s in candidates
    ]
    scored.sort(key=lambda pair: pair[1], reverse=True)

    # Select with strong source & repo diversity:
    # Pass 1: at most 1 skill per source & 1 per GitHub repo (broad cross-source showcase)
    # Pass 2: allow up to 3 from github and 2 from other sources (still 1 per GitHub repo)
    # Pass 3: fill any remaining slots if DB has very few distinct sources
    selected: list[tuple[Skill, float]] = []
    selected_ids: set[int] = set()
    source_counts: dict[str, int] = {}
    seen_names: set[str] = set()
    seen_families: set[str] = set()

    def _try_add(skill: Skill, sc: float, max_for_source: int, enforce_family: bool = True) -> bool:
        if skill.id in selected_ids:
            return False
        norm_name = (skill.name or "").strip().lower()
        if norm_name in seen_names:
            return False
        fam = _repo_family_key(skill)
        if enforce_family and fam in seen_families:
            return False
        if source_counts.get(skill.source, 0) >= max_for_source:
            return False
        selected.append((skill, sc))
        selected_ids.add(skill.id)
        source_counts[skill.source] = source_counts.get(skill.source, 0) + 1
        seen_names.add(norm_name)
        seen_families.add(fam)
        return True

    # Pass 1: 1 top pick from each distinct source
    for skill, sc in scored:
        if len(selected) >= count:
            break
        _try_add(skill, sc, max_for_source=1, enforce_family=True)

    # Pass 2: allow up to 3 GitHub and 2 per other source
    if len(selected) < count:
        for skill, sc in scored:
            if len(selected) >= count:
                break
            cap = 3 if skill.source == "github" else 2
            _try_add(skill, sc, max_for_source=cap, enforce_family=True)

    # Pass 3: fallback if still short
    if len(selected) < count:
        for skill, sc in scored:
            if len(selected) >= count:
                break
            _try_add(skill, sc, max_for_source=count, enforce_family=False)

    # Sort final daily picks by daily_score descending for clean rank order
    selected.sort(key=lambda pair: pair[1], reverse=True)

    new_picks: list[DailyPick] = []
    for rank, (skill, sc) in enumerate(selected, start=1):
        pick = DailyPick(
            pick_date=target_date,
            skill_id=skill.id,
            rank=rank,
            highlight_reason=_highlight_reason(skill),
            daily_score=sc,
        )
        db.add(pick)
        new_picks.append(pick)

    await db.commit()
    return await _load_serialized_picks(db, new_picks)


async def _load_serialized_picks(db: AsyncSession, picks: list[DailyPick]) -> list[dict]:
    if not picks:
        return []
    skill_ids = [p.skill_id for p in picks]
    result = await db.execute(select(Skill).where(Skill.id.in_(skill_ids)))
    skills_map = {s.id: s for s in result.scalars().all()}
    return [
        _serialize_pick(p, skills_map[p.skill_id])
        for p in sorted(picks, key=lambda x: x.rank)
        if p.skill_id in skills_map
    ]


async def get_daily_payload(
    db: AsyncSession,
    pick_date: str | None = None,
    limit: int | None = None,
) -> dict:
    """Return full daily response including skills, dates, and DB stats."""
    target_date = _parse_date(pick_date)
    skills = await generate_daily_picks(db, pick_date=target_date, limit=limit, replace=False)

    # Fetch generated_at timestamp for this date
    gen_at = await db.scalar(
        select(func.max(DailyPick.created_at)).where(DailyPick.pick_date == target_date)
    )
    dates_result = await db.execute(
        select(distinct(DailyPick.pick_date)).order_by(DailyPick.pick_date.desc()).limit(14)
    )
    available_dates = list(dates_result.scalars().all())
    if today_str() not in available_dates:
        available_dates.insert(0, today_str())

    total_skills = await db.scalar(
        select(func.count(Skill.id)).where(Skill.source != "test")
    ) or 0

    return {
        "date": target_date,
        "is_today": target_date == today_str(),
        "generated_at": gen_at.isoformat() if gen_at else None,
        "available_dates": available_dates,
        "total_skills_in_db": total_skills,
        "skills": skills,
    }
