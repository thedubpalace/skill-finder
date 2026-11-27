"""
npm crawler — searches the npm registry search API (free, no key) for MCP servers,
Claude Code plugins, and AI agent skill packages, including monthly download counts.

API: https://registry.npmjs.org/-/v1/search?text=<keyword>&size=40
"""
from __future__ import annotations

import asyncio
import httpx
from tenacity import retry, wait_exponential, stop_after_attempt, retry_if_exception_type
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from app.models.skill import Skill

NPM_API = "https://registry.npmjs.org/-/v1/search"

KEYWORDS = [
    "mcp-server",
    "modelcontextprotocol",
    "claude-code",
    "claude-skill",
    "agent-skill",
    "ai-agent-tool",
]


@retry(
    retry=retry_if_exception_type(httpx.HTTPStatusError),
    wait=wait_exponential(multiplier=1, min=4, max=60),
    stop=stop_after_attempt(4),
)
async def _fetch_keyword(client: httpx.AsyncClient, keyword: str, size: int = 35) -> list[dict]:
    resp = await client.get(
        NPM_API,
        params={"text": keyword, "size": size},
        headers={"User-Agent": "skill-finder/1.0"},
        timeout=15.0,
    )
    resp.raise_for_status()
    return resp.json().get("objects", [])


async def crawl_npm(db: AsyncSession):
    """Fetch MCP/AI agent packages from npm registry with monthly download metrics."""
    count = 0
    async with httpx.AsyncClient(follow_redirects=True) as client:
        for i, keyword in enumerate(KEYWORDS):
            if i > 0:
                await asyncio.sleep(0.5)
            try:
                objects = await _fetch_keyword(client, keyword)
            except Exception as e:
                print(f"[npm_crawler] keyword={keyword!r} error: {e}")
                continue

            for obj in objects:
                package = obj.get("package") or {}
                name = (package.get("name") or "").strip()
                if not name:
                    continue

                url = f"https://www.npmjs.com/package/{name}"
                desc = (package.get("description") or "").strip()
                downloads = obj.get("downloads") or {}
                monthly_dl = int(downloads.get("monthly") or 0)
                kw_list = [str(k).strip() for k in (package.get("keywords") or []) if k]
                tags = ",".join(dict.fromkeys(["npm"] + kw_list[:8]))

                lower_blob = f"{name} {desc} {tags}".lower()
                platforms = []
                if "claude" in lower_blob or "mcp" in lower_blob:
                    platforms.append("claude-code")
                if "cursor" in lower_blob or "mcp" in lower_blob:
                    platforms.append("cursor")
                if "gemini" in lower_blob or "mcp" in lower_blob:
                    platforms.append("gemini")
                if "codex" in lower_blob or "mcp" in lower_blob:
                    platforms.append("codex")
                platform_str = ",".join(platforms)

                existing = await db.execute(select(Skill).where(Skill.source_url == url))
                row = existing.scalar_one_or_none()
                if row:
                    row.views = max(row.views or 0, monthly_dl)
                    if desc and not row.description:
                        row.description = desc[:500]
                    if platform_str and not row.platform:
                        row.platform = platform_str
                    continue

                db.add(
                    Skill(
                        name=name[:200],
                        description=desc[:500] or name,
                        source="npm",
                        source_url=url,
                        category="npm-package",
                        tags=tags or "npm",
                        platform=platform_str,
                        views=monthly_dl,
                    )
                )
                count += 1

            await db.commit()
    print(f"[npm_crawler] done — {count} new packages")
