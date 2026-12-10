"""Unit tests for the batch ingestion CLI entrypoint.

Verifies the composition root exit codes (0, 1, 2, 3, 4) and error handling.
"""

from collections.abc import Iterator
from dataclasses import dataclass
from unittest.mock import MagicMock, patch

import pytest

from src.domain.exceptions import CollectionParityError
from src.ingestion.cli import main

pytestmark = pytest.mark.unit


# ==========================================
# CLI Entrypoint & Exit Code Contracts
# ==========================================


@dataclass(frozen=True)
class _CliDeps:
    """Patched composition-root collaborators a CLI test may inspect."""

    qdrant_client_cls: MagicMock
    storage_cls: MagicMock
    telemetry_cls: MagicMock
    telemetry: MagicMock
    run_pipeline: MagicMock


@pytest.fixture
def cli_deps(monkeypatch: pytest.MonkeyPatch) -> Iterator[_CliDeps]:
    """Patch composition-root constructors so CLI tests stay in memory."""
    monkeypatch.setenv("QDRANT_HOST", "qdrant")
    monkeypatch.setenv("QDRANT_PORT", "6333")

    embedder = MagicMock()
    embedder.dimension = 384
    embedder.dense_model_name = "BAAI/bge-small-en-v1.5"
    embedder.sparse_model_name = "Qdrant/bm25"
    telemetry = MagicMock()

    with (
        patch("src.ingestion.cli.FastEmbedAdapter") as embedder_cls,
        patch("src.ingestion.cli.QdrantClient") as qdrant_client_cls,
        patch("src.ingestion.cli.QdrantStorageAdapter") as storage_cls,
        patch("src.ingestion.cli.TelemetryManager") as telemetry_cls,
        patch("src.ingestion.cli.run_ingestion_pipeline") as run_pipeline,
    ):
        embedder_cls.return_value = embedder
        telemetry_cls.return_value = telemetry
        yield _CliDeps(
            qdrant_client_cls=qdrant_client_cls,
            storage_cls=storage_cls,
            telemetry_cls=telemetry_cls,
            telemetry=telemetry,
            run_pipeline=run_pipeline,
        )


def test_cli_main_success_returns_exit_code_0(
    cli_deps: _CliDeps,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify a clean run wires Qdrant and OTLP telemetry settings and returns 0."""
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://alloy:4317")
    monkeypatch.setenv("OTEL_EXPORT_TIMEOUT_SECONDS", "1.5")

    assert main() == 0
    cli_deps.telemetry_cls.assert_called_once_with(
        service_name="rag-ingestion",
        log_level="INFO",
        otlp_endpoint="http://alloy:4317",
        export_timeout_seconds=1.5,
    )
    cli_deps.qdrant_client_cls.assert_called_once_with(host="qdrant", port=6333, timeout=120)
    cli_deps.storage_cls.assert_called_once_with(
        client=cli_deps.qdrant_client_cls.return_value,
        vector_size=384,
        dense_model_name="BAAI/bge-small-en-v1.5",
        sparse_model_name="Qdrant/bm25",
    )
    cli_deps.run_pipeline.assert_called_once()
    cli_deps.telemetry.flush_and_shutdown.assert_called_once()


@pytest.mark.parametrize(
    ("error", "exit_code", "stage", "message"),
    [
        (
            ValueError("Schema mismatch"),
            1,
            "manifest",
            "Manifest schema validation failure: Schema mismatch",
        ),
        (
            FileNotFoundError("Missing doc.md"),
            2,
            "parse",
            "Corpus file mismatch or missing file: Missing doc.md",
        ),
        (
            ConnectionError("Qdrant offline"),
            3,
            "storage",
            "Vector store storage failure: Qdrant offline",
        ),
        (
            CollectionParityError("model identity mismatch"),
            3,
            "storage",
            "Vector store storage failure: model identity mismatch",
        ),
        (
            RuntimeError("Unexpected error"),
            3,
            "general",
            "Unexpected batch ingestion failure: Unexpected error",
        ),
    ],
)
def test_cli_main_maps_pipeline_errors(
    cli_deps: _CliDeps,
    error: Exception,
    exit_code: int,
    stage: str,
    message: str,
) -> None:
    """Verify each pipeline failure maps to its exit code and telemetry stage."""
    cli_deps.run_pipeline.side_effect = error

    assert main() == exit_code
    cli_deps.telemetry.log.assert_called_with("ERROR", message, stage=stage)
    cli_deps.telemetry.flush_and_shutdown.assert_called_once()


def test_cli_main_telemetry_flush_failure_returns_exit_code_4(cli_deps: _CliDeps) -> None:
    """Verify a flush failure after a clean run returns 4."""
    cli_deps.telemetry.flush_and_shutdown.side_effect = RuntimeError("Flush buffer timed out")

    assert main() == 4
