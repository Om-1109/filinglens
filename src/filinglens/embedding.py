"""The embedding model bge-small-en-v1.5: on the CPU, and from a local copy only."""

import shutil
import tempfile
from copy import deepcopy
from pathlib import Path

from sentence_transformers import SentenceTransformer

from filinglens.config import EMBEDDING_MODEL

MODELS_DIR = Path("data/cache/models")


def local_model(models_dir: Path = MODELS_DIR) -> Path:
    """Return the folder with the model, downloading it the first time.

    Its name holds the commit, so a changed pin never loads an old copy.
    """
    repo, commit = EMBEDDING_MODEL
    folder = models_dir / f"{repo.rpartition('/')[2]}-{commit[:8]}"
    if not folder.exists():
        models_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=models_dir) as temp:
            SentenceTransformer(repo, revision=commit, cache_folder=temp, device="cpu")
            # The files as published. model.save() would rewrite the tokenizer.
            published = Path(temp, f"models--{repo.replace('/', '--')}", "snapshots", commit)
            copy = shutil.copytree(published, Path(temp, "model"))
            # Renamed at the end: an interrupted download must not look complete.
            try:
                copy.rename(folder)
            except OSError:
                if not folder.exists():  # or else another process was faster
                    raise
    return folder


class Embedder:
    """Loads the model once. It never uses the network."""

    def __init__(self, folder: Path) -> None:
        self._model = SentenceTransformer(str(folder), device="cpu", local_files_only=True)
        # A copy for counting. encode() makes the model's own tokenizer cut every text at 512
        # tokens from then on, so the chunks of the next filing would be counted wrong.
        self._counter = deepcopy(self._model.tokenizer).backend_tokenizer

    def token_spans(self, text: str) -> list[tuple[int, int]]:
        """The range of characters of each token, without the special tokens."""
        spans: list[tuple[int, int]] = self._counter.encode(text, add_special_tokens=False).offsets
        return spans
