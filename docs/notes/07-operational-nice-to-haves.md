# Note 07: Operational nice-to-haves (live re-ingestion & stale-chunk cleanup)

**Date:** 2026-12-09 · **Status:** backlog (nice-to-have)

Note 04 tracks ML and retrieval pipeline evolution (reranking, query rewriting, CRAG). This note records an **operational data-plane nice-to-have** intentionally deferred from the initial baseline to preserve simplicity (Constitution Article 5): keeping Qdrant clean when previously indexed documents are archived, removed, or shortened during live re-ingestion.

---

## Live Re-Ingestion: Archived, Deleted, and Shortened Documents

### Current behavior
Running `docker compose --env-file .env -f docker/docker-compose.yml run --rm ingestion` (or `bash scripts/up.sh --ingest`) while the Query API is running works live without restarting the API for **adding new documents** or **updating documents with the same or greater chunk count**:
- `QdrantStorageAdapter` derives deterministic `uuid5(chunk_id)` point IDs, so unchanged chunk IDs overwrite cleanly without duplicates.
- `QdrantRetrievalAdapter` queries Qdrant live on every request (no in-memory chunk cache), so newly indexed chunks are immediately searchable.

### Current limitation
Because `run_ingestion_pipeline` filters out `archived_records` in memory and performs **upsert-only** writes to Qdrant, three lifecycle transitions leave stale points behind:
1. **Active → `archived` (or removed from `manifest.json`):** previously indexed points remain in Qdrant with `status: "active"` and continue to be returned in search results.
2. **Shortened documents:** if a document drops from 5 chunks to 3, trailing chunks (`#3`, `#4`) remain orphaned in the collection.
3. **Permission tightening + shortening (governance risk):** if a shortened document also narrows `allowed_groups`, orphaned trailing chunks retain the older, broader access groups.

### Candidate approaches
- **Option A — Targeted deletion by `doc_id` (simple incremental sync):**
  - Delete existing points matching `doc_id` (already indexed as a `KEYWORD` payload field in `QdrantStorageAdapter`) for all `archived_records`, for any `doc_id` removed from the manifest, and before upserting updated active documents.
  - *Trade-off:* introduces a brief non-atomic window (milliseconds) between `delete` and `upsert` where a modified document has no chunks in Qdrant.
- **Option B — Blue-green Collection Aliases (atomic, production standard):**
  - Point `api` at a stable Qdrant alias (e.g. `governed_documents`).
  - Ingestion writes into a fresh versioned collection (e.g. `governed_documents_<timestamp_or_hash>`), validates point counts and parity, atomically switches the alias via `update_collection_aliases`, and deletes the previous collection.
  - *Benefits:* zero orphaned chunks, zero stale permissions, zero read-inconsistency window, and seamless zero-downtime embedding model migrations.
