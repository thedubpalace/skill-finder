"""
Web Skills crawler — three curated AI skill/tool directories.

  agentskillshub.dev           ranked MCP/agent skills directory with security grades
  ai-sdk.dev/resources/tools   Vercel AI SDK tool registry (single page)
  aiagentsdirectory.com        agent + skill marketplace (paginated)
"""
from __future__ import annotations
import re
import httpx
from bs4 import BeautifulSoup
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, update
from app.models.skill import Skill

AGENTSKILLSHUB_BASE = "https://agentskillshub.dev"
AI_SDK_BASE = "https://ai-sdk.dev"
AIAGENTSDIRECTORY_BASE = "https://aiagentsdirectory.com"

_AGENTSKILLSHUB_HREF = re.compile(r'^/skills/[^/?#]+/?$')
_AI_SDK_TOOL_HREF = re.compile(r'^/resources/tools/[^/?#]+$')
_AIAGENTSDIRECTORY_SKILL_HREF = re.compile(r'^/skills/[^/?#]+$')

# Platforms to detect from page text
_PLATFORMS = ["claude", "cursor", "codex", "gemini", "windsurf", "copilot", "cline"]

# Cap to avoid hammering sites
MAX_AIAGENTSDIRECTORY_PAGES = 10  # ~120 skills; raise later if needed

_HEADERS = {"User-Agent": "skill-finder/1.0 (catalog aggregator)"}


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


def _detect_platforms(html: str) -> str:
    lower = html.lower()
    return ",".join(p for p in _PLATFORMS if p in lower)


def _meta(soup: BeautifulSoup, name: str) -> str:
    el = soup.find("meta", attrs={"name": name}) or soup.find("meta", property=f"og:{name}")
    return (el.get("content", "") if el else "").strip()


def _first_long_p(soup: BeautifulSoup, min_len: int = 40) -> str:
    for p in soup.find_all("p"):
        t = p.get_text(strip=True)
        if len(t) >= min_len:
            return t[:400]
    return ""


# ── agentskillshub.dev ────────────────────────────────────────────────────────

_AGENTSKILLSHUB_SEED_PAGES = [
    f"{AGENTSKILLSHUB_BASE}/",
    f"{AGENTSKILLSHUB_BASE}/skills/?grade=A",
    f"{AGENTSKILLSHUB_BASE}/skills/?category=development",
    f"{AGENTSKILLSHUB_BASE}/skills/?category=ai-ml",
    f"{AGENTSKILLSHUB_BASE}/skills/?category=marketing",
    f"{AGENTSKILLSHUB_BASE}/skills/?category=finance",
    f"{AGENTSKILLSHUB_BASE}/skills/?category=automation",
    f"{AGENTSKILLSHUB_BASE}/skills/?category=e-commerce",
    f"{AGENTSKILLSHUB_BASE}/openclaw/",
]


async def _crawl_agentskillshub(client: httpx.AsyncClient, db: AsyncSession):
    """Crawl agentskillshub.dev: seed pages → extract skill links from SSR HTML only.

    The full skills list is JS-rendered; we collect whatever is in the initial HTML
    of each seed page without visiting individual detail pages.
    """
    seen: set[str] = set()
    count = 0

    for page_url in _AGENTSKILLSHUB_SEED_PAGES:
        try:
            resp = await client.get(page_url, headers=_HEADERS,
                                    follow_redirects=True, timeout=20.0)
            resp.raise_for_status()
        except Exception as e:
            print(f"[web_skills/agentskillshub] fetch error {page_url}: {e}")
            continue

        soup = BeautifulSoup(resp.text, "lxml")

        for a in soup.find_all("a", href=_AGENTSKILLSHUB_HREF):
            href = a["href"].rstrip("/")
            if href == "/skills":
                continue
            full_url = f"{AGENTSKILLSHUB_BASE}{a['href']}"
            if full_url in seen:
                continue
            seen.add(full_url)

            slug = href.rsplit("/", 1)[-1]

            # name: heading inside parent card, else link text, else slug
            card = a.parent
            heading = card.find(re.compile(r'^h[1-6]$')) if card else None
            name = (heading.get_text(strip=True) if heading
                    else a.get_text(strip=True)
                    or slug.replace("-", " ").title())

            # description: first <p> inside card
            p_el = card.find("p") if card else None
            desc = p_el.get_text(strip=True)[:400] if p_el else ""

            # category hint from parent section heading
            section = a.find_parent("section")
            sec_h = section.find(re.compile(r'^h[1-6]$')) if section else None
            category = sec_h.get_text(strip=True).lower() if sec_h else ""

            tags = ",".join(filter(None, ["agentskillshub", category.replace(" ", "-")]))
            await _upsert(db, name=name, description=desc, source="web_skills",
                          source_url=full_url, tags=tags)
            count += 1

    await db.commit()
    print(f"[web_skills/agentskillshub] upserted {count} skills")


# ── ai-sdk.dev/resources/tools ────────────────────────────────────────────────

async def _crawl_ai_sdk_tools(client: httpx.AsyncClient, db: AsyncSession):
    """Crawl ai-sdk.dev/resources/tools — single-page tool registry."""
    list_url = f"{AI_SDK_BASE}/resources/tools"
    try:
        resp = await client.get(list_url, headers=_HEADERS,
                                follow_redirects=True, timeout=20.0)
        resp.raise_for_status()
    except Exception as e:
        print(f"[web_skills/ai-sdk] fetch error: {e}")
        return

    soup = BeautifulSoup(resp.text, "lxml")
    count = 0
    seen: set[str] = set()

    for a in soup.find_all("a", href=_AI_SDK_TOOL_HREF):
        href = a["href"]
        full_url = f"{AI_SDK_BASE}{href}"
        if full_url in seen:
            continue
        seen.add(full_url)

        # Walk up to find the card container
        card = a
        for _ in range(4):
            if card.parent:
                card = card.parent
            else:
                break

        # name: heading inside card, else link text
        heading = card.find(re.compile(r'^h[1-6]$'))
        name = (heading.get_text(strip=True) if heading
                else a.get_text(strip=True)
                or href.rsplit("/", 1)[-1].replace("-", " ").title())

        # description: first <p>
        p_el = card.find("p")
        desc = p_el.get_text(strip=True)[:400] if p_el else ""

        # tags: small/span elements that look like badges
        tag_els = card.find_all(class_=re.compile(r'tag|badge|chip|label|pill', re.I))
        tag_list = [t.get_text(strip=True).lower() for t in tag_els
                    if t.get_text(strip=True) and len(t.get_text(strip=True)) < 40]
        tags = ",".join(["ai-sdk"] + tag_list) if tag_list else "ai-sdk,tool"

        await _upsert(db, name=name, description=desc, source="web_skills",
                      source_url=full_url, tags=tags, platform="vercel-ai-sdk")
        count += 1

    await db.commit()
    print(f"[web_skills/ai-sdk] upserted {count} tools")


# ── aiagentsdirectory.com ─────────────────────────────────────────────────────

async def _crawl_aiagentsdirectory(client: httpx.AsyncClient, db: AsyncSession):
    """Crawl aiagentsdirectory.com skills — paginated, capped at MAX_AIAGENTSDIRECTORY_PAGES."""
    count = 0

    for page in range(1, MAX_AIAGENTSDIRECTORY_PAGES + 1):
        url = (f"{AIAGENTSDIRECTORY_BASE}/skills"
               if page == 1
               else f"{AIAGENTSDIRECTORY_BASE}/skills?page={page}")
        try:
            resp = await client.get(url, headers=_HEADERS,
                                    follow_redirects=True, timeout=20.0)
            resp.raise_for_status()
        except Exception as e:
            print(f"[web_skills/aiagentsdirectory] fetch error page {page}: {e}")
            break

        soup = BeautifulSoup(resp.text, "lxml")
        skill_links = soup.find_all("a", href=_AIAGENTSDIRECTORY_SKILL_HREF)

        if not skill_links:
            print(f"[web_skills/aiagentsdirectory] no skills on page {page}, stopping")
            break

        for a in skill_links:
            href = a["href"]
            full_url = f"{AIAGENTSDIRECTORY_BASE}{href}"

            # Walk up to card container
            card = a
            for _ in range(4):
                if card.parent:
                    card = card.parent
                else:
                    break

            heading = card.find(re.compile(r'^h[1-6]$'))
            name = (heading.get_text(strip=True) if heading
                    else a.get_text(strip=True))
            if not name or len(name) < 2:
                continue

            p_el = card.find("p")
            desc = p_el.get_text(strip=True)[:400] if p_el else ""

            # provider: look for known provider names in card text
            card_text = card.get_text(" ", strip=True).lower()
            provider = next(
                (p for p in ("openai", "anthropic", "google", "microsoft", "meta")
                 if p in card_text),
                "",
            )

            tags = f"aiagentsdirectory,{provider}".strip(",") if provider else "aiagentsdirectory"
            platform = provider

            await _upsert(db, name=name, description=desc, source="web_skills",
                          source_url=full_url, tags=tags, platform=platform)
            count += 1

    await db.commit()
    print(f"[web_skills/aiagentsdirectory] upserted {count} skills")


# ── entry point ───────────────────────────────────────────────────────────────

async def crawl_web_skills(db: AsyncSession):
    async with httpx.AsyncClient() as client:
        await _crawl_agentskillshub(client, db)
        await _crawl_ai_sdk_tools(client, db)
        await _crawl_aiagentsdirectory(client, db)
