"""Service configuration from environment variables (secrets never live in the repo or DB)."""

from __future__ import annotations

import logging

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

log = logging.getLogger(__name__)


class Settings(BaseSettings):
    # env_ignore_empty: `OWNER_ID=` left blank on the first run means "not set", not a parse error.
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore", env_ignore_empty=True)

    # Telegram
    bot_token: str = ""
    owner_id: int | None = None
    planner_chat_id: int | None = None
    allowed_users: str = ""
    # A chat with groupmates: anyone there gets the study layer only, never the owner's data.
    group_chat_id: int | None = None

    # Storage / time
    tz: str = "Europe/Moscow"
    db_path: str = "data/planner.db"
    data_dir: str = "data"

    paid_provider: str = "gigachat"
    paid_daily_limit: int = 300

    anthropic_api_key: str | None = None
    parse_model: str = "claude-haiku-5-5"
    review_model: str = "claude-sonnet-5-5"

    # Sber GigaChat (free Freemium tier for individuals, works from Russia; key from developers.sber.ru)
    gigachat_auth_key: str | None = None
    gigachat_scope: str = "GIGACHAT_API_PERS"
    gigachat_model: str = "GigaChat-3-Ultra"
    gigachat_review_model: str = "GigaChat-3-Ultra"
    gigachat_fallback_models: str = "GigaChat-2-Max,GigaChat-2-Pro"  # used when a model's token pool runs dry
    gigachat_base_url: str = "https://api.giga.chat/v1"
    gigachat_ca_bundle: str | None = None  # default: bundled Russian Trusted Root CA

    free_chain: str = "groq,openrouter,gemini,paid"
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
    # my.itmo.ru (ITMO.ID): typed by the owner into .env on the server; tokens go to data/itmo_tokens.json
    itmo_username: str | None = None
    itmo_password: str | None = None
    course_site_email: str | None = None
    course_site_password: str | None = None
    calendar_name: str = "Planner"

    # Mail (IMAP read-only). Comma-separated, passwords in the same order.
    mail_accounts: str = ""
    mail_app_passwords: str = ""
    imap_host: str = "imap.gmail.com"

    # Speech to text on the server
    whisper_model: str = "small"
    whisper_compute_type: str = "int8"

    @model_validator(mode="after")
    def _only_a_real_group_chat(self) -> Settings:
        """GROUP_CHAT_ID must be a group of its own: the planner's id would hand the whole plan to the group's gate
        (everyone allowed, nothing parsed), a private chat (a positive id) the owner's chat with the bot."""
        wrong = self.group_chat_id is not None and (self.group_chat_id == self.planner_chat_id
                                                    or self.group_chat_id > 0)
        if wrong:
            log.warning("GROUP_CHAT_ID %s is the planner group or a private chat, not a chat with groupmates: ignored",
                        self.group_chat_id)
            self.group_chat_id = None
        return self

    @property
    def calendar_configured(self) -> bool:
        return bool(self.icloud_username and self.icloud_app_password)

    @property
    def guest_ids(self) -> set[int]:
        ids = {int(x) for x in self.allowed_users.replace(" ", "").split(",") if x.lstrip("-").isdigit()}
        return ids - {self.owner_id} if self.owner_id is not None else ids

    @property
    def setup_mode(self) -> bool:
        """Owner not configured yet: the bot only answers /whoami."""
        return self.owner_id is None
