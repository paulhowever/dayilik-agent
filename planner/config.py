"""Service configuration from environment variables (secrets never live in the repo or DB)."""

from __future__ import annotations

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # env_ignore_empty: `OWNER_ID=` left blank on the first run means "not set", not a parse error.
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore", env_ignore_empty=True)

    # Telegram
    bot_token: str = ""
    owner_id: int | None = None
    planner_chat_id: int | None = None
    rhythm_chat_id: int | None = None

    # Storage / time
    tz: str = "Europe/Moscow"
    db_path: str = "data/planner.db"
    data_dir: str = "data"

    parse_model: str = "claude-haiku-5-5"
    review_model: str = "claude-sonnet-5-5"
    paid_daily_limit: int = 300

    free_chain: str = "groq,openrouter,gemini,anthropic"
    groq_api_key: str | None = None
    groq_model: str = "openai/gpt-oss-120b"
    openrouter_api_key: str | None = None
    openrouter_model: str = "openai/gpt-oss-20b:free"
    gemini_api_key: str | None = None
    gemini_model: str = "gemini-2.5-flash"
    cloudflare_account_id: str | None = None
    cloudflare_api_token: str | None = None
    cloudflare_model: str = "@cf/meta/llama-3.3-70b-instruct-fp8-fast"

    # iCloud CalDAV
    caldav_url: str = "https://caldav.icloud.com"
    icloud_username: str | None = None
    icloud_app_password: str | None = None
    calendar_name: str = "Planner"

    # Mail (IMAP read-only). Comma-separated, passwords in the same order.
    mail_accounts: str = ""
    mail_app_passwords: str = ""
    imap_host: str = "imap.gmail.com"

    # Speech to text on the server
    whisper_model: str = "small"
    whisper_compute_type: str = "int8"

    @property
    def calendar_configured(self) -> bool:
        return bool(self.icloud_username and self.icloud_app_password)

    @property
    def setup_mode(self) -> bool:
        """Owner not configured yet: the bot only answers /whoami."""
        return self.owner_id is None
