"""The real bge model, from a local copy. The first run downloads it (129 MB)."""

import random
import socket
from pathlib import Path
from typing import NoReturn

import pytest
from chunkutil import chunked, random_page

from filinglens import embedding
from filinglens.chunking import MAX_TOKENS
from filinglens.embedding import Embedder, local_model

pytestmark = pytest.mark.slow


@pytest.fixture(scope="module")
def embedder() -> Embedder:
    return Embedder(local_model())


def test_tokens_are_counted_beyond_the_limit_of_the_model(embedder: Embedder) -> None:
    text = "mango " * 2000

    spans = embedder.token_spans(text)

    assert len(spans) == 2000
    assert all(text[start:end] == "mango" for start, end in spans)


@pytest.mark.parametrize(
    "text", ["\u20b9 1,234.50 crore (net)", "Contents ... 12", "x" * 150, "Mango\ufffd\ufffd", ""]
)
def test_space_always_separates_tokens(embedder: Embedder, text: str) -> None:
    # Chunking adds up the counts of rows and pieces, so nothing may join over a space.
    count = len(embedder.token_spans(text))

    for space in " \t\n":
        assert len(embedder.token_spans(f"{text}{space}{text}")) == 2 * count


def test_chunks_counted_with_the_real_tokenizer_fit(embedder: Embedder) -> None:
    rng = random.Random(7)  # noqa: S311

    _, chunks = chunked(*(random_page(rng) for _ in range(10)), token_spans=embedder.token_spans)

    assert max(chunk.token_count for chunk in chunks) > MAX_TOKENS / 2
    for chunk in chunks:
        # As the model sees it, with the special tokens.
        ids = embedder._model.tokenizer(chunk.embedded_text)["input_ids"]
        assert len(ids) == chunk.token_count <= MAX_TOKENS


def test_the_network_is_not_used_once_the_model_is_there(monkeypatch: pytest.MonkeyPatch) -> None:
    local_model()

    def no_network(*args: object, **more: object) -> NoReturn:
        raise AssertionError("the network was used")

    monkeypatch.setattr(socket, "getaddrinfo", no_network)
    monkeypatch.setattr(socket.socket, "connect", no_network)

    assert Embedder(local_model()).token_spans("mango") == [(0, 5)]


def test_a_download_that_failed_leaves_no_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(embedding, "SentenceTransformer", lambda *args, **more: None)

    with pytest.raises(FileNotFoundError):
        local_model(tmp_path)

    # Or else the next run would load half a model.
    assert list(tmp_path.iterdir()) == []


def test_two_downloads_at_once_do_not_disturb_each_other(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def download(repo: str, *, revision: str, cache_folder: str, device: str) -> None:
        files = Path(cache_folder, f"models--{repo.replace('/', '--')}", "snapshots", revision)
        files.mkdir(parents=True)
        (files / "config.json").write_text("second")
        # Meanwhile another process is done.
        done = tmp_path / f"{repo.rpartition('/')[2]}-{revision[:8]}"
        done.mkdir()
        (done / "config.json").write_text("first")

    monkeypatch.setattr(embedding, "SentenceTransformer", download)

    folder = local_model(tmp_path)

    assert list(tmp_path.iterdir()) == [folder]
    assert (folder / "config.json").read_text() == "first"
