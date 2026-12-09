import pytest
from pydantic import ValidationError

from settings import Settings


@pytest.mark.parametrize("key", ["sk_test_abc", "rk_test_abc"])
def test_accepts_test_keys(env: dict[str, str], key: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("STRIPE_SECRET_KEY", key)
    assert Settings(_env_file=None).stripe_secret_key.get_secret_value() == key  # type: ignore[call-arg]


@pytest.mark.parametrize("key", ["sk_live_abc", "rk_live_abc", "abc", ""])
def test_rejects_non_test_keys(
    env: dict[str, str], key: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("STRIPE_SECRET_KEY", key)
    with pytest.raises(ValidationError, match="must be a test key"):
        Settings(_env_file=None)  # type: ignore[call-arg]


def test_secrets_not_in_repr(env: dict[str, str]) -> None:
    text = repr(Settings(_env_file=None))  # type: ignore[call-arg]
    for secret in ("sk_test_abc123", "whsec_abc", "shpat_abc", "llm-secret", "admin-secret"):
        assert secret not in text


def test_rejected_key_not_in_error(env: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_live_secretvalue")
    with pytest.raises(ValidationError) as exc:
        Settings(_env_file=None)  # type: ignore[call-arg]
    assert "sk_live_secretvalue" not in str(exc.value)
