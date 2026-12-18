"""Vectorisation de la requête de recherche."""

from threading import Event

import httpx
import numpy as np
import pytest
from model2vec import StaticModel

from tests.model2vec_model import make_model
from web import config
from web.conversation_embeddings import query_embedding
from web.conversation_embeddings.encode import Encoder


def test_preparation_fetches_the_files_once_and_writes_the_pieces(mocker, tmp_path):
    make_model(tmp_path)
    mocker.patch.object(query_embedding, "_encoder", None)
    load = mocker.patch.object(query_embedding, "snapshot_download", return_value=str(tmp_path))
    stop = Event()
    wait = mocker.spy(stop, "wait")

    assert not query_embedding.is_embedding_model_ready()
    query_embedding.prepare_embedding_model(stop)
    assert query_embedding.is_embedding_model_ready()
    query_embedding.prepare_embedding_model(stop)

    load.assert_called_once_with(
        config.EMBEDDING_MODEL,
        revision=config.EMBEDDING_MODEL_REVISION,
        allow_patterns=["tokenizer.json", "model.safetensors"],
    )
    assert list(tmp_path.glob("pieces-*.sqlite"))
    wait.assert_not_called()


def test_a_query_is_embedded_from_the_files_on_disk_and_normalized(mocker, tmp_path):
    tokenizer, vectors = make_model(tmp_path)
    mocker.patch.object(query_embedding, "_encoder", Encoder(tmp_path))
    expected = StaticModel(vectors, tokenizer, normalize=True).encode(["pass iae"])[0]

    vector = query_embedding.embed_query("pass iae")

    assert np.allclose(vector, expected, atol=1e-6)


def test_a_model_that_cannot_be_encoded_from_disk_leaves_the_feature_off(mocker, caplog, tmp_path):
    make_model(tmp_path, tensors={"embeddings": np.ones((40, 8), dtype=np.float32), "weights": np.ones(40)})
    mocker.patch.object(query_embedding, "_encoder", None)
    mocker.patch.object(query_embedding, "snapshot_download", return_value=str(tmp_path))

    alert = mocker.patch.object(query_embedding.alerts, "notify_alert_channel")

    query_embedding.prepare_embedding_model(Event())

    assert not query_embedding.is_embedding_model_ready()
    assert "cannot be encoded from disk" in caplog.text
    assert "weights" in alert.call_args.args[0]


@pytest.mark.parametrize("failures, expected_delays", [(1, [60]), (2, [60, 60])])
def test_preparation_recovers_after_download_failures(mocker, caplog, tmp_path, failures, expected_delays):
    make_model(tmp_path)
    mocker.patch.object(query_embedding, "_encoder", None)
    folder = str(tmp_path)
    load = mocker.patch.object(
        query_embedding,
        "snapshot_download",
        side_effect=[OSError("download failed") for _ in range(failures)] + [folder],
    )

    def wait(delay):
        assert not query_embedding.is_embedding_model_ready()
        return False

    stop = Event()
    waiting = mocker.patch.object(stop, "wait", side_effect=wait)

    with caplog.at_level("INFO", logger=query_embedding.__name__):
        query_embedding.prepare_embedding_model(stop)

    assert query_embedding.is_embedding_model_ready()
    assert list(tmp_path.glob("pieces-*.sqlite"))
    assert load.call_args_list == [
        mocker.call(
            config.EMBEDDING_MODEL,
            revision=config.EMBEDDING_MODEL_REVISION,
            allow_patterns=["tokenizer.json", "model.safetensors"],
        )
        for _ in range(failures + 1)
    ]
    assert waiting.call_args_list == [mocker.call(delay) for delay in expected_delays]
    assert "retrying" in caplog.text
    assert "Embedding model ready" in caplog.text
    assert "Embedding model preparation failed after" not in caplog.text

    query_embedding.prepare_embedding_model(stop)

    assert load.call_count == failures + 1
    assert waiting.call_count == failures


def test_an_incomplete_download_is_fetched_again_rather_than_turning_the_feature_off(mocker, tmp_path):
    incomplete, complete = tmp_path / "incomplete", tmp_path / "complete"
    incomplete.mkdir()
    complete.mkdir()
    make_model(complete)
    mocker.patch.object(query_embedding, "_encoder", None)
    load = mocker.patch.object(query_embedding, "snapshot_download", side_effect=[str(incomplete), str(complete)])
    stop = Event()
    mocker.patch.object(stop, "wait", return_value=False)

    query_embedding.prepare_embedding_model(stop)

    assert query_embedding.is_embedding_model_ready()
    assert load.call_count == 2


@pytest.mark.parametrize("error", [OSError("download failed"), httpx.ConnectError("download failed")])
def test_failed_preparation_logs_error_and_keeps_model_unavailable(mocker, caplog, error):
    mocker.patch.object(query_embedding, "_encoder", None)
    load = mocker.patch.object(query_embedding, "snapshot_download", side_effect=error)
    stop = Event()
    wait = mocker.patch.object(stop, "wait", return_value=False)

    query_embedding.prepare_embedding_model(stop)

    assert not query_embedding.is_embedding_model_ready()
    assert "Embedding model preparation failed after 3 attempts" in caplog.text
    assert (
        load.call_args_list
        == [
            mocker.call(
                config.EMBEDDING_MODEL,
                revision=config.EMBEDDING_MODEL_REVISION,
                allow_patterns=["tokenizer.json", "model.safetensors"],
            )
        ]
        * 3
    )
    assert wait.call_args_list == [mocker.call(60), mocker.call(60)]


def test_preparation_does_not_load_when_shutdown_has_already_started(mocker):
    mocker.patch.object(query_embedding, "_encoder", None)
    load = mocker.patch.object(query_embedding, "snapshot_download")
    stop = Event()
    stop.set()

    query_embedding.prepare_embedding_model(stop)

    load.assert_not_called()
    assert not query_embedding.is_embedding_model_ready()


def test_preparation_stops_retrying_when_wait_is_interrupted(mocker):
    mocker.patch.object(query_embedding, "_encoder", None)
    load = mocker.patch.object(query_embedding, "snapshot_download", side_effect=OSError("download failed"))
    stop = Event()
    wait = mocker.patch.object(stop, "wait", return_value=True)

    query_embedding.prepare_embedding_model(stop)

    wait.assert_called_once_with(60)
    load.assert_called_once()
    assert not query_embedding.is_embedding_model_ready()
