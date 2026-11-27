"""
Social crawler — discovers agent skills/tools from developer social platforms.

  dev.to       free public REST API, no key needed
  Bluesky      AT Protocol public search API, no key needed
  X / Twitter  requires TWITTER_BEARER_TOKEN env var (skipped if absent)
  Product Hunt requires PRODUCTHUNT_API_KEY env var (skipped if absent)
"""
from __future__ import annotations
import asyncio
import httpx
from tenacity import retry, wait_exponential, stop_after_attempt, retry_if_exception_type
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from app.config import settings
from app.models.skill import Skill

# ── dev.to ─────────────────────────────────────────────────────────────────────

DEVTO_API = "https://dev.to/api/articles"
DEVTO_TAGS = ["claudecode", "claude-code", "aiagents", "mcp", "llmtools"]
DEVTO_KEYWORDS = ["skill", "plugin", "agent", "tool", "extension", "mcp", "claude"]


@retry(
    retry=retry_if_exception_type(httpx.HTTPStatusError),
    wait=wait_exponential(multiplier=1, min=4, max=60),
    stop=stop_after_attempt(5),
)
async def _fetch_devto(client: httpx.AsyncClient, tag: str, per_page: int = 30) -> list[dict]:
    resp = await client.get(
        DEVTO_API,
        params={"tag": tag, "per_page": per_page},
        headers={"User-Agent": "skill-finder/1.0"},
        timeout=15.0,
    )
    resp.raise_for_status()
    return resp.json()


async def _crawl_devto(client: httpx.AsyncClient, db: AsyncSession):
    for i, tag in enumerate(DEVTO_TAGS):
        if i > 0:
            await asyncio.sleep(1)
        try:
            articles = await _fetch_devto(client, tag)
        except Exception as e:
            print(f"[social_crawler/devto] tag={tag!r} error: {e}")
            continue

        for article in articles:
            title = (article.get("title") or "").strip()
            url = article.get("url") or ""
            if not title or not url:
                continue

            lower = title.lower()
            desc = (article.get("description") or "").strip()
            if not any(kw in lower or kw in desc.lower() for kw in DEVTO_KEYWORDS):
                continue

            reactions = int(
                article.get("public_reactions_count")
                or article.get("positive_reactions_count")
                or 0
            )
            comments_cnt = int(article.get("comments_count") or 0)

            existing = await db.execute(select(Skill).where(Skill.source_url == url))
            row = existing.scalar_one_or_none()
            if row:
                row.likes = max(row.likes or 0, reactions)
                row.comments = max(row.comments or 0, comments_cnt)
                continue

            db.add(Skill(
                name=title[:100],
                description=desc[:300] or title,
                source="devto",
                source_url=url,
                category=tag,
                tags=f"devto,{tag},social",
                likes=reactions,
                comments=comments_cnt,
            ))
        await db.commit()


# ── Bluesky ────────────────────────────────────────────────────────────────────
# Note: public.api.bsky.app restricts unauthenticated searchPosts (403),
# while public custom Feed Generators (`app.bsky.feed.getFeed`) are open and free.

BSKY_GET_FEED_API = "https://public.api.bsky.app/xrpc/app.bsky.feed.getFeed"
BSKY_POPULAR_FEEDS_API = "https://public.api.bsky.app/xrpc/app.bsky.unspecced.getPopularFeedGenerators"
BSKY_SEED_FEEDS = [
    "at://did:plc:rz6oc7xnplnf7itvr6nmiiin/app.bsky.feed.generator/aaag7rmq3bgby",  # Anthropic & Claude Feed
    "at://did:plc:dnne5gbk6yjt4ej7as4x3ikl/app.bsky.feed.generator/claude",         # Claude
    "at://did:plc:47skrewud2vjha6o57wzzxjw/app.bsky.feed.generator/aaafr7jlsxtwi",  # LLM
]
BSKY_KEYWORDS = [
    "claude", "mcp", "skill", "agent", "plugin", "tool", "llm", "cursor",
    "codex", "gemini", "github.com", "open source", "workflow", "cli", "sdk",
]


@retry(
    retry=retry_if_exception_type(httpx.HTTPStatusError),
    wait=wait_exponential(multiplier=1, min=2, max=20),
    stop=stop_after_attempt(3),
)
async def _fetch_bsky_feed(client: httpx.AsyncClient, feed_uri: str, limit: int = 30) -> list[dict]:
    resp = await client.get(
        BSKY_GET_FEED_API,
        params={"feed": feed_uri, "limit": limit},
        headers={"User-Agent": "skill-finder/1.0"},
        timeout=15.0,
    )
    resp.raise_for_status()
    return [item.get("post") or {} for item in resp.json().get("feed", []) if item.get("post")]


async def _crawl_bluesky(client: httpx.AsyncClient, db: AsyncSession):
    feeds = list(BSKY_SEED_FEEDS)
    # Also dynamically discover top Claude/LLM feed generators
    for q in ("claude", "llm"):
        try:
            r = await client.get(
                BSKY_POPULAR_FEEDS_API,
                params={"query": q, "limit": 3},
                headers={"User-Agent": "skill-finder/1.0"},
                timeout=10.0,
            )
            if r.status_code == 200:
                for fg in r.json().get("feeds") or []:
                    uri = fg.get("uri")
                    if uri and uri not in feeds:
                        feeds.append(uri)
        except Exception:
            continue

    for i, feed_uri in enumerate(feeds):
        if i > 0:
            await asyncio.sleep(0.5)
        try:
            posts = await _fetch_bsky_feed(client, feed_uri)
        except Exception as e:
            print(f"[social_crawler/bluesky] feed={feed_uri!r} error: {e}")
            continue

        for post in posts:
            uri = post.get("uri") or ""
            record = post.get("record") or {}
            text = (record.get("text") or "").strip()
            author = post.get("author") or {}
            handle = author.get("handle") or ""
            if not text or len(text) < 25 or not uri or not handle:
                continue

            lower = text.lower()
            if not any(kw in lower for kw in BSKY_KEYWORDS):
                continue

            try:
                rkey = uri.split("/")[-1]
                url = f"https://bsky.app/profile/{handle}/post/{rkey}"
            except Exception:
                continue

            like_cnt = int(post.get("likeCount") or 0)
            repost_cnt = int(post.get("repostCount") or 0)
            reply_cnt = int(post.get("replyCount") or 0)

            existing = await db.execute(select(Skill).where(Skill.source_url == url))
            row = existing.scalar_one_or_none()
            if row:
                row.likes = max(row.likes or 0, like_cnt)
                row.forks = max(row.forks or 0, repost_cnt)
                row.comments = max(row.comments or 0, reply_cnt)
                continue

            first_line = text.splitlines()[0].strip()
            name = (first_line or text)[:90].replace("\n", " ")
            db.add(Skill(
                name=name,
                description=text[:360],
                source="bluesky",
                source_url=url,
                category="bluesky-post",
                tags="bluesky,social",
                likes=like_cnt,
                forks=repost_cnt,
                comments=reply_cnt,
            ))
        await db.commit()


# ── X / Twitter ────────────────────────────────────────────────────────────────

TWITTER_API = "https://api.twitter.com/2/tweets/search/recent"
TWITTER_QUERIES = [
    '"claude code" skill',
    '"claude agent" plugin',
    "MCP server AI tool",
]


def _twitter_bearer() -> str:
    return getattr(settings, "twitter_bearer_token", "") or ""


async def _fetch_twitter(
    client: httpx.AsyncClient, query: str, bearer: str, max_results: int = 50
) -> list[dict]:
    resp = await client.get(
        TWITTER_API,
        params={
            "query": f"{query} -is:retweet lang:en",
            "max_results": max_results,
            "tweet.fields": "author_id,public_metrics",
        },
        headers={"Authorization": f"Bearer {bearer}", "User-Agent": "skill-finder/1.0"},
        timeout=20.0,
    )
    if resp.status_code in (401, 403):
        raise PermissionError(
            f"X API returned {resp.status_code} — update TWITTER_BEARER_TOKEN in .env (requires active v2 search access)"
        )
    resp.raise_for_status()
    return resp.json().get("data") or []


async def _crawl_twitter(client: httpx.AsyncClient, db: AsyncSession):
    bearer = _twitter_bearer()
    if not bearer:
        print("[social_crawler/twitter] TWITTER_BEARER_TOKEN not set — skipping")
        return

    for i, query in enumerate(TWITTER_QUERIES):
        if i > 0:
            await asyncio.sleep(2)
        try:
            tweets = await _fetch_twitter(client, query, bearer)
        except PermissionError as e:
            print(f"[social_crawler/twitter] {e} — skipping remaining queries")
            return
        except Exception as e:
            print(f"[social_crawler/twitter] query={query!r} error: {e}")
            continue

        for tweet in tweets:
            tweet_id = tweet.get("id") or ""
            text = (tweet.get("text") or "").strip()
            if not tweet_id or not text:
                continue

            metrics = tweet.get("public_metrics") or {}
            t_likes = int(metrics.get("like_count") or 0)
            t_replies = int(metrics.get("reply_count") or 0)
            t_views = int(metrics.get("impression_count") or 0)

            url = f"https://twitter.com/i/web/status/{tweet_id}"
            existing = await db.execute(select(Skill).where(Skill.source_url == url))
            row = existing.scalar_one_or_none()
            if row:
                row.likes = max(row.likes or 0, t_likes)
                row.comments = max(row.comments or 0, t_replies)
                row.views = max(row.views or 0, t_views)
                continue

            name = text[:80].replace("\n", " ")
            db.add(Skill(
                name=name,
                description=text[:300],
                source="twitter",
                source_url=url,
                category="twitter-post",
                tags="twitter,social",
                likes=t_likes,
                comments=t_replies,
                views=t_views,
            ))
        await db.commit()


# ── Product Hunt ───────────────────────────────────────────────────────────────

PH_API = "https://api.producthunt.com/v2/api/graphql"
PH_TOPICS = ["artificial-intelligence", "developer-tools", "bots"]
PH_KEYWORDS = ["agent", "skill", "tool", "plugin", "mcp", "llm", "ai", "claude"]

_PH_QUERY = """
query($topic: String!) {
  posts(first: 20, topic: $topic, order: VOTES) {
    edges {
      node {
        name
        tagline
        url
        votesCount
        commentsCount
        topics {
          edges {
            node { slug }
          }
        }
      }
    }
  }
}
"""


def _ph_credentials() -> tuple[str, str]:
    return (
        getattr(settings, "producthunt_client_id", "") or "",
        getattr(settings, "producthunt_client_secret", "") or "",
    )


async def _ph_fetch_token(client: httpx.AsyncClient, client_id: str, client_secret: str) -> str:
    resp = await client.post(
        "https://api.producthunt.com/v2/oauth/token",
        json={
            "client_id": client_id,
            "client_secret": client_secret,
            "grant_type": "client_credentials",
        },
        timeout=15.0,
    )
    resp.raise_for_status()
    return resp.json().get("access_token", "")


@retry(
    retry=retry_if_exception_type(httpx.HTTPStatusError),
    wait=wait_exponential(multiplier=1, min=4, max=60),
    stop=stop_after_attempt(5),
)
async def _fetch_ph(client: httpx.AsyncClient, topic: str, token: str) -> list[dict]:
    resp = await client.post(
        PH_API,
        json={"query": _PH_QUERY, "variables": {"topic": topic}},
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": "skill-finder/1.0",
        },
        timeout=20.0,
    )
    resp.raise_for_status()
    edges = (resp.json().get("data", {}).get("posts", {}).get("edges") or [])
    return [e["node"] for e in edges if e.get("node")]


async def _crawl_producthunt(client: httpx.AsyncClient, db: AsyncSession):
    client_id, client_secret = _ph_credentials()
    if not client_id or not client_secret:
        print("[social_crawler/producthunt] PRODUCTHUNT_CLIENT_ID/SECRET not set — skipping")
        return

    try:
        token = await _ph_fetch_token(client, client_id, client_secret)
    except Exception as e:
        print(f"[social_crawler/producthunt] token fetch error: {e}")
        return
    if not token:
        print("[social_crawler/producthunt] empty token — skipping")
        return

    for i, topic in enumerate(PH_TOPICS):
        if i > 0:
            await asyncio.sleep(2)
        try:
            posts = await _fetch_ph(client, topic, token)
        except Exception as e:
            print(f"[social_crawler/producthunt] topic={topic!r} error: {e}")
            continue

        for post in posts:
            url = post.get("url") or ""
            name = (post.get("name") or "").strip()
            tagline = (post.get("tagline") or "").strip()
            if not url or not name:
                continue

            lower = (name + " " + tagline).lower()
            if not any(kw in lower for kw in PH_KEYWORDS):
                continue

            votes = int(post.get("votesCount") or 0)
            ph_comments = int(post.get("commentsCount") or 0)

            existing = await db.execute(select(Skill).where(Skill.source_url == url))
            row = existing.scalar_one_or_none()
            if row:
                row.likes = max(row.likes or 0, votes)
                row.comments = max(row.comments or 0, ph_comments)
                continue

            slug_tags = [
                e.get("node", {}).get("slug", "")
                for e in (post.get("topics", {}).get("edges") or [])
                if e.get("node")
            ]

            db.add(Skill(
                name=name[:100],
                description=tagline[:300],
                source="producthunt",
                source_url=url,
                category=f"producthunt-{topic}",
                tags=f"producthunt,{','.join(slug_tags[:5])},social",
                likes=votes,
                comments=ph_comments,
            ))
        await db.commit()


# ── main entry point ───────────────────────────────────────────────────────────

async def crawl_social(db: AsyncSession):
    """Crawl developer social platforms for agent skills."""
    async with httpx.AsyncClient(follow_redirects=True) as client:
        await _crawl_devto(client, db)
        await _crawl_bluesky(client, db)
        await _crawl_twitter(client, db)
        await _crawl_producthunt(client, db)
    print("[social_crawler] done")
