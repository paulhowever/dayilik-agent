"""Service configuration from environment variables (secrets never live in the repo or DB)."""

from __future__ import annotations

import ipaddress
import logging
import re
from dataclasses import dataclass

import httpx
from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

log = logging.getLogger(__name__)


# names that no public DNS resolves; a name of one label (a docker compose service) starts with a letter, for
# a bare number is an IP address to a resolver
_PRIVATE_SUFFIXES = (".localhost", ".local", ".internal", ".home.arpa")
_ONE_LABEL = re.compile(r"[a-z_][a-z0-9_-]*")


def safe_base_url(url: str) -> bool:
    """https anywhere; plain http only where the text stays on this machine or in a private network."""
    try:
        parts = httpx.URL(url)  # the parser that will send the request
    except httpx.InvalidURL:
        return False
    host = parts.host.rstrip(".")
    if not host or parts.scheme not in ("http", "https"):
        return False
    if parts.scheme == "https":
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return host == "localhost" or host.endswith(_PRIVATE_SUFFIXES) or _ONE_LABEL.fullmatch(host) is not None
    return (getattr(ip, "ipv4_mapped", None) or ip).is_private


@dataclass(frozen=True)
class Owner:
    """The one person the bot works for and his two chats, read in one place (a multi-user mode would make this
    per update instead of per process)."""

    id: int | None  # OWNER_ID; his private chat with the bot has the same id
    chat_id: int | None  # PLANNER_CHAT_ID: the forum group with his plan topics

    @property
    def dm_chat(self) -> int | None:
        """His private chat with the bot (where requested pings go)."""
        return self.id

    def is_owner(self, user_id: int | None) -> bool:
        return self.id is not None and user_id == self.id

    def in_planner(self, chat_id: int | None) -> bool:
        return self.chat_id is not None and chat_id == self.chat_id

    @property
    def chats(self) -> tuple[int, ...]:
        """His chats with the bot that are set: the private chat and the planner group."""
        return tuple(sorted({c for c in (self.id, self.chat_id) if c is not None}))

    def owns_chat(self, chat_id: int | None) -> bool:
        return chat_id is not None and chat_id in self.chats


class Settings(BaseSettings):
    # env_ignore_empty: `OWNER_ID=` left blank on the first run means "not set", not a parse error.
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore", env_ignore_empty=True)

    # Telegram
    bot_token: str = ""
    owner_id: int | None = None
    planner_chat_id: int | None = None
    # Old guests, comma-separated user ids: turned into requests for the owner once at start
    # (planner/services/access); everyone else asks with /start.
    allowed_users: str = ""
    # A chat with groupmates: anyone there gets the study layer only, never the owner's data.
    group_chat_id: int | None = None
    # The instance's packs (planner/packs), comma-separated: itmo, sport, money, owner; the core always comes.
    # Empty: every pack.
    packs: str = ""

    # Storage / time
    tz: str = "Europe/Moscow"
    # The base before the move to data/users/<OWNER_ID>/planner.db (planner/storage.py): only read once, to move it.
    # The bases in use are always under data_dir.
    db_path: str = "data/planner.db"
    data_dir: str = "data"

    # LLM: the chain of providers for text and aggregates alike (names, comma-separated, the first is primary).
    # A name without a key is skipped; none left: every provider that has a key. A daily ceiling of calls.
    # Names: anthropic, gigachat, openai.
    llm_order: str = "gigachat"
    paid_daily_limit: int = 300

    # Anthropic Claude (api key from platform.claude.com; a card of a supported country, prepaid credits)
    anthropic_api_key: str | None = None
    anthropic_model: str = "claude-haiku-5-5"  # behind a gateway the id carries a prefix: see ANTHROPIC_BASE_URL
    # Weekly calls on portfolio shares: the model that writes them and a cheaper shadow
    # that answers the same input unseen, for a blind comparison (/calls сравни); empty shadow: none
    calls_model: str = "claude-sonnet-5-5"
    calls_shadow_model: str = "claude-haiku-5-5"
    anthropic_base_url: str | None = None  # e.g. https://ai-gateway.vercel.sh (no /v1); empty: api.anthropic.com

    # Sber GigaChat (free Freemium tier for individuals, works from Russia; key from developers.sber.ru)
    gigachat_auth_key: str | None = None
    gigachat_scope: str = "GIGACHAT_API_PERS"
    gigachat_model: str = "GigaChat-3-Ultra"
    gigachat_review_model: str = "GigaChat-3-Ultra"
    gigachat_fallback_models: str = "GigaChat-2-Max,GigaChat-2-Pro"  # used when a model's token pool runs dry
    gigachat_base_url: str = "https://api.giga.chat/v1"
    gigachat_ca_bundle: str | None = None  # default: bundled Russian Trusted Root CA

    # A server with OpenAI's chat completions (Ollama, vLLM, LM Studio, OpenAI): skipped without an address and a
    # model name. The address has /v1; plain http only to a local or private host.
    openai_base_url: str | None = None
    openai_api_key: str | None = None  # a local server needs none
    openai_model: str | None = None
    openai_timeout: float = 60.0  # seconds; a whole call ends at llm/base.CALL_DEADLINE whatever this says
    openai_images: bool = False  # on only for a model that sees pictures

    # iCloud CalDAV
    caldav_url: str = "https://caldav.icloud.com"
    icloud_username: str | None = None
    icloud_app_password: str | None = None
    # my.itmo.ru (ITMO.ID): typed by the owner into .env on the server; tokens go to data/itmo_tokens.json
    itmo_username: str | None = None
    itmo_password: str | None = None
    # a course site (homework): typed by the owner; the session goes to data/course_site_session.json
    course_site_email: str | None = None
    course_site_password: str | None = None
    calendar_name: str = "Planner"
    # T-Invest: a READ-ONLY token typed by the owner; a token that can trade is
    # refused. Empty: no broker, /portfolio is the hand-typed positions only.
    tinvest_token: str = ""
    # GitHub, read-only fine-grained token of this repo (the one deploy/autoupdate.sh reads for CI): «Задачи» of the
    # owner's «Админка» read the open PRs and issues with it, in GITHUB_REPO
    # («owner/name»). Either empty: no such block.
    github_ci_token: str = ""
    github_repo: str = ""

    # Mail (IMAP read-only). Comma-separated, passwords in the same order.
    mail_accounts: str = ""
    mail_app_passwords: str = ""
    imap_host: str = "imap.gmail.com"

    # Mini App (planner/webapp): off at port 0; the address Telegram opens, else a quick tunnel's
    webapp_host: str = "127.0.0.1"
    webapp_port: int = 0
    webapp_url: str = ""
    webapp_tunnel: str = ""  # cloudflared's metrics address for GET /quicktunnel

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

    @model_validator(mode="after")
    def _only_a_safe_model_address(self) -> Settings:
        """His text goes to OPENAI_BASE_URL: an address that would carry it in the open is as none at all."""
        if self.openai_base_url and not safe_base_url(self.openai_base_url):
            log.warning("OPENAI_BASE_URL is ignored: https, or http to a local or private host only")
            self.openai_base_url = None
        return self

    @property
    def owner(self) -> Owner:
        return Owner(self.owner_id, self.planner_chat_id)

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
