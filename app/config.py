from pydantic_settings import BaseSettings
from pathlib import Path


class Settings(BaseSettings):
    app_name: str = "skill-finder"
    db_path: str = "data/skills.db"
    embedding_backend: str = "local"          # "local" | "openai"
    embedding_model: str = "all-MiniLM-L6-v2" # used when backend=local
    openai_api_key: str = ""                   # used when backend=openai
    github_token: str = ""                     # for GitHub crawler (optional but raises rate limit)
    youtube_api_key: str = ""                  # for YouTube crawler (optional; skipped if empty)
    twitter_bearer_token: str = ""             # for social_crawler Twitter (optional; skipped if empty)
    producthunt_client_id: str = ""            # for social_crawler Product Hunt OAuth2
    producthunt_client_secret: str = ""        # for social_crawler Product Hunt OAuth2
    reddit_client_id: str = ""                 # for reddit_crawler OAuth2 (optional; free at reddit.com/prefs/apps)
    reddit_client_secret: str = ""             # for reddit_crawler OAuth2
    index_path: str = "data/faiss.index"
    host: str = "0.0.0.0"
    port: int = 5002
    daily_pick_count: int = 8                  # number of interesting skills shown per day
    daily_schedule_hour: int = 8               # daily auto-crawl & refresh hour (local time)
    daily_schedule_minute: int = 0             # daily auto-crawl & refresh minute
    daily_auto_crawl: bool = True              # whether daily schedule also crawls fresh sources

    class Config:
        env_file = ".env"
        env_file_encoding = "utf-8"
        extra = "ignore"


settings = Settings()
