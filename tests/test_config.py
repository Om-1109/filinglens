from pathlib import Path

import pytest

from filinglens.config import Settings


def _settings() -> Settings:
    # _env_file=None: never read the developer's real .env during tests.
    return Settings(_env_file=None)


def test_defaults_when_nothing_is_set(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FILINGLENS_DATABASE_URL", raising=False)
    monkeypatch.delenv("FILINGLENS_TEST_PDF", raising=False)

    settings = _settings()

    assert settings.database_url is None
    assert settings.test_pdf is None


def test_reads_prefixed_env_vars(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    pdf = tmp_path / "sample.pdf"
    monkeypatch.setenv("FILINGLENS_DATABASE_URL", "postgresql+psycopg://u:p@localhost:5432/db")
    monkeypatch.setenv("FILINGLENS_TEST_PDF", str(pdf))

    settings = _settings()

    assert settings.database_url == "postgresql+psycopg://u:p@localhost:5432/db"
    assert settings.test_pdf == pdf


@pytest.mark.parametrize("blank", ["", "   "])
def test_blank_values_mean_unset(monkeypatch: pytest.MonkeyPatch, blank: str) -> None:
    monkeypatch.setenv("FILINGLENS_DATABASE_URL", blank)
    monkeypatch.setenv("FILINGLENS_TEST_PDF", blank)

    settings = _settings()

    assert settings.database_url is None
    assert settings.test_pdf is None
