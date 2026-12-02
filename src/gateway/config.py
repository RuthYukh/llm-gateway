from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+asyncpg://gateway:gateway@localhost:5432/gateway"

    # Upstream provider credentials. If unset, the Anthropic SDK falls back to its own
    # credential resolution (ANTHROPIC_API_KEY env var, `ant auth login` profile, ...).
    anthropic_api_key: str | None = None
    upstream_timeout_s: float = 600.0
    upstream_max_retries: int = 2
