"""Shared indexing and candidate selection for title-aware retrieval."""

import importlib
import json
from pathlib import Path

import numpy as np
from rank_bm25 import BM25Okapi


tokenize = importlib.import_module("src.retrieval.1_bm25_retriever").tokenize
dense = importlib.import_module("src.retrieval.2_dense_retriever")
reciprocal_rank_fusion = importlib.import_module(
    "src.retrieval.3_hybrid_retriever"
).reciprocal_rank_fusion

CANDIDATE_K = 20
RRF_K = 60
CACHE_DIR = Path(__file__).resolve().parents[2] / "cache"


def build_heading_bm25(chunks, *, use_cache=False):
    """Index headings and text. Only the original file-based corpus uses the cache."""
    path = CACHE_DIR / "heading_bm25_tokens.json"
    if use_cache:
        try:
            tokens = json.loads(path.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            tokens = None
        if (isinstance(tokens, list) and len(tokens) == len(chunks)
                and all(isinstance(row, list) for row in tokens)):
            return BM25Okapi(tokens)

    tokens = [tokenize(chunk["retrieval_text"]) for chunk in chunks]
    if use_cache:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(tokens, ensure_ascii=False), encoding="utf-8")
    return BM25Okapi(tokens)


def load_or_create_heading_embeddings(chunks):
    """Reuse the heading-aware vectors for the original file-based corpus."""
    path = CACHE_DIR / "heading_corpus_embeddings.npy"
    try:
        vectors = np.load(path, allow_pickle=False)
    except (EOFError, ValueError, OSError):
        vectors = None
    if vectors is not None and vectors.shape == (len(chunks), dense.EMBED_DIMENSIONS):
        return vectors

    texts = [chunk["retrieval_text"] for chunk in chunks]
    vectors = np.asarray(dense.embed(texts), dtype=np.float32)
    path.parent.mkdir(parents=True, exist_ok=True)
    np.save(path, vectors)
    return vectors


def dense_top20(query_vector, chunk_vectors):
    scores = dense.cosine_similarity(query_vector, chunk_vectors)
    return np.argsort(scores)[::-1][:CANDIDATE_K].tolist()


def fuse_top20(query, dense_indices, bm25):
    scores = bm25.get_scores(tokenize(query))
    bm25_indices = np.argsort(scores)[::-1][:CANDIDATE_K]
    fused = reciprocal_rank_fusion(bm25_indices, dense_indices, rrf_k=RRF_K)
    ranked = sorted(fused, key=lambda index: fused[index]["rrf_score"], reverse=True)
    return ranked[:CANDIDATE_K]


def rrf_top20(query, query_vector, chunk_vectors, bm25):
    return fuse_top20(query, dense_top20(query_vector, chunk_vectors), bm25)
