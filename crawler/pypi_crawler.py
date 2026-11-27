"""
PyPI crawler — discovers AI Agent / MCP / Claude Python packages using official JSON APIs
(no HTML scraping of PyPI's bot-protected search page):

  1. Official MCP Registry packages (`registryType == "pypi"`)
  2. Curated top AI Agent / MCP / Claude Python packages
  3. GitHub Python MCP / Claude-Code repos verified against PyPI JSON API

Metadata:  https://pypi.org/pypi/<package>/json
Downloads: https://pypistats.org/api/packages/<package>/recent
"""
from __future__ import annotations

import asyncio
import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.skill import Skill

PYPI_JSON = "https://pypi.org/pypi/{name}/json"
PYPISTATS_RECENT = "https://pypistats.org/api/packages/{name}/recent"
MCP_REGISTRY_API = "https://registry.modelcontextprotocol.io/v0/servers"

CURATED_PACKAGES = [
    "mcp",
    "fastmcp",
    "claude-agent-sdk",
    "anthropic",
    "pydantic-ai",
    "langchain-mcp-adapters",
    "smolagents",
    "crewai",
    "autogen-agentchat",
    "langgraph",
    "llama-index",
    "browser-use",
    "crawl4ai",
    "markitdown",
    "aider-chat",
    "litellm",
    "agno",
    "strands-agents",
    "openai-agents",
    "google-adk",
    "mcp-use",
    "mcp-server-fetch",
    "mcp-server-git",
    "mcp-server-sqlite",
    "mcp-server-time",
    "dspy",
    "instructor",
    "composio-core",
    "langfuse",
    "mem0ai",
    "letta",
    "camel-ai",
    "haystack-ai",
    "semantic-kernel",
    "mirascope",
    "outlines",
    "chromadb",
    "qdrant-client",
    "tavily-python",
    "firecrawl-py",
]


async def _discover_from_mcp_registry(client: httpx.AsyncClient) -> list[str]:
    found: list[str] = []
    cursor: str | None = None
    for _ in range(3):
        params: dict = {"limit": 100}
        if cursor:
            params["cursor"] = cursor
        try:
            resp = await client.get(
                MCP_REGISTRY_API,
                params=params,
                headers={"User-Agent": "skill-finder/1.0"},
                timeout=15.0,
            )
            if resp.status_code != 200:
                break
            data = resp.json()
            for entry in data.get("servers") or []:
                srv = entry.get("server") or {}
                for pkg in srv.get("packages") or []:
                    reg = (pkg.get("registryType") or pkg.get("registry_type") or "").lower()
                    ident = (pkg.get("identifier") or pkg.get("name") or "").strip()
                    if reg == "pypi" and ident:
                        found.append(ident)
            cursor = (data.get("metadata") or {}).get("nextCursor")
            if not cursor:
                break
        except Exception:
            break
    return found


async def _discover_from_github(client: httpx.AsyncClient) -> list[str]:
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "skill-finder/1.0"}
    if settings.github_token:
        headers["Authorization"] = f"Bearer {settings.github_token}"
    found: list[str] = []
    for q in ("topic:mcp language:python", "topic:claude-code language:python"):
        try:
            resp = await client.get(
                "https://api.github.com/search/repositories",
                params={"q": q, "sort": "stars", "per_page": 20},
                headers=headers,
                timeout=15.0,
            )
            if resp.status_code != 200:
                continue
            for item in resp.json().get("items") or []:
                name = (item.get("name") or "").strip()
                if name and len(name) <= 60:
                    found.append(name)
        except Exception:
            continue
    return found


async def _fetch_pypi_package(client: httpx.AsyncClient, name: str) -> dict | None:
    try:
        resp = await client.get(
            PYPI_JSON.format(name=name),
            headers={"User-Agent": "skill-finder/1.0"},
            timeout=12.0,
        )
        if resp.status_code != 200:
            return None
        info = resp.json().get("info") or {}
        pkg_name = (info.get("name") or name).strip()
        summary = (info.get("summary") or "").strip()
        if not pkg_name:
            return None

        classifiers = info.get("classifiers") or []
        leaves: list[str] = []
        for c in classifiers:
            leaf = c.split("::")[-1].strip()
            if leaf and leaf not in leaves and len(leaf) <= 32:
                leaves.append(leaf)

        # Fetch monthly download stats from pypistats.org (best effort)
        monthly_dl = 0
        try:
            st_resp = await client.get(
                PYPISTATS_RECENT.format(name=pkg_name.lower()),
                headers={"User-Agent": "skill-finder/1.0"},
                timeout=8.0,
            )
            if st_resp.status_code == 200:
                monthly_dl = int((st_resp.json().get("data") or {}).get("last_month") or 0)
        except Exception:
            pass

        return {
            "name": pkg_name,
            "summary": summary or pkg_name,
            "url": f"https://pypi.org/project/{pkg_name}/",
            "tags": ",".join(dict.fromkeys(["pypi", "python"] + leaves[:6])),
            "views": monthly_dl,
        }
    except Exception:
        return None


async def crawl_pypi(db: AsyncSession):
    """Fetch verified AI Agent / MCP / Claude Python packages from PyPI JSON API."""
    async with httpx.AsyncClient(follow_redirects=True) as client:
        candidates = list(CURATED_PACKAGES)
        candidates.extend(await _discover_from_mcp_registry(client))
        candidates.extend(await _discover_from_github(client))

        # Deduplicate preserving order
        seen: set[str] = set()
        unique_names: list[str] = []
        for n in candidates:
            key = n.strip().lower()
            if key and key not in seen:
                seen.add(key)
                unique_names.append(n.strip())

        sem = asyncio.Semaphore(6)

        async def _worker(pkg_name: str):
            async with sem:
                return await _fetch_pypi_package(client, pkg_name)

        results = await asyncio.gather(*(_worker(n) for n in unique_names))

        upserted = 0
        for pkg in results:
            if not pkg:
                continue
            existing = await db.execute(select(Skill).where(Skill.source_url == pkg["url"]))
            row = existing.scalar_one_or_none()
            if row:
                row.views = max(row.views or 0, pkg["views"])
                if pkg["summary"] and not row.description:
                    row.description = pkg["summary"][:500]
                continue

            lower_blob = f"{pkg['name']} {pkg['summary']}".lower()
            platform = "claude-code,cursor,gemini,codex" if ("mcp" in lower_blob or "agent" in lower_blob) else ""

            db.add(
                Skill(
                    name=pkg["name"][:200],
                    description=pkg["summary"][:500],
                    source="pypi",
                    source_url=pkg["url"],
                    category="python-package",
                    tags=pkg["tags"],
                    platform=platform,
                    views=pkg["views"],
                )
            )
            upserted += 1

        await db.commit()
    print(f"[pypi_crawler] done — {upserted} new packages")
