import pytest

from filinglens.config import Settings


def _settings() -> Settings:
    # _env_file=None: never read the developer's real .env during tests.
    return Settings(_env_file=None)


def test_defaults_when_nothing_is_set(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FILINGLENS_DATABASE_URL", raising=False)

    settings = _settings()

    assert settings.database_url is None


def test_reads_prefixed_env_vars(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FILINGLENS_DATABASE_URL", "postgresql+psycopg://u:p@localhost:5432/db")

    settings = _settings()

    assert settings.database_url == "postgresql+psycopg://u:p@localhost:5432/db"


@pytest.mark.parametrize("blank", ["", "   "])
def test_blank_values_mean_unset(monkeypatch: pytest.MonkeyPatch, blank: str) -> None:
    monkeypatch.setenv("FILINGLENS_DATABASE_URL", blank)

    settings = _settings()

    assert settings.database_url is None
