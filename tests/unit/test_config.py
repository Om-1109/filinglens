import os
import re
from importlib.metadata import version
from pathlib import Path

import pytest

from filinglens.config import ParseOptions, Settings, parse_fingerprint
from filinglens.pipeline import index_fingerprint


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


def test_the_limits_of_a_parse_can_be_set(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FILINGLENS_PARSE_MEMORY_LIMIT_MB", "4096")

    assert _settings().parse_memory_limit_mb == 4096
    monkeypatch.delenv("FILINGLENS_PARSE_MEMORY_LIMIT_MB")
    assert _settings().parse_memory_limit_mb == 6144


def test_the_parse_fingerprint_changes_with_everything_that_changes_a_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = [parse_fingerprint(ParseOptions())]
    assert parse_fingerprint(ParseOptions(threads=8)) == seen[0]

    seen.append(parse_fingerprint(ParseOptions(table_mode="fast")))
    seen.append(parse_fingerprint(ParseOptions(window_pages=10)))
    for name, value in [
        ("config.PARSE_CODE_VERSION", 2),
        ("config.LAYOUT_MODEL", ("fake/layout", "0" * 40)),
        ("config.TABLE_MODEL", ("fake/tables", "0" * 40)),
        ("config.version", lambda package: "9.9"),
        ("quality.BOX_TOLERANCE_PT", 3.0),  # parsing drops a page with a box further out
    ]:
        with monkeypatch.context() as patch:
            patch.setattr(f"filinglens.{name}", value)
            seen.append(parse_fingerprint(ParseOptions()))

    # A new version of any library that reads the PDF or runs a model.
    monkeypatch.setattr("filinglens.config.version", lambda package: "old")
    seen.append(parse_fingerprint(ParseOptions()))
    for package in [
        "docling",
        "docling-core",
        "docling-ibm-models",
        "docling-parse",
        "opencv-python-headless",
        "pypdfium2",
        "torch",
        "torchvision",
        "transformers",
    ]:
        with monkeypatch.context() as patch:
            patch.setattr(
                "filinglens.config.version", lambda p, new=package: "new" if p == new else "old"
            )
            seen.append(parse_fingerprint(ParseOptions()))

    assert len(set(seen)) == len(seen)
    assert all(len(fingerprint) == 64 for fingerprint in seen)


def test_the_pipeline_fingerprint_changes_with_everything_that_changes_a_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = [index_fingerprint(ParseOptions())]
    assert index_fingerprint(ParseOptions(threads=8)) == seen[0]

    seen.append(index_fingerprint(ParseOptions(window_pages=10)))
    for name, value in [
        ("chunking.MAX_TOKENS", 400),
        ("chunking.LEAD_TOKENS", 10),
        ("tables.INDENT_PT", 4.0),
        ("printed.WORD_GAP_PT", 6.0),
        ("quality.MIN_NUMERIC_RECALL", 0.9),
        ("pipeline.INDEX_CODE_VERSION", 2),
        ("pipeline.EMBEDDING_MODEL", ("fake/model", "0" * 40)),
        ("pipeline.version", lambda p: "9.9" if p == "sentence-transformers" else version(p)),
        ("pipeline.version", lambda p: "9.9" if p == "tokenizers" else version(p)),
    ]:
        with monkeypatch.context() as patch:
            patch.setattr(f"filinglens.{name}", value)
            seen.append(index_fingerprint(ParseOptions()))

    assert len(set(seen)) == len(seen)
    assert all(len(fingerprint) == 64 for fingerprint in seen)


def test_the_example_settings_load_with_every_line_switched_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in list(os.environ):
        if name.startswith("FILINGLENS_"):
            monkeypatch.delenv(name)
    example = Path(__file__).parents[2].joinpath(".env.example").read_text()
    switched_on, count = re.subn(r"^# (?=FILINGLENS_)", "", example, flags=re.MULTILINE)
    assert count == 4
    env = tmp_path / ".env"
    env.write_text(switched_on)

    # The example shows the defaults.
    settings = Settings(_env_file=env)
    assert settings.database_url is not None
    assert settings.model_copy(update={"database_url": None}) == Settings(_env_file=None)
