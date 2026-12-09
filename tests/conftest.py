from pathlib import Path

import pytest

import agent.nodes
from tests.fakes import PI, FakeRepo

TEST_ENV = {
    "DATABASE_URL": "postgresql://refund:refund@localhost:5432/refund",
    "STRIPE_SECRET_KEY": "sk_test_abc123",
    "STRIPE_WEBHOOK_SECRET": "whsec_abc",
    "SHOPIFY_STORE": "dev.myshopify.com",
    "SHOPIFY_TOKEN": "shpat_abc",
    "LLM_MODEL": "small-model",
    "LLM_API_KEY": "llm-secret",
    "ADMIN_API_KEY": "admin-secret",
}


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, str]:
    """Isolated env: known variables only, and a cwd with no `.env` file."""
    monkeypatch.chdir(tmp_path)
    for key, value in TEST_ENV.items():
        monkeypatch.setenv(key, value)
    return dict(TEST_ENV)


@pytest.fixture
def fake_repo(monkeypatch: pytest.MonkeyPatch) -> FakeRepo:
    """Swap db.repo inside the nodes for an in-memory one; order 1004 has a payment."""
    fake = FakeRepo(payments={"1004": PI})
    monkeypatch.setattr(agent.nodes, "repo", fake)
    return fake
