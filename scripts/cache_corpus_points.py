"""Helper script to pre-compute and cache vectorized corpus points for hermetic evals.

Uses the production batch ingestion pipeline and Qdrant storage adapter to index
documents into an in-memory Qdrant client, then extracts points with a deterministic
content + model + chunking hash for automatic cache invalidation.
"""

import hashlib
import json
import logging
import time
from pathlib import Path
from typing import Any

from qdrant_client import QdrantClient

from src.adapters.embeddings.fastembed_adapter import FastEmbedAdapter
from src.adapters.storage.qdrant_adapter import QdrantStorageAdapter
from src.adapters.telemetry.otel_emitter import TelemetryManager
from src.ingestion.chunker import TablePreservingChunker
from src.ingestion.config import IngestionConfig
from src.ingestion.pipeline import run_ingestion_pipeline

CACHE_FILE = Path("artifacts/corpus_points.json")
TARGET_CHUNK_TOKENS = 600
logger = logging.getLogger(__name__)


def compute_corpus_cache_hash(
    config: IngestionConfig,
    sparse_model_name: str | None = None,
    target_chunk_tokens: int = TARGET_CHUNK_TOKENS,
) -> str:
    """Compute a deterministic SHA-256 hash over corpus inputs and pipeline settings.

    Args:
        config: Active ingestion configuration defining paths and dense model.
        sparse_model_name: Optional sparse lexical model override (defaults to config).
        target_chunk_tokens: Target chunk token budget used by the chunker.

    Returns:
        Hex-encoded SHA-256 digest invalidating stale caches when any input changes.
    """
    active_sparse_model = sparse_model_name or config.sparse_model_name
    hasher = hashlib.sha256()
    settings_payload = json.dumps(
        {
            "dense_model_name": config.dense_model_name,
            "sparse_model_name": active_sparse_model,
            "target_chunk_tokens": target_chunk_tokens,
        },
        sort_keys=True,
    )
    hasher.update(settings_payload.encode("utf-8"))

    manifest_path = Path(config.rag_manifest_path)
    if manifest_path.is_file():
        hasher.update(manifest_path.read_bytes())

    raw_dir = Path(config.rag_data_dir)
    if raw_dir.is_dir():
        for file_path in sorted(raw_dir.rglob("*.md")):
            hasher.update(file_path.relative_to(raw_dir).as_posix().encode("utf-8"))
            hasher.update(file_path.read_bytes())

    return hasher.hexdigest()


def _build_eval_config() -> IngestionConfig:
    """Construct the canonical evaluation ingestion configuration."""
    return IngestionConfig(
        _env_file=None,
        qdrant_collection="eval_corpus_cache",
    )


def build_or_load_corpus_points(
    cache_file: Path = CACHE_FILE,
    config: IngestionConfig | None = None,
) -> list[dict[str, Any]]:
    """Return fresh cached corpus points, rebuilding automatically if missing or stale.

    Args:
        cache_file: Destination path for serialized corpus points JSON.
        config: Optional ingestion configuration override.

    Returns:
        List of serialized Qdrant point dicts matching the current corpus and model.
    """
    active_config = config or _build_eval_config()
    expected_hash = compute_corpus_cache_hash(active_config)

    if cache_file.is_file():
        raw_payload: Any = json.loads(cache_file.read_text(encoding="utf-8"))
        if isinstance(raw_payload, dict):
            metadata = raw_payload.get("metadata", {})
            points = raw_payload.get("points")
            if (
                isinstance(metadata, dict)
                and isinstance(points, list)
                and metadata.get("corpus_hash") == expected_hash
                and metadata.get("dense_model_name") == active_config.dense_model_name
                and metadata.get("sparse_model_name") == active_config.sparse_model_name
            ):
                return list(points)

    logger.info("Building cached corpus points for evals using production ingestion pipeline...")
    t0 = time.perf_counter()
    cache_file.parent.mkdir(parents=True, exist_ok=True)

    embedder = FastEmbedAdapter(
        dense_model_name=active_config.dense_model_name,
        sparse_model_name=active_config.sparse_model_name,
        batch_size=active_config.embedding_batch_size,
        cache_dir=active_config.fastembed_cache_path,
        threads=active_config.embedding_threads,
    )
    in_memory_client = QdrantClient(":memory:")
    storage = QdrantStorageAdapter(
        vector_size=embedder.dimension,
        client=in_memory_client,
        dense_model_name=embedder.dense_model_name,
        sparse_model_name=embedder.sparse_model_name,
    )
    chunker = TablePreservingChunker(target_chunk_tokens=TARGET_CHUNK_TOKENS)
    telemetry = TelemetryManager(
        service_name=active_config.otel_service_name,
        log_level=active_config.log_level,
    )

    try:
        result = run_ingestion_pipeline(
            config=active_config,
            embedder=embedder,
            storage=storage,
            chunker=chunker,
            telemetry=telemetry,
        )
        logger.info("Ingestion pipeline summary: %s", result)
    finally:
        telemetry.flush_and_shutdown()

    points_raw = []
    next_offset: Any = None
    while True:
        batch, next_offset = in_memory_client.scroll(
            collection_name=active_config.qdrant_collection,
            limit=500,
            offset=next_offset,
            with_payload=True,
            with_vectors=True,
        )
        points_raw.extend(batch)
        if next_offset is None:
            break

    serialized: list[dict[str, Any]] = []
    for idx, p in enumerate(points_raw):
        vectors = p.vector
        dense = vectors.get("dense") if isinstance(vectors, dict) else []
        sparse = vectors.get("sparse") if isinstance(vectors, dict) else None

        sparse_indices = getattr(sparse, "indices", []) if sparse is not None else []
        sparse_values = getattr(sparse, "values", []) if sparse is not None else []

        serialized.append(
            {
                "id": idx + 1,
                "dense_vector": dense,
                "sparse_indices": list(sparse_indices),
                "sparse_values": list(sparse_values),
                "payload": p.payload,
            }
        )

    envelope = {
        "metadata": {
            "corpus_hash": expected_hash,
            "dense_model_name": active_config.dense_model_name,
            "sparse_model_name": active_config.sparse_model_name,
            "dense_dimension": embedder.dimension,
            "target_chunk_tokens": TARGET_CHUNK_TOKENS,
        },
        "points": serialized,
    }
    cache_file.write_text(json.dumps(envelope), encoding="utf-8")
    logger.info(
        "Cached %d points to %s in %.2fs.",
        len(serialized),
        cache_file,
        time.perf_counter() - t0,
    )
    return serialized


def main() -> None:
    """CLI entrypoint to pre-build or refresh the evaluation corpus cache."""
    build_or_load_corpus_points()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    main()
