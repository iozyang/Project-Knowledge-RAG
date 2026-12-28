"""Offline regression tests for both Web answer endpoints."""

import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx

with patch.dict(os.environ, {"DASHSCOPE_API_KEY": "offline-test"}):
    from demo import api


ANSWER = '中文、换行\n"引号"、反斜杠 \\ 和 🌏 [S1]'
RAW = json.dumps({"answer": ANSWER, "citations": ["S1"]})
USAGE = SimpleNamespace(prompt_tokens=12, completion_tokens=8, total_tokens=20)
HIT = {
    "chunk": {"source": "api.md", "heading_path": "参数", "content": "分页参数"},
    "rerank_score": 0.91,
}


class ProviderStream:
    def __init__(self, parts, finish="stop"):
        self.parts = parts
        self.finish = finish
        self.closed = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        self.closed = True

    async def __aiter__(self):
        for text in [None, *self.parts]:
            choice = SimpleNamespace(delta=SimpleNamespace(content=text), finish_reason=None)
            yield SimpleNamespace(choices=[choice], usage=None)
        choice = SimpleNamespace(delta=SimpleNamespace(content=None), finish_reason=self.finish)
        yield SimpleNamespace(choices=[choice], usage=None)
        yield SimpleNamespace(choices=[], usage=USAGE)


def frames(response):
    result = []
    for frame in response.text.strip().split("\n\n"):
        event, data = frame.splitlines()
        result.append((event.removeprefix("event: "), json.loads(data.removeprefix("data: "))))
    return result


class AskStreamTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {"GENERATOR_MODEL": "offline-model"}))
        self.retrieve = self.enterContext(patch.object(api.cli, "retrieve", return_value=([HIT], 12.5)))
        self.rewrite = self.enterContext(patch.object(
            api.query_rewriter, "rewrite_question", new_callable=AsyncMock,
            return_value=api.query_rewriter.RewriteDecision("完整问题")
        ))
        self.create = self.enterContext(patch.object(
            api.stream_generator.client.chat.completions, "create", new_callable=AsyncMock
        ))
        self.web = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=api.app), base_url="http://test"
        )
        self.addAsyncCleanup(self.web.aclose)

    async def test_stream_matches_original_endpoint(self):
        request = {"question": "追问", "history": [{"question": "问题", "answer": "回答"}]}
        self.create.return_value = SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=RAW))], usage=USAGE
        )
        original = await self.web.post("/api/ask", json=request)
        self.assertEqual(original.status_code, 200)
        self.assertNotIn("stream", self.create.await_args.kwargs)
        prompt = self.create.await_args.kwargs["messages"][-1]["content"]
        self.assertIn("Original user question:\n\n追问", prompt)
        self.assertIn("Resolved retrieval question:\n\n完整问题", prompt)
        provider = ProviderStream("```json\n" + RAW + "\n```")
        self.create.return_value = provider
        response = await self.web.post("/api/ask/stream", json=request)
        self.assertTrue(response.headers["content-type"].startswith("text/event-stream"))
        events = frames(response)
        self.assertEqual([e for e, _ in events[:4]], ["status", "status", "sources", "status"])
        self.assertEqual([d["stage"] for e, d in events if e == "status"],
                         ["rewrite", "retrieval", "generation"])
        deltas = [d["text"] for e, d in events if e == "delta"]
        self.assertGreater(len(deltas), 1)
        self.assertEqual("".join(deltas), ANSWER)
        self.assertEqual(events[-1][0], "done")
        final = events[-1][1]
        self.assertEqual(final["trace"]["tokens"], 20)
        self.assertTrue(final["trace"]["parse_success"])
        self.assertEqual(final["sources"], events[2][1]["sources"])
        self.assertEqual(final["citations"], ["S1"])
        self.assertTrue(final["config"]["query_rewrite"])
        self.assertEqual(final["config"]["generator"], "offline-model")
        self.assertEqual(final["retrieval_query"], "完整问题")
        self.assertNotIn("raw_response", final)
        expected = original.json()
        for key in ("total_ms", "generation_ms", "rewrite_ms"):
            final["trace"].pop(key)
            expected["trace"].pop(key)
        self.assertEqual(final, expected)
        self.assertEqual(self.retrieve.call_count, 2)
        self.retrieve.assert_called_with("完整问题")
        self.assertTrue(self.create.await_args.kwargs["stream"])
        self.assertEqual(self.create.await_args.kwargs["messages"][-1]["content"], prompt)
        self.assertTrue(provider.closed)

    async def test_partial_answer_and_disconnect_close_upstream(self):
        provider = ProviderStream(['{"answer":"第一段', '第二段","citations":[]}'])
        self.create.return_value = provider
        events = api.stream_events("问题", [])
        try:
            async for frame in events:
                if frame.startswith("event: delta"):
                    self.assertIn("第一段", frame)
                    self.assertNotIn("第二段", frame)
                    break
            else:
                self.fail("No partial answer")
            self.assertFalse(provider.closed)
        finally:
            await events.aclose()
        self.assertTrue(provider.closed)
        self.rewrite.assert_not_awaited()

    async def test_literal_newline_inside_answer_json_is_preserved(self):
        raw = RAW.replace("\\n", "\n")
        self.create.return_value = SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=raw))], usage=USAGE
        )
        sync = await self.web.post("/api/ask", json={"question": "测试"})
        self.assertEqual(sync.json()["answer"], ANSWER)
        self.assertTrue(sync.json()["trace"]["parse_success"])
        self.create.return_value = ProviderStream(raw)
        response = await self.web.post("/api/ask/stream", json={"question": "测试"})
        events = frames(response)
        self.assertEqual(events[-1][0], "done")
        self.assertEqual(events[-1][1]["answer"], ANSWER)
        self.assertEqual("".join(item["text"] for event,item in events if event == "delta"), ANSWER)

    async def test_broken_stream_never_commits_partial_answer(self):
        for raw, reason in [('{"answer":"一半', "stop"), (RAW, "length"), ("", None)]:
            with self.subTest(reason=reason):
                self.create.return_value = ProviderStream([raw], reason)
                response = await self.web.post("/api/ask/stream", json={"question": "测试"})
                events = frames(response)
                self.assertEqual(events[-1][0], "error")
                self.assertEqual(events[-1][1]["stage"], "generation")
                self.assertNotIn("done", [e for e, _ in events])

    async def test_validation_and_retrieval_failure(self):
        for endpoint in ["/api/ask", "/api/ask/stream"]:
            for question, status in [("   ", 400), ("", 422), ("a" * 1001, 422)]:
                response = await self.web.post(endpoint, json={"question": question})
                self.assertEqual(response.status_code, status)
        self.retrieve.assert_not_called()
        self.retrieve.side_effect = RuntimeError("private provider detail")
        response = await self.web.post("/api/ask/stream", json={"question": "测试"})
        self.assertNotIn("private provider detail", response.text)
        self.assertEqual(frames(response)[-1][1]["stage"], "retrieval")
        self.create.assert_not_awaited()

    async def test_clarification_stops_before_retrieval(self):
        self.rewrite.return_value = api.query_rewriter.RewriteDecision("它的默认值是多少？", "你指 size 还是 current？")
        payload = {"question": "它的默认值是多少？", "history": [{"question": "有哪些分页参数？", "answer": "size 和 current"}]}
        sync = await self.web.post("/api/ask", json=payload)
        stream = await self.web.post("/api/ask/stream", json=payload)
        self.assertEqual(sync.json()["kind"], "clarification")
        events = frames(stream)
        self.assertEqual([name for name, _ in events], ["status", "done"])
        self.assertIn("size 还是 current", events[-1][1]["answer"])
        self.retrieve.assert_not_called()
        self.create.assert_not_awaited()

    async def test_standalone_acknowledgement_skips_models_and_retrieval(self):
        history = [{"question": "它的默认值是多少？", "answer": "你指 size 还是 current？", "kind": "clarification"}]
        for question in (
            "好的。", "ＯＫ！", "谢谢！", "知道了",
            "OK我明白了", "ＯＫ， 我明白了！", "嗯，知道了，谢谢。",
        ):
            payload = {"question": question, "history": history}
            sync = await self.web.post("/api/ask", json=payload)
            stream = await self.web.post("/api/ask/stream", json=payload)
            self.assertEqual(sync.status_code, 200)
            self.assertEqual(frames(stream), [("done", sync.json())])
            self.assertEqual(sync.json()["kind"], "acknowledgement")
            self.assertEqual(sync.json()["sources"], [])
            if question == "好的。":
                self.assertIn("指哪一项", sync.json()["answer"])
        self.rewrite.assert_not_awaited()
        self.retrieve.assert_not_called()
        self.create.assert_not_awaited()

    async def test_acknowledgement_does_not_load_corpus_index(self):
        corpus = SimpleNamespace(corpus_id=2)
        with patch.object(api, "require_corpus", return_value=corpus) as lookup, patch.object(
            api, "request_index", new_callable=AsyncMock
        ) as load_index:
            for endpoint in ("/api/ask", "/api/ask/stream"):
                response = await self.web.post(endpoint, json={"question": "OK我明白了", "corpus_id": 2})
                data = frames(response)[0][1] if endpoint.endswith("/stream") else response.json()
                self.assertEqual(response.status_code, 200)
                self.assertEqual(data["kind"], "acknowledgement")
                self.assertEqual(data["corpus_id"], 2)
            lookup.assert_called_with(2)
            load_index.assert_not_awaited()

    async def test_question_starting_with_acknowledgement_still_retrieves(self):
        for question in ("ok，那我问你，检索阶段的工作原理", "好的，那接下来怎么做？", "谢谢，size 的默认值是多少？"):
            self.create.return_value = ProviderStream([RAW])
            response = await self.web.post("/api/ask/stream", json={"question": question})
            events = frames(response)
            self.assertEqual(events[0][1]["stage"], "retrieval")
            self.assertEqual(events[-1][1]["question"], question)
            self.retrieve.assert_called_with(question)
        self.assertEqual(self.retrieve.call_count, 3)

    async def test_independent_new_question_skips_rewrite(self):
        self.create.return_value = ProviderStream([RAW])
        question = "这个 RAG 项目使用什么数据库？"
        response = await self.web.post("/api/ask/stream", json={
            "question": question, "history": [{"question": "有哪些电影？", "answer": "项目是影片分析。"}],
        })
        events = frames(response)
        self.assertEqual(events[0][1]["stage"], "retrieval")
        self.rewrite.assert_not_awaited()
        self.retrieve.assert_called_once_with(question)

    async def test_explicit_corpus_is_used_on_each_request(self):
        self.create.side_effect = lambda **kwargs: ProviderStream([RAW])
        base = SimpleNamespace(corpus_id=1, url="mock-url")
        other = SimpleNamespace(corpus=SimpleNamespace(corpus_id=2))
        index = SimpleNamespace(corpus=base)
        with patch.object(api.cli, "default_index", index), patch.object(
            api.cli, "postgres_index", return_value=other
        ) as open_index:
            for corpus_id in (2, 1, 2):
                response = await self.web.post("/api/ask/stream", json={"question": "测试", "corpus_id": corpus_id})
                events = frames(response)
                self.assertEqual(events[-1][1]["corpus_id"], corpus_id)
                self.retrieve.assert_called_with("测试", index=other if corpus_id == 2 else index)
                self.assertIs(api.cli.default_index, index)
            open_index.assert_called_with("mock-url", 2)
            open_index.side_effect = api.CorpusNotFoundError("该知识库版本不存在。")
            response = await self.web.post("/api/ask/stream", json={"question": "测试", "corpus_id": 3})
            self.assertEqual(response.status_code, 404)
            self.assertEqual(self.retrieve.call_count, 3)
