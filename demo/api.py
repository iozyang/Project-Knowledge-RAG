import asyncio
import importlib
import inspect
import json
import logging
import re
import time
from contextlib import aclosing, asynccontextmanager
from pathlib import Path
from typing import Literal
from unicodedata import normalize

from fastapi import FastAPI, HTTPException, Path as PathParam
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field

from demo import cli
from src.retrieval.postgres_store import CorpusNotFoundError, PostgresCorpus, list_corpora

query_rewriter = importlib.import_module("src.generation.5_query_rewrite_generator")

stream_generator = importlib.import_module("src.generation.4_2_llm_stream_generator")
logger = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).resolve().parent / "static"
MAX_HISTORY_TURNS = 4
THANKS_PHRASES = ("谢谢你的解释", "感谢你的解释", "谢谢你", "感谢你", "谢谢", "感谢", "多谢", "thankyou", "thanks", "thx")
ACKNOWLEDGEMENT = re.compile(
    "|".join(THANKS_PHRASES)
    + r"|好(?:的|嘞|吧)?|嗯+|收到(?:了|啦)?|(?:我)?(?:知道|明白|了解|懂)(?:了|啦)|okay|ok|gotit"
)


class ConversationTurn(BaseModel):
    question: str = Field(min_length=1, max_length=1000)
    answer: str = Field(min_length=1, max_length=1600)
    kind: Literal["clarification"] | None = None


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=1000)
    history: list[ConversationTurn] = Field(default_factory=list, max_length=MAX_HISTORY_TURNS)
    corpus_id: int | None = Field(default=None, gt=0, le=2**63 - 1, strict=True)


@asynccontextmanager
async def lifespan(app: FastAPI):
    cli.initialize()
    try:
        yield
    finally:
        close = getattr(cli.generator.client, "close", None)
        if close is not None:
            result = close()
            if inspect.isawaitable(result):
                await result


app = FastAPI(
    title="RAG Project Knowledge Demo",
    version="1.1.0",
    lifespan=lifespan,
)


@app.get("/")
async def index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/health")
async def health():
    corpus = cli.default_index.corpus if cli.default_index else None
    return {
        "status": "ok",
        "storage": "postgresql" if corpus else "file_cache",
        "retrieval": "heading-aware + BM25 Top20 + Dense Top20 + RRF Top20 + Rerank Top5",
        "embedding_model": corpus.embedding_model if corpus else cli.dense_module.EMBED_MODEL,
        "default_corpus_id": corpus.corpus_id if corpus else None,
        "rerank_model": cli.rerank_model(),
        "generator": cli.generator.configured_model(),
        "query_rewrite": True,
        "streaming": True,
        "max_history_turns": MAX_HISTORY_TURNS,
    }


def configured_corpus():
    return cli.default_index.corpus if cli.default_index else None


def require_corpus(corpus_id):
    default = configured_corpus()
    if default is None:
        raise HTTPException(status_code=404, detail="当前服务使用文件缓存。")
    try:
        return default if default.corpus_id == corpus_id else PostgresCorpus(default.url, corpus_id=corpus_id)
    except CorpusNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/api/corpora")
def corpora():
    default = configured_corpus()
    return {"corpora": list_corpora(default.url) if default else []}


@app.get("/api/corpora/{corpus_id}/documents")
def corpus_documents(corpus_id: int = PathParam(gt=0, le=2**63 - 1)):
    return {"documents": require_corpus(corpus_id).list_documents()}


@app.get("/api/corpora/{corpus_id}/documents/{document_id}")
def corpus_document(
    corpus_id: int = PathParam(gt=0, le=2**63 - 1),
    document_id: int = PathParam(gt=0, le=2**63 - 1),
):
    try:
        return require_corpus(corpus_id).read_document(document_id)
    except CorpusNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


async def request_index(corpus_id):
    if corpus_id is None:
        return None
    default = configured_corpus()
    if default is None:
        raise HTTPException(status_code=404, detail="当前服务使用文件缓存。")
    if default.corpus_id == corpus_id:
        return cli.default_index
    try:
        return await asyncio.to_thread(cli.postgres_index, default.url, corpus_id)
    except CorpusNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


def validated_question(request):
    question = request.question.strip()
    if not question:
        raise HTTPException(status_code=400, detail="question 不能为空")
    return question


def build_sources(reranked):
    sources = []
    for index, item in enumerate(reranked, start=1):
        chunk = item["chunk"]
        sources.append({
            "source_id": f"S{index}",
            "source": chunk["source"],
            "heading": chunk["heading_path"],
            "content": chunk["content"],
            "rerank_score": round(float(item["rerank_score"]), 6),
        })
        if "document_id" in chunk:
            sources[-1]["document_id"] = chunk["document_id"]
    return sources


def acknowledgement_reply(question: str, history: list[ConversationTurn]) -> str | None:
    """Match the entire message as one or more acknowledgements."""
    text = re.sub(r"[\s。.!！,，、~～…]+", "", normalize("NFKC", question).casefold())
    if not text:
        return None
    end = 0
    thanked = False
    for phrase in ACKNOWLEDGEMENT.finditer(text):
        if phrase.start() != end:
            return None
        end = phrase.end()
        thanked |= phrase.group() in THANKS_PHRASES
    if end != len(text):
        return None
    if thanked:
        return "不客气。"
    if history and history[-1].kind == "clarification":
        return "好的，确认后告诉我你指哪一项就行。"
    return "好，有需要可以继续问。"


async def prepare_ask(request: AskRequest):
    question = validated_question(request)
    reply = acknowledgement_reply(question, request.history)
    if reply is None:
        return question, await request_index(request.corpus_id), None

    corpus = configured_corpus()
    if request.corpus_id is not None:
        corpus = await asyncio.to_thread(require_corpus, request.corpus_id)
    return question, None, {
        "kind": "acknowledgement",
        "question": question,
        "answer": reply,
        "retrieval_query": None,
        "sources": [],
        "citations": [],
        "corpus_id": corpus.corpus_id if corpus else None,
        "trace": {},
        "config": {"query_rewrite": False},
    }


async def answer_events(question, history, *, stream, index=None):
    """Both endpoints use the same query rewrite, retrieval and final payload."""
    total_start = time.perf_counter()
    retrieval_query = question
    rewrite_ms = 0.0
    corpus = index.corpus if index is not None else configured_corpus()
    corpus_id = corpus.corpus_id if corpus else None
    if history and query_rewriter.needs_context_check(question):
        yield "status", {"stage": "rewrite", "message": "正在理解追问…"}
        rewrite_start = time.perf_counter()
        decision = await query_rewriter.rewrite_question(
            question, [turn.model_dump(exclude_none=True) for turn in history]
        )
        rewrite_ms = (time.perf_counter() - rewrite_start) * 1000
        if decision.clarification:
            yield "done", {
                "kind": "clarification",
                "question": question,
                "answer": decision.clarification,
                "retrieval_query": None,
                "sources": [],
                "citations": [],
                "corpus_id": corpus_id,
                "trace": {"rewrite_ms": round(rewrite_ms, 2)},
                "config": {"query_rewrite": False},
            }
            return
        retrieval_query = decision.query

    yield "status", {"stage": "retrieval", "message": "正在检索文档并重排…"}
    options = {"index": index} if index is not None else {}
    reranked, retrieval_ms = await asyncio.to_thread(cli.retrieve, retrieval_query, **options)
    contexts = cli.build_contexts(reranked)
    sources = build_sources(reranked)
    yield "sources", {"retrieval_query": retrieval_query, "sources": sources, "corpus_id": corpus_id}
    yield "status", {"stage": "generation", "message": "正在生成回答…"}

    if stream:
        events = stream_generator.generate_answer_stream(retrieval_query, contexts, original_question=question)
        async with aclosing(events):
            async for event, data in events:
                if event == "done":
                    generation = data
                    break
                yield event, data
            else:
                raise stream_generator.IncompleteAnswerError("回答流提前结束，请重试。")
    else:
        generation = await cli.generator.generate_answer(
            question=retrieval_query, contexts=contexts, original_question=question
        )

    yield "done", {
        "question": question,
        "retrieval_query": retrieval_query,
        "answer": generation["answer"],
        "citations": generation["citations"],
        "sources": sources,
        "corpus_id": corpus_id,
        "trace": {
            "rewrite_ms": round(rewrite_ms, 2),
            "retrieval_ms": retrieval_ms,
            "generation_ms": generation["latency_ms"],
            "total_ms": round((time.perf_counter() - total_start) * 1000, 2),
            "tokens": generation["total_tokens"],
            "parse_success": generation["parse_success"],
        },
        "config": {
            "query_rewrite": retrieval_query != question,
            "candidate_k": cli.CANDIDATE_K,
            "final_k": cli.FINAL_K,
            "generator": generation["model"],
        },
    }


@app.post("/api/ask")
async def ask(request: AskRequest):
    question, index, reply = await prepare_ask(request)
    if reply is not None:
        return reply
    try:
        async for event, data in answer_events(question, request.history, stream=False, index=index):
            if event == "done":
                return data
    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=f"{type(exc).__name__}: {exc}",
        ) from exc


def sse(event, data):
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


async def stream_events(question, history, index=None):
    stage = "retrieval"
    try:
        async with aclosing(answer_events(question, history, stream=True, index=index)) as events:
            async for event, data in events:
                if event == "status":
                    stage = data["stage"]
                yield sse(event, data)
    except Exception as exc:
        # Headers have already been sent. Keep provider details out of the stream.
        logger.warning("Ask stream failed at %s (%s)", stage, type(exc).__name__)
        message = {
            "rewrite": "追问改写失败，请重试。",
            "retrieval": "文档检索失败，请检查检索服务或稍后重试。",
            "generation": "回答生成失败，请检查生成模型或稍后重试。",
        }[stage]
        if isinstance(exc, stream_generator.IncompleteAnswerError):
            message = str(exc)
        yield sse("error", {"stage": stage, "message": message})


@app.post(
    "/api/ask/stream",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/event-stream": {"schema": {"type": "string"}}}}},
)
async def ask_stream(request: AskRequest):
    """Stream status, sources and answer deltas, ending with done or error."""
    question, index, reply = await prepare_ask(request)
    events = [sse("done", reply)] if reply is not None else stream_events(question, request.history, index)
    return StreamingResponse(
        events,
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
    )
