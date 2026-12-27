import asyncio
import importlib
import os
import time

from rank_bm25 import BM25Okapi

from src.retrieval.postgres_store import (
    PostgresCorpus,
    V1_CORPUS_NAME,
    V1_CORPUS_VERSION,
    database_url,
)


# ============================================================
# 复用已经冻结、验证过的模块
# ============================================================

heading_chunker = importlib.import_module(
    "src.ingestion.3_heading_recursive_chunker"
)

heading_eval = importlib.import_module(
    "evaluation.retrieval.5_heading_eval"
)

heading_rerank_eval = importlib.import_module(
    "evaluation.retrieval.5_heading_rerank_eval"
)

dense_module = importlib.import_module(
    "src.retrieval.2_dense_retriever"
)

rerank_module = importlib.import_module(
    "src.retrieval.4_rerank_retriever"
)

generator = importlib.import_module(
    "src.generation.4_qwen_flash_generator"
)


# ============================================================
# 冻结参数
# ============================================================

CANDIDATE_K = 20
FINAL_K = 5

chunks = None
chunk_vectors = None
bm25 = None
postgres_corpus = None


def rerank_model():
    return os.getenv("RAG_RERANK_MODEL") or rerank_module.RERANK_MODEL


# ============================================================
# 初始化
# ============================================================

def initialize():
    global chunks, chunk_vectors, bm25, postgres_corpus

    generator_model = generator.configured_model()

    print("=" * 70)
    print("RAG DEMO INITIALIZING")
    print("=" * 70)

    url = database_url()
    if url:
        name = os.getenv("RAG_CORPUS_NAME") or V1_CORPUS_NAME
        version = os.getenv("RAG_CORPUS_VERSION") or V1_CORPUS_VERSION
        postgres_corpus = PostgresCorpus(url, name, version)
        chunks = postgres_corpus.load_chunks()
        bm25 = BM25Okapi([
            heading_rerank_eval.tokenize(chunk["retrieval_text"])
            for chunk in chunks
        ])
        chunk_vectors = None
        print(f"Storage: PostgreSQL ({name} / {version}, {postgres_corpus.embedding_model})")
    else:
        postgres_corpus = None
        _, chunks = heading_chunker.load_and_chunk_corpus()
        chunk_vectors = heading_eval.load_or_create_heading_embeddings(chunks)
        bm25 = heading_eval.build_heading_bm25(chunks)
        print(f"Storage: file cache, embedding shape {chunk_vectors.shape}")
    print()
    print(f"Chunks: {len(chunks)}")
    print(f"Retrieval: Heading-aware + BM25 Top20 + Dense Top20 + RRF Top20 + {rerank_model()} Top5")
    print(f"Generator: {generator_model}")
    print("Ready.")


# ============================================================
# Frozen Retrieval
# ============================================================

def retrieve(question):
    start = time.perf_counter()

    # 1. Query Embedding
    model = postgres_corpus.embedding_model if postgres_corpus is not None else dense_module.EMBED_MODEL
    query_vector = dense_module.embed_for_model([question], model, input_type="query")[0]

    # 2. BM25 Top20 + Dense Top20 -> RRF Top20
    if postgres_corpus is not None:
        dense_indices = postgres_corpus.dense_top_k(query_vector, CANDIDATE_K)
        candidate_indices = heading_rerank_eval.fuse_top20(question, dense_indices, bm25)
    else:
        candidate_indices = heading_rerank_eval.rrf_top20(
            query=question,
            query_vector=query_vector,
            chunk_vectors=chunk_vectors,
            bm25=bm25,
        )

    # 3. RRF Top20 -> Qwen Reranker -> Top5
    reranked = rerank_module.rerank(
        query=question,
        candidate_indices=candidate_indices,
        chunks=chunks,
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

