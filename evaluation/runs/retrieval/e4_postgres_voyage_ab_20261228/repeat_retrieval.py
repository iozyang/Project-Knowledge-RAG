from datetime import datetime, timedelta, timezone
from importlib import import_module
import json
from pathlib import Path
import sys
import time

import httpx

sys.path.insert(0, str(Path.cwd()))
from demo import cli
from src.retrieval.heading_index import CANDIDATE_K, RRF_K, fuse_top20
from src.retrieval.postgres_store import PostgresCorpus, require_database_url
from src.retrieval_cache import load_answerable_benchmark

metrics = import_module("evaluation.retrieval.4_rerank_eval")
out = Path("evaluation/runs/retrieval/e4_postgres_voyage_ab_20261228")
out.mkdir(parents=True, exist_ok=True)
trace_path = out / "trace.jsonl"
corpus = PostgresCorpus(require_database_url(), "dalian-neusoft-movie-analysis", "P1-10MD-v2")
index = cli.postgres_index(corpus.url, corpus.corpus_id)
model = cli.rerank_model()
questions = load_answerable_benchmark()
started = datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds")
details = {
    "experiment": "E4-Heading-Reranker-AB, PostgreSQL repeat",
    "started_at": started,
    "corpus": corpus.name, "version": corpus.version,
    "chunk_count": len(index.chunks), "question_count": len(questions),
    "embedding": corpus.embedding_model, "reranker": model,
    "generator": "not part of retrieval evaluation",
    "candidate_k": CANDIDATE_K, "final_k": cli.FINAL_K, "rrf_k": RRF_K,
    "dense_strategy": "pgvector cosine distance",
}
verified = {row["id"]: row for row in map(json.loads, trace_path.read_text(encoding="utf-8").splitlines())} if trace_path.exists() else {}
if (out / "config.json").exists():
    saved = json.loads((out / "config.json").read_text(encoding="utf-8"))
    details["started_at"] = saved["started_at"]
    if details != saved:
        raise RuntimeError("Existing experiment settings differ.")
(out / "config.json").write_text(json.dumps(details, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps(details, ensure_ascii=False), flush=True)
pending = [q for q in questions if q["id"] not in verified]
if pending:
    vectors = cli.dense_module.embed_for_model(
        [q["question"] for q in pending], corpus.embedding_model, input_type="query"
    )
    if len(vectors) != len(pending):
        raise ValueError("Mismatched query vector count.")
else:
    vectors = []
strategies = ("dense_top20_rerank_top5", "rrf_top20_rerank_top5")

def evaluate_candidates(query, candidates, gold):
    for attempt in range(4):
        try:
            time.sleep(2)
            ranked = cli.rerank_module.rerank(query, candidates, index.chunks, top_n=cli.FINAL_K, model=model)
            return {
                "candidate_chunk_ids": [index.chunks[i]["chunk_id"] for i in candidates],
                "recall_at_5": metrics.evaluate_top5(ranked, gold)["recall_at_5"],
                "reranked_top5": metrics.build_rerank_trace(ranked, gold),
            }
        except httpx.HTTPStatusError as error:
            if error.response.status_code != 429 or attempt == 3:
                raise
            delay = error.response.headers.get("Retry-After", "22")
            print("429", str(error.response.json().get("detail", error.response.json().get("message", "")))[:300], "retry-after", delay, flush=True)
            time.sleep(max(22, min(60, int(delay))) if delay.isdecimal() else 22)

with trace_path.open("a", encoding="utf-8") as trace:
    for row, vector in zip(pending, vectors, strict=True):
        query = row["question"]
        dense = corpus.dense_top_k(vector, CANDIDATE_K)
        mixed = fuse_top20(query, dense, index.bm25)
        gold = row["gold_evidence"]
        entry = {"id": row["id"], "question": query, "question_type": row["question_type"],
                 "hop_type": row["hop_type"], "gold_evidence_ids": [x["evidence_id"] for x in gold]}
        entry[strategies[0]] = evaluate_candidates(query, dense, gold)
        entry[strategies[1]] = entry[strategies[0]] if mixed == dense else evaluate_candidates(query, mixed, gold)
        trace.write(json.dumps(entry, ensure_ascii=False) + "\n")
        trace.flush()
        verified[row["id"]] = entry
        print(len(verified), row["id"], *(entry[k]["recall_at_5"] for k in strategies), flush=True)

def summarize(rows):
    return {"n": len(rows), **{key: sum(row[key]["recall_at_5"] for row in rows) / len(rows) for key in strategies}}
rows = list(verified.values())
details["overall"] = summarize(rows)
details["single"] = summarize([row for row in rows if row["hop_type"] == "single"])
details["multi"] = summarize([row for row in rows if row["hop_type"] == "multi"])
details["cross_document"] = summarize([row for row in rows if row["question_type"] == "cross_document"])
details["finished_at"] = datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds")
(out / "summary.json").write_text(json.dumps(details, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps(details["overall"]))
