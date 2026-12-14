"""Vectorisation de la requête de recherche."""

from threading import Event

import httpx
import numpy as np
import pytest

from web import config
from web.conversation_embeddings import query_embedding


def test_preparation_loads_once_and_queries_reuse_the_normalized_model(mocker):
    mocker.patch.object(query_embedding, "_model", None)
    model = mocker.MagicMock()
    model.encode.return_value = np.array([[3.0, 4.0]])
    load = mocker.patch.object(query_embedding.StaticModel, "from_pretrained", return_value=model)
    stop = Event()
    wait = mocker.spy(stop, "wait")

    assert not query_embedding.is_embedding_model_ready()
    query_embedding.prepare_embedding_model(stop)
    assert query_embedding.is_embedding_model_ready()
    query_embedding.prepare_embedding_model(stop)
    assert query_embedding.embed_query("pass IAE") == [0.6, 0.8]
    assert query_embedding.embed_query("pass IAE") == [0.6, 0.8]
    load.assert_called_once_with(config.EMBEDDING_MODEL, force_download=False)
    wait.assert_not_called()


@pytest.mark.parametrize("failures, expected_delays", [(1, [60]), (2, [60, 60])])
def test_preparation_recovers_after_download_failures(mocker, caplog, failures, expected_delays):
    mocker.patch.object(query_embedding, "_model", None)
    model = mocker.MagicMock()
    load = mocker.patch.object(
        query_embedding.StaticModel,
        "from_pretrained",
        side_effect=[OSError("download failed") for _ in range(failures)] + [model],
    )

    def wait(delay):
        assert not query_embedding.is_embedding_model_ready()
        return False

    stop = Event()
    waiting = mocker.patch.object(stop, "wait", side_effect=wait)

    with caplog.at_level("INFO", logger=query_embedding.__name__):
        query_embedding.prepare_embedding_model(stop)

    assert query_embedding.is_embedding_model_ready()
    assert query_embedding._model is model
    assert load.call_args_list == [
        mocker.call(config.EMBEDDING_MODEL, force_download=False) for _ in range(failures + 1)
    ]
    assert waiting.call_args_list == [mocker.call(delay) for delay in expected_delays]
    assert "retrying" in caplog.text
    assert "Embedding model ready" in caplog.text
    assert "Embedding model preparation failed after" not in caplog.text

    query_embedding.prepare_embedding_model(stop)

    assert load.call_count == failures + 1
    assert waiting.call_count == failures


@pytest.mark.parametrize("error", [OSError("download failed"), httpx.ConnectError("download failed")])
def test_failed_preparation_logs_error_and_keeps_model_unavailable(mocker, caplog, error):
    mocker.patch.object(query_embedding, "_model", None)
    load = mocker.patch.object(query_embedding.StaticModel, "from_pretrained", side_effect=error)
    stop = Event()
    wait = mocker.patch.object(stop, "wait", return_value=False)

    query_embedding.prepare_embedding_model(stop)

    assert not query_embedding.is_embedding_model_ready()
    assert "Embedding model preparation failed after 3 attempts" in caplog.text
    assert load.call_args_list == [mocker.call(config.EMBEDDING_MODEL, force_download=False)] * 3
    assert wait.call_args_list == [mocker.call(60), mocker.call(60)]


def test_preparation_does_not_load_when_shutdown_has_already_started(mocker):
    mocker.patch.object(query_embedding, "_model", None)
    load = mocker.patch.object(query_embedding.StaticModel, "from_pretrained")
    stop = Event()
    stop.set()

    query_embedding.prepare_embedding_model(stop)

    load.assert_not_called()
    assert not query_embedding.is_embedding_model_ready()


def test_preparation_stops_retrying_when_wait_is_interrupted(mocker):
    mocker.patch.object(query_embedding, "_model", None)
    load = mocker.patch.object(query_embedding.StaticModel, "from_pretrained", side_effect=OSError("download failed"))
    stop = Event()
    wait = mocker.patch.object(stop, "wait", return_value=True)

    query_embedding.prepare_embedding_model(stop)

    wait.assert_called_once_with(60)
    load.assert_called_once()
    assert not query_embedding.is_embedding_model_ready()
