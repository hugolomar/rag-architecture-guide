#!/usr/bin/env bash
set -euo pipefail

export FASTEMBED_CACHE_PATH="${FASTEMBED_CACHE_PATH:-$HOME/.cache/fastembed}"
mkdir -p "$FASTEMBED_CACHE_PATH"

echo "=========================================="
echo "  Enterprise Governed RAG - Model Warmup"
echo "=========================================="
echo "Pre-caching FastEmbed ONNX models in ${FASTEMBED_CACHE_PATH}..."

uv run python -c "from fastembed import SparseTextEmbedding, TextEmbedding; from src.config import SharedVectorSettings; cfg = SharedVectorSettings(_env_file=None); print(f'1/2 Dense ({cfg.dense_model_name})...'); TextEmbedding(cfg.dense_model_name); print(f'2/2 Sparse ({cfg.sparse_model_name})...'); SparseTextEmbedding(cfg.sparse_model_name); print('All embedding models successfully cached in local cache.')"

echo "=========================================="
echo "  Model Cache Initialization Complete!"
echo "=========================================="
