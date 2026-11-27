"""
Marketplace crawler — discovers official MCP servers and VS Code AI/agent extensions.

  1. Official MCP Registry API (https://registry.modelcontextprotocol.io/v0/servers)
  2. VS Code Marketplace Gallery API (Claude / MCP / AI agent extensions + install counts)
"""
from __future__ import annotations

import asyncio
import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.skill import Skill

MCP_REGISTRY_API = "https://registry.modelcontextprotocol.io/v0/servers"
VSCODE_API = "https://marketplace.visualstudio.com/_apis/public/gallery/extensionquery"
VSCODE_QUERIES = ["claude code", "mcp server", "ai agent"]


async def _upsert_marketplace(
    db: AsyncSession,
    *,
    name: str,
    description: str,
    source_url: str,
    category: str,
    tags: str,
    platform: str = "",
    views: int = 0,
):
    existing = await db.execute(select(Skill).where(Skill.source_url == source_url))
    row = existing.scalar_one_or_none()
    if row:
        if description and len(description) > len(row.description or ""):
            row.description = description
        if tags:
            row.tags = tags
        if platform:
            row.platform = platform
        row.views = max(row.views or 0, views)
    else:
        db.add(
            Skill(
                name=name[:200],
                description=description[:500],
                source="marketplace",
                source_url=source_url,
                category=category,
                tags=tags,
                platform=platform,
                views=views,
            )
        )


async def _crawl_mcp_registry(client: httpx.AsyncClient, db: AsyncSession, max_pages: int = 3):
    """Fetch MCP servers from the official Model Context Protocol Registry."""
    cursor: str | None = None
    seen_urls: set[str] = set()
    total = 0

    for page in range(max_pages):
        params: dict = {"limit": 100}
        if cursor:
            params["cursor"] = cursor
        try:
            resp = await client.get(
                MCP_REGISTRY_API,
                params=params,
                headers={"User-Agent": "skill-finder/1.0"},
                timeout=20.0,
            )
            resp.raise_for_status()
            payload = resp.json()
        except Exception as e:
            print(f"[marketplace_crawler/mcp-registry] page={page} error: {e}")
            break

        servers = payload.get("servers") or []
        if not servers:
            break

        for entry in servers:
            srv = entry.get("server") or {}
            raw_name = (srv.get("title") or srv.get("name") or "").strip()
            desc = (srv.get("description") or "").strip()
            if not raw_name:
                continue

            repo = srv.get("repository") or {}
            url = (
                (srv.get("websiteUrl") or "").strip()
                or (repo.get("url") or "").strip()
                or f"https://registry.modelcontextprotocol.io/v0/servers/{srv.get('name', '')}"
            )
            if not url.startswith("http") or url in seen_urls:
                continue
            seen_urls.add(url)

            pkg_types = sorted({
                (p.get("registryType") or p.get("registry_type") or "").lower()
                for p in (srv.get("packages") or [])
                if p.get("registryType") or p.get("registry_type")
            })
            tag_parts = ["mcp", "mcp-registry", "marketplace"] + [t for t in pkg_types if t]

            await _upsert_marketplace(
                db,
                name=raw_name,
                description=desc or raw_name,
                source_url=url,
                category="mcp-server",
                tags=",".join(tag_parts),
                platform="claude-code,cursor,gemini,codex",
            )
            total += 1

        await db.commit()
        cursor = (payload.get("metadata") or {}).get("nextCursor")
        if not cursor:
            break
        await asyncio.sleep(0.3)

    print(f"[marketplace_crawler/mcp-registry] upserted {total} servers")


async def _crawl_vscode(client: httpx.AsyncClient, db: AsyncSession):
    """Fetch AI/Claude/MCP VS Code extensions with install counts."""
    total = 0
    for query in VSCODE_QUERIES:
        payload = {
            "filters": [{
                "criteria": [
                    {"filterType": 8, "value": "Microsoft.VisualStudio.Code"},
                    {"filterType": 10, "value": query},
                ],
                "pageSize": 30,
                "pageNumber": 1,
            }],
            "flags": 914,
        }
        try:
            resp = await client.post(
                VSCODE_API,
                json=payload,
                headers={
                    "Accept": "application/json;api-version=7.1-preview.1",
                    "Content-Type": "application/json",
                    "User-Agent": "skill-finder/1.0",
                },
                timeout=15.0,
            )
            resp.raise_for_status()
            extensions = resp.json()["results"][0].get("extensions") or []
        except Exception as e:
            print(f"[marketplace_crawler/vscode] query={query!r} error: {e}")
            continue

        for ext in extensions:
            pub = (ext.get("publisher") or {}).get("publisherName") or ""
            ext_name = ext.get("extensionName") or ""
            display_name = ext.get("displayName") or ext_name
            if not pub or not ext_name:
                continue

            url = f"https://marketplace.visualstudio.com/items?itemName={pub}.{ext_name}"
            stats = {s.get("statisticName"): s.get("value", 0) for s in (ext.get("statistics") or [])}
            installs = int(stats.get("install") or 0)

            await _upsert_marketplace(
                db,
                name=display_name,
                description=(ext.get("shortDescription") or "").strip() or display_name,
                source_url=url,
                category="vscode-extension",
                tags="vscode,extension,marketplace,ai",
                platform="cursor,claude-code",
                views=installs,
            )
            total += 1

        await db.commit()
    print(f"[marketplace_crawler/vscode] upserted {total} extensions")


async def crawl_marketplace(db: AsyncSession):
    """Crawl Official MCP Registry + VS Code Marketplace."""
    async with httpx.AsyncClient(follow_redirects=True) as client:
        await _crawl_mcp_registry(client, db)
        await _crawl_vscode(client, db)
    print("[marketplace_crawler] done")
