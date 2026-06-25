"""
Extras crawler — skills from curated directories not covered by other crawlers.

  skillsdirectory.com          public website listing AI agent skills
  officialskills.sh            curated directory — 577 official skills across 48 dev teams
  VoltAgent/awesome-agent-skills   GitHub awesome-list README (markdown link parser)
"""
from __future__ import annotations
import asyncio
import re
import httpx
from bs4 import BeautifulSoup
from tenacity import retry, wait_exponential, stop_after_attempt, retry_if_exception_type
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, update
from app.models.skill import Skill

GITHUB_RAW = "https://raw.githubusercontent.com"
SKILLS_DIRECTORY_BASE = "https://www.skillsdirectory.com"
OFFICIALSKILLS_BASE = "https://officialskills.sh"

# href pattern for officialskills.sh skill detail pages: /<publisher>/skills/<name>
_OFFICIALSKILLS_HREF = re.compile(r'^/[^/]+/skills/[^/]+$')


# ── helpers ───────────────────────────────────────────────────────────────────

async def _upsert(db: AsyncSession, *, name: str, description: str, source: str,
                  source_url: str, tags: str, platform: str = ""):
    result = await db.execute(select(Skill).where(Skill.source_url == source_url))
    row = result.scalar_one_or_none()
    if row:
        # Update existing — use db.execute with UPDATE to avoid detached object issues
        await db.execute(
            update(Skill)
            .where(Skill.source_url == source_url)
            .values(
                description=description or row.description,
                tags=tags or row.tags,
                platform=platform or row.platform,
            )
        )
    else:
        db.add(Skill(
            name=name, description=description, source=source,
            source_url=source_url, tags=tags, platform=platform,
        ))


# ── skillsdirectory.com ───────────────────────────────────────────────────────

async def _crawl_skillsdirectory(client: httpx.AsyncClient, db: AsyncSession):
    """Scrape skill listings from skillsdirectory.com."""
    try:
        resp = await client.get(
            SKILLS_DIRECTORY_BASE,
            headers={"User-Agent": "skill-finder/1.0 (catalog aggregator)"},
            follow_redirects=True,
            timeout=20.0,
        )
        resp.raise_for_status()
    except Exception as e:
        print(f"[extras_crawler/skillsdirectory] fetch error: {e}")
        return

    soup = BeautifulSoup(resp.text, "lxml")
    count = 0

    # Try common patterns: cards with links, article elements, list items with hrefs
    candidates = (
        soup.find_all("a", href=re.compile(r"/skills?/|/skill/", re.I))
        or soup.find_all("article")
        or soup.find_all(class_=re.compile(r"skill|card|item", re.I))
    )

    seen_urls: set[str] = set()
    for el in candidates:
        # resolve the link
        link_el = el if el.name == "a" else el.find("a", href=True)
        if not link_el:
            continue
        href = link_el.get("href", "")
        if not href:
            continue
        url = href if href.startswith("http") else f"{SKILLS_DIRECTORY_BASE}{href}"
        if url in seen_urls:
            continue
        seen_urls.add(url)

        # name: prefer heading inside card, fallback to link text
        heading = el.find(re.compile(r"^h[1-6]$")) if el.name != "a" else None
        name = (heading.get_text(strip=True) if heading else None) or link_el.get_text(strip=True)
        if not name or len(name) < 3:
            continue

        # description: first <p> inside card
        desc_el = el.find("p") if el.name != "a" else None
        description = desc_el.get_text(strip=True) if desc_el else ""

        await _upsert(db, name=name, description=description,
                      source="extras", source_url=url,
                      tags="skillsdirectory,skill")
        count += 1

    await db.commit()
    print(f"[extras_crawler/skillsdirectory] upserted {count} skills")


# ── officialskills.sh ─────────────────────────────────────────────────────────

async def _crawl_officialskills(client: httpx.AsyncClient, db: AsyncSession):
    """Scrape all skills from officialskills.sh directory (single-page listing)."""
    try:
        resp = await client.get(
            OFFICIALSKILLS_BASE,
            headers={"User-Agent": "skill-finder/1.0 (catalog aggregator)"},
            follow_redirects=True,
            timeout=30.0,
        )
        resp.raise_for_status()
    except Exception as e:
        print(f"[extras_crawler/officialskills] fetch error: {e}")
        return

    soup = BeautifulSoup(resp.text, "lxml")
    count = 0
    seen: set[str] = set()

    for a in soup.find_all("a", href=_OFFICIALSKILLS_HREF):
        href = a.get("href", "")
        full_url = f"{OFFICIALSKILLS_BASE}{href}"
        if full_url in seen:
            continue
        seen.add(full_url)

        # href: /<publisher>/skills/<skill-name>
        parts = href.strip("/").split("/")  # [publisher, "skills", skill-name]
        skill_name = parts[2] if len(parts) >= 3 else a.get_text(strip=True)
        publisher = parts[0] if parts else ""

        # description: text in the closest sibling/parent that isn't the name itself
        parent = a.parent
        desc = ""
        if parent:
            # look for a <p> or <span> nearby
            sib = a.find_next_sibling()
            if sib:
                desc = sib.get_text(strip=True)
            if not desc:
                # grab all text from parent minus the link text
                parent_text = parent.get_text(" ", strip=True)
                link_text = a.get_text(strip=True)
                desc = parent_text.replace(link_text, "").strip().lstrip("–—-: ")

        tags = f"officialskills,{publisher}" if publisher else "officialskills"
        await _upsert(db, name=skill_name, description=desc[:400],
                      source="extras", source_url=full_url,
                      tags=tags, platform="claude-code,gemini,cursor,codex")
        count += 1

    await db.commit()
    print(f"[extras_crawler/officialskills] upserted {count} skills")


# ── VoltAgent/awesome-agent-skills ────────────────────────────────────────────

_MD_LINK = re.compile(r'\[([^\]]+)\]\((https?://[^)]+)\)')
_SECTION = re.compile(r'^#{1,3}\s+(.+)', re.MULTILINE)

async def _crawl_volt_awesome(client: httpx.AsyncClient, db: AsyncSession):
    """Parse VoltAgent/awesome-agent-skills README as an awesome list."""
    url = f"{GITHUB_RAW}/VoltAgent/awesome-agent-skills/main/README.md"
    try:
        resp = await client.get(
            url,
            headers={"User-Agent": "skill-finder/1.0"},
            timeout=20.0,
        )
        resp.raise_for_status()
    except Exception as e:
        print(f"[extras_crawler/volt-awesome] fetch error: {e}")
        return

    text = resp.text
    count = 0

    # Walk sections so we can use section name as a tag/category hint
    section_name = ""
    for line in text.splitlines():
        m_sec = _SECTION.match(line)
        if m_sec:
            section_name = m_sec.group(1).strip().lower()
            continue

        for m in _MD_LINK.finditer(line):
            name, link_url = m.group(1).strip(), m.group(2).strip()
            if not name or len(name) < 3:
                continue
            # Skip badge/shield links and meta links
            if "shields.io" in link_url or "img.shields" in link_url:
                continue
            if link_url in {"https://github.com/VoltAgent/awesome-agent-skills"}:
                continue

            # Grab trailing description from the same line (text after the link)
            rest = line[m.end():].strip().lstrip("–—-: ").strip()
            description = rest[:300] if rest else ""

            tags = f"awesome-agent-skills,{section_name}" if section_name else "awesome-agent-skills"
            await _upsert(db, name=name, description=description,
                          source="extras", source_url=link_url,
                          tags=tags, platform="")
            count += 1

    await db.commit()
    print(f"[extras_crawler/volt-awesome] upserted {count} skills")


# ── entry point ───────────────────────────────────────────────────────────────

async def crawl_extras(db: AsyncSession):
    # Sequential — SQLAlchemy AsyncSession is not safe for concurrent use
    async with httpx.AsyncClient() as client:
        await _crawl_skillsdirectory(client, db)
        await _crawl_officialskills(client, db)
        await _crawl_volt_awesome(client, db)
