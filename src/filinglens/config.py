"""Application settings, read from environment variables and an optional .env file.

Every variable uses the FILINGLENS_ prefix, e.g. FILINGLENS_DATABASE_URL.
"""

from pathlib import Path

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="FILINGLENS_",
        env_file=".env",
        extra="ignore",
    )

    # SQLAlchemy URL, e.g. postgresql+psycopg://user:pass@localhost:5432/filinglens.
    # Optional here; commands that need the database fail with a clear error if unset.
    database_url: str | None = None

    # Optional real filing PDF for the slow real-PDF test. Unset or empty means skip it.
    test_pdf: Path | None = None

    @field_validator("database_url", "test_pdf", mode="before")
    @classmethod
    def _empty_is_none(cls, value: object) -> object:
        # `FILINGLENS_TEST_PDF=` in .env must mean "not set", not Path("") == cwd.
        if isinstance(value, str) and value.strip() == "":
            return None
        return value
