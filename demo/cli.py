import asyncio
import importlib
import os
import time
from dataclasses import dataclass
from functools import lru_cache

from src.retrieval import heading_index
from src.retrieval.postgres_store import (
    PostgresCorpus,
    V1_CORPUS_NAME,
    V1_CORPUS_VERSION,
    database_url,
)


# ============================================================
# 检索与生成模块
# ============================================================

heading_chunker = importlib.import_module(
    "src.ingestion.3_heading_recursive_chunker"
)

dense_module = importlib.import_module(
    "src.retrieval.2_dense_retriever"
)

rerank_module = importlib.import_module(
    "src.retrieval.4_rerank_retriever"
)

generator = importlib.import_module(
    "src.generation.4_!_llm_generator"
)


# ============================================================
# 冻结参数
# ============================================================

CANDIDATE_K = heading_index.CANDIDATE_K
FINAL_K = rerank_module.FINAL_K

@dataclass(frozen=True)
class RetrievalIndex:
    chunks: list
    bm25: object
    corpus: PostgresCorpus | None = None
    vectors: object = None


default_index = None


@lru_cache(maxsize=8)
def postgres_index(url, corpus_id):
    corpus = PostgresCorpus(url, corpus_id=corpus_id)
    chunks = corpus.load_chunks()
    return RetrievalIndex(chunks, heading_index.build_heading_bm25(chunks), corpus=corpus)


def rerank_model():
    return os.getenv("RAG_RERANK_MODEL") or rerank_module.RERANK_MODEL


# ============================================================
# 初始化
# ============================================================

def initialize():
    global default_index

    generator_model = generator.configured_model()

    print("=" * 70)
    print("RAG DEMO INITIALIZING")
    print("=" * 70)

    url = database_url()
    if url:
        name = os.getenv("RAG_CORPUS_NAME") or V1_CORPUS_NAME
        version = os.getenv("RAG_CORPUS_VERSION") or V1_CORPUS_VERSION
        corpus = PostgresCorpus(url, name, version)
        default_index = postgres_index(url, corpus.corpus_id)
        print(f"Storage: PostgreSQL ({name} / {version}, {corpus.embedding_model})")
    else:
        _, chunks = heading_chunker.load_and_chunk_corpus()
        vectors = heading_index.load_or_create_heading_embeddings(chunks)
        bm25 = heading_index.build_heading_bm25(chunks, use_cache=True)
        default_index = RetrievalIndex(chunks, bm25, vectors=vectors)
        print(f"Storage: file cache, embedding shape {vectors.shape}")
    print()
    print(f"Chunks: {len(default_index.chunks)}")
    print(f"Retrieval: Heading-aware + BM25 Top20 + Dense Top20 + RRF Top20 + {rerank_model()} Top5")
    print(f"Generator: {generator_model}")
    print("Ready.")


# ============================================================
# Frozen Retrieval
# ============================================================

def retrieve(question, *, index=None):
    start = time.perf_counter()
    index = default_index if index is None else index
    corpus = index.corpus

    # 1. Query Embedding
    model = corpus.embedding_model if corpus is not None else dense_module.EMBED_MODEL
    query_vector = dense_module.embed_for_model([question], model, input_type="query")[0]

    # 2. BM25 Top20 + Dense Top20 -> RRF Top20
    if corpus is not None:
        dense_indices = corpus.dense_top_k(query_vector, CANDIDATE_K)
        candidate_indices = heading_index.fuse_top20(question, dense_indices, index.bm25)
    else:
        candidate_indices = heading_index.rrf_top20(
            query=question,
            query_vector=query_vector,
            chunk_vectors=index.vectors,
            bm25=index.bm25,
        )

    # 3. RRF Top20 -> configured reranker -> Top5
    reranked = rerank_module.rerank(
        query=question,
        candidate_indices=candidate_indices,
        chunks=index.chunks,
        top_n=FINAL_K,
        model=rerank_model(),
    )

    latency_ms = (
        time.perf_counter() - start
    ) * 1000

    return reranked, round(latency_ms, 2)


# ============================================================
# Top5 -> Generation Context
# ============================================================

def build_contexts(reranked):
    contexts = []

    for result in reranked:
        chunk = result["chunk"]

        contexts.append(
            {
                "source": chunk["source"],
                "heading_path": chunk["heading_path"],
                "content": chunk["content"],
            }
        )

    return contexts


# ============================================================
# 单次问答
# ============================================================

async def ask(question):
    total_start = time.perf_counter()

    print()
    print("[1/2] Retrieving...")

    reranked, retrieval_ms = retrieve(
        question
    )

    contexts = build_contexts(
        reranked
    )

    print(
        f"      RRF Top{CANDIDATE_K} "
        f"-> Rerank Top{FINAL_K} "
        f"({retrieval_ms:.2f} ms)"
    )

    print("[2/2] Generating...")

    result = await generator.generate_answer(
        question=question,
        contexts=contexts,
    )

    total_ms = (
        time.perf_counter() - total_start
    ) * 1000

    print()
    print("=" * 70)
    print("ANSWER")
    print("=" * 70)
    print(result["answer"])

    print()
    print("=" * 70)
    print("SOURCES")
    print("=" * 70)

    for source_id, item in enumerate(
        reranked,
        start=1,
    ):
        chunk = item["chunk"]

        print(
            f"[S{source_id}] "
            f"{item['rerank_score']:.6f}"
        )
        print(
            f"  source: {chunk['source']}"
        )
        print(
            f"  heading: {chunk['heading_path']}"
        )

    print()
    print("=" * 70)
    print("TRACE")
    print("=" * 70)
    print(
        f"retrieval: {retrieval_ms:.2f} ms"
    )
    print(
        f"generation: {result['latency_ms']:.2f} ms"
    )
    print(
        f"total: {total_ms:.2f} ms"
    )
    print(
        f"tokens: {result['total_tokens']}"
    )
    print(
        f"parse_success: {result['parse_success']}"
    )
    print(
        f"citations: {result['citations']}"
    )


# ============================================================
# CLI Demo
# ============================================================

async def main():
    initialize()

    try:
        while True:
            print()
            question = input(
                "Question (输入 exit 退出): "
            ).strip()

            if not question:
                continue

            if question.lower() in {
                "exit",
                "quit",
                "q",
            }:
                break

            try:
                await ask(question)

            except Exception as exc:
                print()
                print(
                    f"[ERROR] "
                    f"{type(exc).__name__}: {exc}"
                )

    finally:
        client = getattr(
            generator,
            "client",
            None,
        )

        if client is not None:
            close = getattr(
                client,
                "close",
                None,
            )

            if close is not None:
                result = close()

                if asyncio.iscoroutine(result):
                    await result


if __name__ == "__main__":
    asyncio.run(main())

