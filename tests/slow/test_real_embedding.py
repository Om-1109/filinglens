"""The real bge model, from a local copy. The first run downloads it (129 MB)."""

import math
import random
import socket
from collections.abc import Sequence
from pathlib import Path
from typing import NoReturn

import pytest
import torch
from chunkutil import chunked, random_page
from transformers import AutoModel, AutoTokenizer

from filinglens import embedding
from filinglens.chunking import MAX_TOKENS
from filinglens.embedding import BATCH_SIZE, Embedder, TextTooLongError, local_model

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


def likeness(first: Sequence[float], second: Sequence[float]) -> float:
    return sum(a * b for a, b in zip(first, second, strict=True))


def test_vectors_are_normalized_and_in_the_order_of_the_texts(embedder: Embedder) -> None:
    texts = ["Fakeco sold more mangoes " * length for length in range(1, 2 * BATCH_SIZE + 4)]

    vectors = embedder.embed(texts)

    assert [len(vector) for vector in vectors] == [384] * len(texts)
    assert all(math.isclose(likeness(v, v), 1, abs_tol=1e-5) for v in vectors)
    # Each text alone gives the same vector as it does beside others.
    for index in (0, BATCH_SIZE, len(texts) - 1):
        (alone,) = embedder.embed([texts[index]])
        assert likeness(alone, vectors[index]) == pytest.approx(1, abs=1e-5)


def test_the_vectors_know_what_the_texts_are_about(embedder: Embedder) -> None:
    sales, revenue, staff = embedder.embed(
        ["Mango sales grew", "Revenue from mangoes went up", "The office closes on Sundays"]
    )

    assert likeness(sales, revenue) > likeness(sales, staff) + 0.1


def test_a_text_that_is_too_long_is_an_error(embedder: Embedder) -> None:
    fits = "mango " * (MAX_TOKENS - 2)

    assert len(embedder.embed([fits])) == 1
    with pytest.raises(TextTooLongError, match=f"{MAX_TOKENS + 1} tokens"):
        embedder.embed(["short", fits + "mango"])


def test_a_model_with_a_lower_limit_is_not_trusted_to_read_everything(
    embedder: Embedder, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(embedder._model, "max_seq_length", 256)

    assert len(embedder.embed(["mango " * 254])) == 1
    with pytest.raises(TextTooLongError, match="257 tokens"):
        embedder.embed(["mango " * 255])


def test_a_vector_is_that_of_the_whole_text_and_of_nothing_else(embedder: Embedder) -> None:
    # Computed without sentence-transformers: the output for the first token, made 1 long.
    text = " ".join(f"Fakeco sold {number} mangoes in the north." for number in range(40))
    tokenizer = AutoTokenizer.from_pretrained(local_model(), local_files_only=True)
    model = AutoModel.from_pretrained(local_model(), local_files_only=True)
    with torch.inference_mode():
        first = model(**tokenizer(text, return_tensors="pt")).last_hidden_state[0, 0]
    expected = first / first.norm()

    (vector,) = embedder.embed([text])

    assert vector == pytest.approx(expected.tolist(), abs=1e-5)


def test_tokens_are_counted_right_after_embedding_too(embedder: Embedder) -> None:
    # The library switches cutting at 512 tokens on in its own tokenizer.
    text = "mango " * 2000

    embedder.embed(["short"])
    spans = embedder.token_spans(text)

    assert len(spans) == 2000
    assert all(text[start:end] == "mango" for start, end in spans)


def test_it_gives_signs_of_life_and_stops_if_they_fail(embedder: Embedder) -> None:
    beats = []

    def beat() -> None:
        beats.append(1)
        if len(beats) == 2:
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        embedder.embed(["mango"] * (3 * BATCH_SIZE), beat)


def test_no_texts_give_no_vectors(embedder: Embedder) -> None:
    assert embedder.embed([]) == []


def test_the_network_is_not_used_once_the_model_is_there(monkeypatch: pytest.MonkeyPatch) -> None:
    local_model()

    def no_network(*args: object, **more: object) -> NoReturn:
        raise AssertionError("the network was used")

    monkeypatch.setattr(socket, "getaddrinfo", no_network)
    monkeypatch.setattr(socket.socket, "connect", no_network)

    assert len(Embedder(local_model()).embed(["mango"])) == 1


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
