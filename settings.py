"""Shared configuration, read from environment variables (and `.env` in development)."""

from typing import Literal

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

TEST_KEY_PREFIXES = ("sk_test_", "rk_test_")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)

    database_url: str
    stripe_secret_key: SecretStr
    stripe_webhook_secret: SecretStr
    shopify_store: str
    shopify_token: SecretStr
    shopify_api_version: str = "2025-01"
    llm_provider: Literal["openai", "anthropic", "groq"] = "openai"
    llm_model: str
    llm_api_key: SecretStr
    admin_api_key: SecretStr
    langsmith_api_key: SecretStr | None = None
    currency: str = "inr"

    @field_validator("stripe_secret_key")
    @classmethod
    def require_test_key(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().startswith(TEST_KEY_PREFIXES):
            raise ValueError("STRIPE_SECRET_KEY must be a test key (sk_test_ or rk_test_)")
        return value
