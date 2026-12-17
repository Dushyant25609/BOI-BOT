from functools import lru_cache

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    discord_bot_token: SecretStr = SecretStr("")
    discord_allowed_user_ids: str = ""
    discord_guild_id: str = ""

    openai_api_key: SecretStr = SecretStr("")
    openai_base_url: str = ""
    openai_model: str = "gpt-6.3-astra"

    database_url: str = "postgresql+asyncpg://assistant:change-me@localhost:5432/assistant"
    assistant_timezone: str = "Asia/Kolkata"
    log_level: str = "INFO"

    gmail_enabled: bool = False
    gmail_mcp_url: str = "https://gmailmcp.googleapis.com/mcp/v1"
    gmail_oauth_client_id: str = ""
    gmail_oauth_client_secret: SecretStr = SecretStr("")
    gmail_oauth_redirect_uri: str = "http://localhost:8765/oauth/callback"
    gmail_oauth_scopes: str = (
        "https://www.googleapis.com/auth/gmail.readonly "
        "https://www.googleapis.com/auth/gmail.compose"
    )
    gmail_approval_timeout_seconds: int = 600
    gmail_oauth_timeout_seconds: int = 600

    @field_validator("discord_allowed_user_ids")
    @classmethod
    def validate_allowed_users(cls, value: str) -> str:
        ids = [item.strip() for item in value.split(",") if item.strip()]
        if not all(item.isdigit() for item in ids):
            raise ValueError("DISCORD_ALLOWED_USER_IDS must contain numeric Discord IDs.")
        return ",".join(ids)

    @property
    def allowed_discord_user_ids(self) -> set[int]:
        return {int(item) for item in self.discord_allowed_user_ids.split(",")}


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
