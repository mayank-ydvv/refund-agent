"""Shared configuration, read from environment variables (and `.env` in development)."""

from typing import Literal, Self

from pydantic import SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

TEST_KEY_PREFIXES = ("sk_test_", "rk_test_")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)

    database_url: str
    stripe_secret_key: SecretStr
    stripe_webhook_secret: SecretStr
    shopify_store: str
    shopify_token: SecretStr | None = None  # static Admin API token, or:
    shopify_client_id: str | None = None  # Dev Dashboard app, client credentials grant
    shopify_client_secret: SecretStr | None = None
    shopify_api_version: str = "2026-10"
    llm_provider: Literal["anthropic", "openai", "groq", "gemini"] = "anthropic"
    llm_model: str = "claude-haiku-5-5"
    llm_api_key: SecretStr
    admin_api_key: SecretStr
    langsmith_api_key: SecretStr | None = None
    currency: str = "inr"
    web_origin: str = "http://localhost:5173"  # the only origin allowed to call the API (CORS)

    @field_validator("stripe_secret_key")
    @classmethod
    def require_test_key(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().startswith(TEST_KEY_PREFIXES):
            raise ValueError("STRIPE_SECRET_KEY must be a test key (sk_test_ or rk_test_)")
        return value

    @field_validator("web_origin")
    @classmethod
    def origin_with_scheme(cls, value: str) -> str:
        """Render passes a bare host (`x.onrender.com`); a CORS origin needs the scheme."""
        value = value.rstrip("/")
        return value if "://" in value else f"https://{value}"

    @model_validator(mode="after")
    def require_shopify_auth(self) -> Self:
        if self.shopify_token is None and not (
            self.shopify_client_id and self.shopify_client_secret
        ):
            raise ValueError("set SHOPIFY_TOKEN, or SHOPIFY_CLIENT_ID and SHOPIFY_CLIENT_SECRET")
        return self
