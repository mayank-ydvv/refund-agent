import pytest
from pydantic import ValidationError

from settings import Settings


@pytest.mark.parametrize("key", ["sk_test_abc", "rk_test_abc"])
def test_accepts_test_keys(env: dict[str, str], key: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("STRIPE_SECRET_KEY", key)
    assert Settings(_env_file=None).stripe_secret_key.get_secret_value() == key


@pytest.mark.parametrize("key", ["sk_live_abc", "rk_live_abc", "abc", ""])
def test_rejects_non_test_keys(
    env: dict[str, str], key: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("STRIPE_SECRET_KEY", key)
    with pytest.raises(ValidationError, match="must be a test key"):
        Settings(_env_file=None)


def test_secrets_not_in_repr(env: dict[str, str]) -> None:
    text = repr(Settings(_env_file=None))
    for secret in ("sk_test_abc123", "whsec_abc", "shpat_abc", "llm-secret", "admin-secret"):
        assert secret not in text


def test_rejected_key_not_in_error(env: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_live_secretvalue")
    with pytest.raises(ValidationError) as exc:
        Settings(_env_file=None)
    assert "sk_live_secretvalue" not in str(exc.value)


def test_shopify_needs_token_or_client_credentials(
    env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("SHOPIFY_TOKEN")
    with pytest.raises(ValidationError, match="SHOPIFY_TOKEN"):
        Settings(_env_file=None)
    monkeypatch.setenv("SHOPIFY_CLIENT_ID", "client-id")
    monkeypatch.setenv("SHOPIFY_CLIENT_SECRET", "client-secret")
    assert Settings(_env_file=None).shopify_token is None


@pytest.mark.parametrize(
    ("raw", "origin"),
    [
        ("refund-agent-web.onrender.com", "https://refund-agent-web.onrender.com"),
        ("http://localhost:5173/", "http://localhost:5173"),
    ],
)
def test_web_origin_gets_a_scheme(
    env: dict[str, str], raw: str, origin: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WEB_ORIGIN", raw)
    assert Settings(_env_file=None).web_origin == origin
