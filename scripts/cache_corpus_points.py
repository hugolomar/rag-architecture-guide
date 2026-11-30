"""Helper script to pre-compute and cache vectorized corpus points for hermetic evals.

Uses the production batch ingestion pipeline and Qdrant storage adapter to index
documents into an in-memory Qdrant client, then extracts points for evaluation caching.
"""

import json
import logging
import time
from pathlib import Path

from qdrant_client import QdrantClient

from src.adapters.embeddings.fastembed_adapter import FastEmbedAdapter
from src.adapters.storage.qdrant_adapter import QdrantStorageAdapter
from src.adapters.telemetry.otel_emitter import TelemetryManager
from src.ingestion.chunker import TablePreservingChunker
from src.ingestion.config import IngestionConfig
from src.ingestion.pipeline import run_ingestion_pipeline

CACHE_FILE = Path("artifacts/corpus_points.json")
logger = logging.getLogger(__name__)


def main() -> None:
    CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
    if CACHE_FILE.exists():
        logger.info("Cache file %s already exists.", CACHE_FILE)
        return

    logger.info("Building cached corpus points for evals using production ingestion pipeline...")
    t0 = time.time()
    config = IngestionConfig(
        dense_model_name="BAAI/bge-small-en-v1.5",
        dense_vector_size=384,
        qdrant_collection_name="eval_corpus_cache",
    )

    # 1. Instantiate domain ports and production adapters
    embedder = FastEmbedAdapter(
        dense_model_name=config.dense_model_name,
        sparse_model_name=config.sparse_model_name,
    )
    in_memory_client = QdrantClient(":memory:")
    storage = QdrantStorageAdapter(
        vector_size=config.dense_vector_size,
        client=in_memory_client,
    )
    chunker = TablePreservingChunker(
        target_chunk_size=config.chunk_size,
        chunk_overlap=config.chunk_overlap,
    )
    telemetry = TelemetryManager(
        service_name=config.otel_service_name,
        log_level=config.log_level,
    )

    # 2. Run the production ingestion pipeline
    result = run_ingestion_pipeline(
        config=config,
        embedder=embedder,
        storage=storage,
        chunker=chunker,
        telemetry=telemetry,
    )
    logger.info("Ingestion pipeline summary: %s", result)

    # 3. Extract points from in-memory collection and serialize to cache file
    scroll_res = in_memory_client.scroll(
        collection_name=config.qdrant_collection_name,
        limit=1000,
        with_payload=True,
        with_vectors=True,
    )
    points, _ = scroll_res

    serialized = []
    for idx, p in enumerate(points):
        vectors = p.vector
        dense = vectors.get("dense") if isinstance(vectors, dict) else []
        sparse = vectors.get("sparse") if isinstance(vectors, dict) else None

        sparse_indices = sparse.indices if sparse is not None else []
        sparse_values = sparse.values if sparse is not None else []

        serialized.append(
            {
                "id": idx + 1,
                "dense_vector": dense,
                "sparse_indices": list(sparse_indices),
                "sparse_values": list(sparse_values),
                "payload": p.payload,
            }
        )

    CACHE_FILE.write_text(json.dumps(serialized), encoding="utf-8")
    logger.info("Cached %d points to %s in %.2fs.", len(serialized), CACHE_FILE, time.time() - t0)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    main()
