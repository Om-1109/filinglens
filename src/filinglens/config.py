"""Application settings, parse options and fingerprints.

Settings come from environment variables and an optional .env file. Every variable uses the
FILINGLENS_ prefix, e.g. FILINGLENS_DATABASE_URL.
"""

import hashlib
import json
from dataclasses import dataclass
from importlib.metadata import version
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from filinglens import quality

LOG_FORMAT = "%(asctime)s %(levelname)s %(message)s"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="FILINGLENS_",
        env_file=".env",
        extra="ignore",
    )

    # SQLAlchemy URL, e.g. postgresql+psycopg://user:pass@localhost:5433/filinglens.
    # Optional here; commands that need the database fail with a clear error if unset.
    database_url: str | None = None

    # Limits for one PDF. The memory limit is RAM plus swap of the parse process.
    parse_memory_limit_mb: int = Field(default=6144, gt=0)
    parse_window_timeout_s: float = Field(default=900, gt=0)
    max_pdf_mb: int = Field(default=200, gt=0)
    max_pdf_pages: int = Field(default=2000, gt=0)

    @field_validator("database_url", mode="before")
    @classmethod
    def _empty_is_none(cls, value: object) -> object:
        # `FILINGLENS_DATABASE_URL=` in .env must mean "not set", not an empty URL.
        if isinstance(value, str) and value.strip() == "":
            return None
        return value


# Hugging Face repository and commit. By itself docling takes the layout model from branch
# "main" and the table model from tag v2.3.0, and both can move.
LAYOUT_MODEL = ("docling-project/docling-layout-heron", "8f39ad3c0b4c58e9c2d2c84a38465abf757272d8")
TABLE_MODEL = ("docling-project/docling-models", "fc0f2d45e2218ea24bce5045f58a389aed16dc23")
EMBEDDING_MODEL = ("BAAI/bge-small-en-v1.5", "5c38ec7c405ec4b44b94cc5a9bb96e735b38267a")

# Raise it when a code change alters what a parsed page holds: old cache files are then unused.
PARSE_CODE_VERSION = 1


@dataclass(frozen=True, slots=True)
class ParseOptions:
    """The defaults are the owner's choice after the step 4 benchmark."""

    table_mode: Literal["accurate", "fast"] = "accurate"
    threads: int = 4
    window_pages: int = 20


def parse_fingerprint(options: ParseOptions) -> str:
    """Identify everything that decides what a parsed page holds.

    Not the thread count: the benchmark gave the same tables with 4 and 8 threads.
    """
    packages = [
        "docling",
        "docling-core",
        "docling-ibm-models",  # the table model's code
        "docling-parse",  # docling's text reader
        "opencv-python-headless",  # prepares the page images for the table model
        "pypdfium2",
        "torch",
        "torchvision",
        "transformers",  # runs the layout model
    ]
    parts = {
        "code": PARSE_CODE_VERSION,
        "models": [LAYOUT_MODEL, TABLE_MODEL],
        "tables": options.table_mode,
        "window_pages": options.window_pages,
        "box_tolerance_pt": quality.BOX_TOLERANCE_PT,  # a page with a box further out has failed
        "ocr": False,  # deferred; written out so that adding it later leaves other files valid
        "packages": {name: version(name) for name in packages},
    }
    canonical = json.dumps(parts, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()
