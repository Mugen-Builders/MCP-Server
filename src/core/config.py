from functools import lru_cache
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import Field, computed_field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def normalize_database_url_for_async(url: str) -> str:
    u = url.strip()
    if u.startswith("postgres://"):
        u = "postgresql://" + u[len("postgres://") :]
    if u.startswith("postgresql://") and not u.startswith("postgresql+"):
        u = "postgresql+asyncpg://" + u[len("postgresql://") :]

    # SQLAlchemy's asyncpg dialect forwards URL query params as kwargs to
    # asyncpg's connect(). asyncpg.connect() accepts `ssl` but not `sslmode`,
    # so rename sslmode→ssl while keeping the value as a valid SSLMode string
    # (disable, allow, prefer, require, verify-ca, verify-full).
    if u.startswith("postgresql+asyncpg://"):
        parsed = urlsplit(u)
        query = parse_qsl(parsed.query, keep_blank_values=True)
        if any(key == "sslmode" for key, _ in query):
            query = [
                ("ssl", value) if key == "sslmode" else (key, value)
                for key, value in query
            ]
            u = urlunsplit((
                parsed.scheme,
                parsed.netloc,
                parsed.path,
                urlencode(query, doseq=True),
                parsed.fragment,
            ))
    return u


# libpq URL options that asyncpg.connect() does not accept as keyword arguments.
_ASYNCPG_RENAMED_OPTIONS = {"connect_timeout": "timeout"}
_ASYNCPG_DROPPED_OPTIONS = {"channel_binding"}  # asyncpg has no channel-binding setting
_ASYNCPG_SERVER_SETTINGS = {"application_name"}  # passed as server_settings instead


def split_asyncpg_url(url: str) -> tuple[str, dict]:
    """Split a normalized asyncpg URL into (url, connect_args) asyncpg can actually use.

    Hosted Postgres providers hand out libpq URLs (e.g. Neon's `sslmode=require&channel_binding=require`).
    SQLAlchemy forwards every query option to asyncpg.connect() as a keyword argument, and asyncpg rejects
    the libpq-only ones, so every query would fail while the process looked healthy.
    """
    parsed = urlsplit(url)
    connect_args: dict = {}
    server_settings: dict[str, str] = {}
    kept: list[tuple[str, str]] = []
    for key, value in parse_qsl(parsed.query, keep_blank_values=True):
        if key in _ASYNCPG_DROPPED_OPTIONS:
            continue
        if key in _ASYNCPG_SERVER_SETTINGS:
            server_settings[key] = value
        elif key in _ASYNCPG_RENAMED_OPTIONS:
            connect_args[_ASYNCPG_RENAMED_OPTIONS[key]] = float(value)
        else:
            kept.append((key, value))
    if server_settings:
        connect_args["server_settings"] = server_settings
    clean = urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urlencode(kept, doseq=True), parsed.fragment))
    return clean, connect_args


class Settings(BaseSettings):
    app_name: str = Field(default="Cartesi Knowledge MCP Server", alias="APP_NAME")
    app_env: str = Field(default="development", alias="APP_ENV")
    app_host: str = Field(default="0.0.0.0", alias="APP_HOST")
    app_port: int = Field(default=8000, alias="APP_PORT")
    app_log_level: str = Field(default="INFO", alias="APP_LOG_LEVEL")
    mcp_base_url: str = Field(default="http://localhost:8000/mcp", alias="MCP_BASE_URL")
    database_url: str = Field(
        default="postgresql+asyncpg://postgres:postgres@localhost:5432/cartesi_mcp",
        alias="DATABASE_URL",
    )
    max_page_size: int = Field(default=50, alias="MAX_PAGE_SIZE")
    db_pool_size: int = Field(default=5, alias="DB_POOL_SIZE")
    db_max_overflow: int = Field(default=10, alias="DB_MAX_OVERFLOW")
    db_pool_timeout: int = Field(default=30, alias="DB_POOL_TIMEOUT")
    db_pool_recycle: int = Field(default=1800, alias="DB_POOL_RECYCLE")
    # Client-side cap on one statement, so a slow query cannot hold a pooled connection indefinitely.
    db_command_timeout: float = Field(default=15.0, alias="DB_COMMAND_TIMEOUT")
    # Stored as raw strings so pydantic-settings does not attempt JSON-decoding.
    # Use the computed properties extra_allowed_hosts / extra_allowed_origins for the parsed lists.
    extra_allowed_hosts_raw: str = Field(default="", alias="EXTRA_ALLOWED_HOSTS")
    extra_allowed_origins_raw: str = Field(default="", alias="EXTRA_ALLOWED_ORIGINS")

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    @field_validator("database_url", mode="before")
    @classmethod
    def _normalize_database_url(cls, v: object) -> object:
        if not isinstance(v, str):
            return v
        return normalize_database_url_for_async(v)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def extra_allowed_hosts(self) -> list[str]:
        return [h.strip() for h in self.extra_allowed_hosts_raw.split(",") if h.strip()]

    @computed_field  # type: ignore[prop-decorator]
    @property
    def extra_allowed_origins(self) -> list[str]:
        return [o.strip() for o in self.extra_allowed_origins_raw.split(",") if o.strip()]


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
