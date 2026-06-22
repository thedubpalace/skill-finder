"""Shared in-memory crawl progress. Reset on each run. Keyed by crawler group."""
from __future__ import annotations
from dataclasses import dataclass
from typing import Literal

CrawlStatus = Literal["idle", "running", "done", "error"]

_CRAWLER_KEYS = [
    "github", "marketplace", "hn", "npm", "pypi",
    "reddit", "youtube", "social", "skillsllm", "extras", "web_skills",
]


@dataclass
class _GroupState:
    key: str
    status: CrawlStatus = "idle"
    error: str = ""


_groups: dict[str, _GroupState] = {}
_running: bool = False


def reset():
    global _groups, _running
    _running = True
    _groups = {k: _GroupState(key=k) for k in _CRAWLER_KEYS}


def mark_running(key: str):
    if key in _groups:
        _groups[key].status = "running"


def mark_done(key: str):
    if key in _groups:
        _groups[key].status = "done"
        _groups[key].error = ""


def mark_error(key: str, error: str = ""):
    if key in _groups:
        _groups[key].status = "error"
        _groups[key].error = str(error)[:200]


def finish():
    global _running
    _running = False


def is_running() -> bool:
    return _running


def get_group_status(key: str) -> CrawlStatus:
    return _groups.get(key, _GroupState(key=key)).status


def get_group_error(key: str) -> str:
    return _groups.get(key, _GroupState(key=key)).error


def all_statuses() -> dict[str, dict]:
    return {k: {"status": g.status, "error": g.error} for k, g in _groups.items()}
