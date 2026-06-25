"""
SkillsLLM crawler — skills from skillsllm.com

  1. Scrape listing page for skill slugs
  2. Fetch each detail page to extract name, description, GitHub URL, stars/forks
  3. Pull AGENTS.md / SKILL.md / README.md from GitHub for richer descriptions
"""
from __future__ import annotations
import asyncio
import re
import httpx
from bs4 import BeautifulSoup
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from app.models.skill import Skill

SKILLSLLM_BASE = "https://skillsllm.com"
GITHUB_RAW = "https://raw.githubusercontent.com"
_SLUG_HREF = re.compile(r"^/skill/[^/]+$")
_GITHUB_HREF = re.compile(r"https://github\.com/([^/\s\"']+/[^/\s\"'#?]+)")
_NUM = re.compile(r"[\d,]+")

HEADERS = {"User-Agent": "skill-finder/1.0 (catalog aggregator)"}

# Fallback list in case the listing page is JS-rendered
_KNOWN_SLUGS: dict[str, str] = {
    "lets-workflow": "lets-workflow",
    "ecc": "ECC",
    "hermes-agent": "hermes-agent",
    "n8n": "n8n",
    "everything-claude-code": "everything-claude-code",
    "anthropics-claude-code": "claude-code",
    "gemini-cli": "gemini-cli",
    "ponytail": "ponytail",
    "hermes-desktop": "hermes-desktop",
    "ekkolearnai-hermes-studio": "hermes-studio",
    "lobsterai": "LobsterAI",
    "omnigent": "omnigent",
    "skillhub": "skillhub",
    "llama-cpp": "llama.cpp",
    "cc-switch": "cc-switch",
    "ui-ux-pro-max-skill": "ui-ux-pro-max-skill",
    "claude-mem": "claude-mem",
    "caveman": "caveman",
    "front-end-checklist": "Front-End-Checklist",
}


async def _upsert(db: AsyncSession, *, name: str, description: str, source_url: str,
                  tags: str, platform: str = "", stars: int = 0, forks: int = 0):
    existing = await db.execute(select(Skill).where(Skill.source_url == source_url))
    row = existing.scalar_one_or_none()
    if row:
        row.description = description or row.description
        row.tags = tags or row.tags
        row.platform = platform or row.platform
        row.stars = max(row.stars or 0, stars)
        row.forks = max(row.forks or 0, forks)
    else:
        db.add(Skill(
            name=name, description=description, source="skillsllm",
            source_url=source_url, tags=tags, platform=platform,
            stars=stars, forks=forks,
        ))


async def _fetch_skill_file(client: httpx.AsyncClient, repo_path: str) -> str:
    """Try AGENTS.md → SKILL.md → README.md across main/master branches."""
    for branch in ("main", "master"):
        for filename in ("AGENTS.md", "SKILL.md", "README.md"):
            url = f"{GITHUB_RAW}/{repo_path}/{branch}/{filename}"
            try:
                resp = await client.get(url, headers=HEADERS, timeout=15.0)
                if resp.status_code == 200:
                    text = resp.text
                    # strip YAML frontmatter
                    if text.startswith("---"):
                        end = text.find("---", 3)
                        if end != -1:
                            text = text[end + 3:].strip()
                    return text[:600]
            except Exception:
                continue
    return ""


async def _crawl_detail(client: httpx.AsyncClient, db: AsyncSession,
                         slug: str, listing_name: str):
    detail_url = f"{SKILLSLLM_BASE}/skill/{slug}"
    try:
        resp = await client.get(detail_url, headers=HEADERS, follow_redirects=True, timeout=20.0)
        resp.raise_for_status()
    except Exception as e:
        print(f"[skillsllm_crawler] {slug}: fetch failed — {e}")
        await _upsert(db, name=listing_name or slug, description="",
                      source_url=detail_url, tags=f"skillsllm,{slug}", platform="claude-code")
        return

    soup = BeautifulSoup(resp.text, "lxml")

    # name
    h1 = soup.find("h1")
    name = h1.get_text(strip=True) if h1 else (listing_name or slug)

    # description: first <p> with enough text
    description = ""
    for p in soup.find_all("p"):
        t = p.get_text(strip=True)
        if len(t) > 40:
            description = t[:500]
            break

    # GitHub repo URL
    github_url = ""
    repo_path = ""
    for a in soup.find_all("a", href=True):
        m = _GITHUB_HREF.match(a["href"])
        if m:
            github_url = a["href"].split("#")[0].rstrip("/")
            repo_path = m.group(1).rstrip("/")
            break

    # stars / forks — look for numeric spans near "star"/"fork" text
    stars, forks = 0, 0
    for el in soup.find_all(string=_NUM):
        parent_text = (el.parent.get_text(" ", strip=True) if el.parent else "").lower()
        nums = _NUM.findall(str(el))
        if not nums or not nums[0]:
            continue
        try:
            val = int(nums[0].replace(",", ""))
        except ValueError:
            continue
        if "star" in parent_text:
            stars = val
        elif "fork" in parent_text:
            forks = val

    # pull richer description from GitHub if page gave nothing
    if repo_path and not description:
        description = await _fetch_skill_file(client, repo_path)

    await _upsert(db, name=name, description=description,
                  source_url=detail_url, tags=f"skillsllm,claude-code,{slug}",
                  platform="claude-code", stars=stars, forks=forks)


async def crawl_skillsllm(db: AsyncSession):
    async with httpx.AsyncClient() as client:
        # discover slugs from listing page
        slugs: dict[str, str] = {}
        try:
            resp = await client.get(SKILLSLLM_BASE, headers=HEADERS,
                                    follow_redirects=True, timeout=20.0)
            resp.raise_for_status()
            soup = BeautifulSoup(resp.text, "lxml")
            for a in soup.find_all("a", href=_SLUG_HREF):
                slug = a["href"].split("/")[-1]
                if slug:
                    slugs[slug] = a.get_text(strip=True)
        except Exception as e:
            print(f"[skillsllm_crawler] listing page failed: {e}")

        if not slugs:
            print("[skillsllm_crawler] falling back to known slug list")
            slugs = _KNOWN_SLUGS.copy()

        print(f"[skillsllm_crawler] crawling {len(slugs)} skills")
        for slug, listing_name in slugs.items():
            await _crawl_detail(client, db, slug, listing_name)
            await asyncio.sleep(0.5)  # polite rate limit

        await db.commit()
        print(f"[skillsllm_crawler] done — {len(slugs)} skills upserted")
