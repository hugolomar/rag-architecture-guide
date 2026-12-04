"""Unit tests for the batch ingestion CLI entrypoint.

Verifies the composition root exit codes (0, 1, 2, 3, 4) and error handling
contracts per contracts/ingestion-cli.md.
"""

from unittest.mock import MagicMock, patch

import pytest

from src.ingestion.cli import main

pytestmark = pytest.mark.unit


# ==============================================================================
# CLI Entrypoint & Exit Code Contracts
# ==============================================================================


@patch("src.ingestion.cli.run_ingestion_pipeline")
@patch("src.ingestion.cli.TelemetryManager")
@patch("src.ingestion.cli.QdrantStorageAdapter")
@patch("src.ingestion.cli.QdrantClient")
@patch("src.ingestion.cli.FastEmbedAdapter")
def test_cli_main_success_returns_exit_code_0(
    mock_embedder_cls: MagicMock,
    mock_qdrant_client_cls: MagicMock,
    mock_storage_cls: MagicMock,
    mock_telemetry_cls: MagicMock,
    mock_run_pipeline: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify successful pipeline execution constructs QdrantClient with batch timeout and returns 0."""
    monkeypatch.setenv("QDRANT_HOST", "qdrant")
    monkeypatch.setenv("QDRANT_PORT", "6333")
    mock_embedder = MagicMock()
    mock_embedder.dimension = 384
    mock_embedder.dense_model_name = "BAAI/bge-small-en-v1.5"
    mock_embedder.sparse_model_name = "Qdrant/bm25"
    mock_embedder_cls.return_value = mock_embedder

    mock_telemetry = MagicMock()
    mock_telemetry_cls.return_value = mock_telemetry

    exit_code = main()

    assert exit_code == 0
    mock_qdrant_client_cls.assert_called_once_with(host="qdrant", port=6333, timeout=120)
    mock_storage_cls.assert_called_once_with(
        client=mock_qdrant_client_cls.return_value,
        vector_size=384,
        dense_model_name="BAAI/bge-small-en-v1.5",
        sparse_model_name="Qdrant/bm25",
    )
    mock_run_pipeline.assert_called_once()
    mock_telemetry.flush_and_shutdown.assert_called_once()


@patch("src.ingestion.cli.run_ingestion_pipeline", side_effect=ValueError("Schema mismatch"))
@patch("src.ingestion.cli.TelemetryManager")
@patch("src.ingestion.cli.QdrantStorageAdapter")
@patch("src.ingestion.cli.QdrantClient")
@patch("src.ingestion.cli.FastEmbedAdapter")
def test_cli_main_manifest_validation_error_returns_exit_code_1(
    mock_embedder_cls: MagicMock,
    mock_qdrant_client_cls: MagicMock,
    mock_storage_cls: MagicMock,
    mock_telemetry_cls: MagicMock,
    mock_run_pipeline: MagicMock,
) -> None:
    """Verify that manifest schema/validation errors return exit code 1."""
    mock_telemetry = MagicMock()
    mock_telemetry_cls.return_value = mock_telemetry

    exit_code = main()

    assert exit_code == 1
    mock_telemetry.log.assert_called_with(
        "ERROR",
        "Manifest schema validation failure: Schema mismatch",
        stage="manifest",
    )
    mock_telemetry.flush_and_shutdown.assert_called_once()


@patch("src.ingestion.cli.run_ingestion_pipeline", side_effect=FileNotFoundError("Missing doc.md"))
@patch("src.ingestion.cli.TelemetryManager")
@patch("src.ingestion.cli.QdrantStorageAdapter")
@patch("src.ingestion.cli.QdrantClient")
@patch("src.ingestion.cli.FastEmbedAdapter")
def test_cli_main_file_not_found_returns_exit_code_2(
    mock_embedder_cls: MagicMock,
    mock_qdrant_client_cls: MagicMock,
    mock_storage_cls: MagicMock,
    mock_telemetry_cls: MagicMock,
    mock_run_pipeline: MagicMock,
) -> None:
    """Verify that missing corpus files return exit code 2."""
    mock_telemetry = MagicMock()
    mock_telemetry_cls.return_value = mock_telemetry

    exit_code = main()

    assert exit_code == 2
    mock_telemetry.log.assert_called_with(
        "ERROR",
        "Corpus file mismatch or missing file: Missing doc.md",
        stage="parse",
    )
    mock_telemetry.flush_and_shutdown.assert_called_once()


@patch("src.ingestion.cli.run_ingestion_pipeline", side_effect=ConnectionError("Qdrant offline"))
@patch("src.ingestion.cli.TelemetryManager")
@patch("src.ingestion.cli.QdrantStorageAdapter")
@patch("src.ingestion.cli.QdrantClient")
@patch("src.ingestion.cli.FastEmbedAdapter")
def test_cli_main_storage_connection_error_returns_exit_code_3(
    mock_embedder_cls: MagicMock,
    mock_qdrant_client_cls: MagicMock,
    mock_storage_cls: MagicMock,
    mock_telemetry_cls: MagicMock,
    mock_run_pipeline: MagicMock,
) -> None:
    """Verify that vector storage connection errors return exit code 3."""
    mock_telemetry = MagicMock()
    mock_telemetry_cls.return_value = mock_telemetry

    exit_code = main()

    assert exit_code == 3
    mock_telemetry.log.assert_called_with(
        "ERROR",
        "Vector store storage failure: Qdrant offline",
        stage="storage",
    )
    mock_telemetry.flush_and_shutdown.assert_called_once()


@patch("src.ingestion.cli.run_ingestion_pipeline", side_effect=RuntimeError("Unexpected error"))
@patch("src.ingestion.cli.TelemetryManager")
@patch("src.ingestion.cli.QdrantStorageAdapter")
@patch("src.ingestion.cli.QdrantClient")
@patch("src.ingestion.cli.FastEmbedAdapter")
def test_cli_main_unexpected_error_returns_exit_code_3(
    mock_embedder_cls: MagicMock,
    mock_qdrant_client_cls: MagicMock,
    mock_storage_cls: MagicMock,
    mock_telemetry_cls: MagicMock,
    mock_run_pipeline: MagicMock,
) -> None:
    """Verify that unhandled exceptions return exit code 3."""
    mock_telemetry = MagicMock()
    mock_telemetry_cls.return_value = mock_telemetry

    exit_code = main()

    assert exit_code == 3
    mock_telemetry.log.assert_called_with(
        "ERROR",
        "Unexpected batch ingestion failure: Unexpected error",
        stage="general",
    )
    mock_telemetry.flush_and_shutdown.assert_called_once()


@patch("src.ingestion.cli.run_ingestion_pipeline")
@patch("src.ingestion.cli.TelemetryManager")
@patch("src.ingestion.cli.QdrantStorageAdapter")
@patch("src.ingestion.cli.QdrantClient")
@patch("src.ingestion.cli.FastEmbedAdapter")
def test_cli_main_telemetry_flush_failure_returns_exit_code_4(
    mock_embedder_cls: MagicMock,
    mock_qdrant_client_cls: MagicMock,
    mock_storage_cls: MagicMock,
    mock_telemetry_cls: MagicMock,
    mock_run_pipeline: MagicMock,
) -> None:
    """Verify that telemetry flush failure overrides clean run with exit code 4."""
    mock_telemetry = MagicMock()
    mock_telemetry.flush_and_shutdown.side_effect = RuntimeError("Flush buffer timed out")
    mock_telemetry_cls.return_value = mock_telemetry

    exit_code = main()

    assert exit_code == 4


@patch(
    "src.ingestion.cli.run_ingestion_pipeline",
)
@patch("src.ingestion.cli.TelemetryManager")
@patch("src.ingestion.cli.QdrantStorageAdapter")
@patch("src.ingestion.cli.QdrantClient")
@patch("src.ingestion.cli.FastEmbedAdapter")
def test_cli_main_collection_parity_error_returns_exit_code_3(
    mock_embedder_cls: MagicMock,
    mock_qdrant_client_cls: MagicMock,
    mock_storage_cls: MagicMock,
    mock_telemetry_cls: MagicMock,
    mock_run_pipeline: MagicMock,
) -> None:
    """Verify collection parity mismatches map to storage exit code 3 rather than manifest 1."""
    from src.domain.exceptions import CollectionParityError

    mock_run_pipeline.side_effect = CollectionParityError("model identity mismatch")
    mock_telemetry = MagicMock()
    mock_telemetry_cls.return_value = mock_telemetry

    exit_code = main()

    assert exit_code == 3
    mock_telemetry.log.assert_called_with(
        "ERROR",
        "Vector store storage failure: model identity mismatch",
        stage="storage",
    )
    mock_telemetry.flush_and_shutdown.assert_called_once()
