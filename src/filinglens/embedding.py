"""Turn text into vectors with bge-small-en-v1.5, on the CPU and from a local copy only."""

import shutil
import tempfile
from collections.abc import Callable, Sequence
from copy import deepcopy
from pathlib import Path

from sentence_transformers import SentenceTransformer

from filinglens.chunking import MAX_TOKENS, SPECIAL_TOKENS
from filinglens.config import EMBEDDING_MODEL
from filinglens.errors import PermanentError

MODELS_DIR = Path("data/cache/models")
BATCH_SIZE = 8  # the fastest on this CPU, see docs/benchmarks.md


class TextTooLongError(PermanentError):
    """The model would read only the start of the text, and nobody would notice."""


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

    def embed(
        self, texts: Sequence[str], beat: Callable[[], None] = lambda: None
    ) -> list[list[float]]:
        """One normalized vector for each text, in the same order. No instruction is added."""
        lengths = [len(self.token_spans(text)) + SPECIAL_TOKENS for text in texts]
        # The model would cut a longer text without an error.
        limit = min(MAX_TOKENS, self._model.max_seq_length or MAX_TOKENS)
        if max(lengths, default=0) > limit:
            raise TextTooLongError(f"a text has {max(lengths)} tokens, the limit is {limit}")
        # Texts of the same length together: short ones are padded to the longest of their batch.
        order = sorted(range(len(texts)), key=lengths.__getitem__)
        vectors: list[list[float]] = [[]] * len(texts)
        for start in range(0, len(order), BATCH_SIZE):
            beat()
            batch = order[start : start + BATCH_SIZE]
            found = self._model.encode(
                [texts[index] for index in batch],
                batch_size=BATCH_SIZE,
                normalize_embeddings=True,
                show_progress_bar=False,
            )
            for index, vector in zip(batch, found, strict=True):
                vectors[index] = vector.tolist()
        return vectors
