import argparse
import hashlib
import importlib
import json
from pathlib import Path

import numpy as np
from psycopg.types.json import Jsonb

from src.retrieval.postgres_store import (
    V1_CORPUS_NAME,
    V1_CORPUS_VERSION,
    connect,
    require_database_url,
    vector_literal,
)


chunker = importlib.import_module("src.ingestion.3_heading_recursive_chunker")
dense = importlib.import_module("src.retrieval.2_dense_retriever")
CHUNKING = {
    "strategy": "heading-aware-recursive",
    "chunk_size": chunker.CHUNK_SIZE,
    "chunk_overlap": chunker.CHUNK_OVERLAP,
}


def document_hashes(corpus_dir):
    return {
        path.relative_to(corpus_dir).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(corpus_dir.rglob("*.md"))
    }


def matching_corpus(connection, name, version, fingerprint):
    existing = connection.execute(
        "SELECT id, source_fingerprint FROM corpora WHERE name = %s AND version = %s",
        (name, version),
    ).fetchone()
    if existing is None:
        return False
    if existing[1] != fingerprint:
        raise ValueError(f"{name} / {version} already exists with different inputs. Use a new version.")
    return True


def load_embeddings(chunks, cache_dir, embedding_model):
    if cache_dir is None:
        texts = [chunk["retrieval_text"] for chunk in chunks]
        return dense.embed_for_model(texts, embedding_model, input_type="document")

    cache_path = cache_dir / "heading_corpus_chunks.jsonl"
    cached = [json.loads(line) for line in cache_path.read_text(encoding="utf-8").splitlines()]
    if cached != chunks:
        raise ValueError("V1 chunk cache differs from the rebuilt Markdown chunks or row order.")
    return np.load(cache_dir / "heading_corpus_embeddings.npy", allow_pickle=False)


def import_corpus(url, corpus_dir, name, version, cache_dir=None, embedding_model=dense.EMBED_MODEL):
    if cache_dir is not None and (name, version) != (V1_CORPUS_NAME, V1_CORPUS_VERSION):
        raise ValueError("--v1-cache is for the frozen V1 corpus name and version.")
    if cache_dir is not None and embedding_model != dense.EMBED_MODEL:
        raise ValueError("--v1-cache contains Qwen vectors. Omit it to generate vectors with another model.")
    documents = document_hashes(corpus_dir)
    if not documents:
        raise ValueError(f"No Markdown documents found in {corpus_dir}.")
    fingerprint = hashlib.sha256(
        json.dumps([documents, CHUNKING, embedding_model], sort_keys=True).encode("utf-8")
    ).hexdigest()
    with connect(url) as connection:
        if matching_corpus(connection, name, version, fingerprint):
            print(f"{name} / {version} is already imported.")
            return

    chunks = chunker.build_corpus_chunks(corpus_dir)
    if not chunks:
        raise ValueError("The corpus did not produce any searchable chunks.")
    if document_hashes(corpus_dir) != documents:
        raise ValueError("The Markdown changed during chunking. Run the import again.")
    vectors = np.asarray(load_embeddings(chunks, cache_dir, embedding_model), dtype=np.float32)
    if (
        vectors.shape != (len(chunks), dense.EMBED_DIMENSIONS)
        or not np.isfinite(vectors).all()
        or not vectors.any(axis=1).all()
    ):
        raise ValueError("Expected one finite, nonzero embedding of the configured dimension per chunk.")

    with connect(url) as connection:
        row = connection.execute(
            """
            INSERT INTO corpora (name, version, chunking_config, embedding_model, source_fingerprint)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (name, version) DO NOTHING
            RETURNING id
            """,
            (name, version, Jsonb(CHUNKING), embedding_model, fingerprint),
        ).fetchone()
        if row is None:
            matching_corpus(connection, name, version, fingerprint)
            print(f"{name} / {version} was imported by another process.")
            return

        (corpus_id,) = row
        document_ids = {}
        for source, content_hash in documents.items():
            (document_ids[source],) = connection.execute(
                """
                INSERT INTO documents (corpus_id, source_path, content_sha256)
                VALUES (%s, %s, %s) RETURNING id
                """,
                (corpus_id, source, content_hash),
            ).fetchone()

        with connection.cursor() as cursor:
            cursor.executemany(
                """
                INSERT INTO chunks (document_id, chunk_index, global_index, heading_path,
                                    content, retrieval_text, embedding)
                VALUES (%s, %s, %s, %s, %s, %s, %s::vector(1024))
                """,
                (
                    (
                        document_ids[chunk["source"]],
                        int(chunk["chunk_id"].rsplit("::", 1)[1]),
                        chunk["global_index"],
                        chunk["heading_path"],
                        chunk["content"],
                        chunk["retrieval_text"],
                        vector_literal(vector),
                    )
                    for chunk, vector in zip(chunks, vectors, strict=True)
                ),
            )
    print(f"Imported {name} / {version}: {len(documents)} documents, {len(chunks)} chunks.")


def main():
    parser = argparse.ArgumentParser(description="Import a versioned Markdown corpus into PostgreSQL.")
    parser.add_argument("--corpus-dir", type=Path, required=True)
    parser.add_argument("--name", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--embedding-model", choices=dense.SUPPORTED_EMBED_MODELS, default=dense.EMBED_MODEL)
    parser.add_argument("--v1-cache", type=Path, help="Directory containing the frozen V1 chunk and embedding caches")
    args = parser.parse_args()
    try:
        import_corpus(
            require_database_url(), args.corpus_dir, args.name, args.version,
            cache_dir=args.v1_cache, embedding_model=args.embedding_model,
        )
    except ValueError as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
