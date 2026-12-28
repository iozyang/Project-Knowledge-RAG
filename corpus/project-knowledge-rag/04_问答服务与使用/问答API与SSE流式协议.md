# Project Knowledge RAG 问答 API 与 SSE 协议

FastAPI 入口是 `demo/api.py`，前端由 `demo/static/index.html` 提供。两条问答路由共用 `answer_events`，按需执行查询改写、检索、重排、证据组装和生成。

## 接口地址与请求体

| 接口 | 用途 |
| --- | --- |
| `GET /` | 打开网页问答 |
| `GET /api/health` | 查看存储后端、模型名称、功能支持与历史上限 |
| `GET /api/corpora` | 列出已索引的语料版本、Embedding 模型、文档数和分块数 |
| `GET /api/corpora/{corpus_id}/documents` | 列出指定版本的文件及分块数量 |
| `GET /api/corpora/{corpus_id}/documents/{document_id}` | 按原有分块顺序返回带章节路径的已索引片段 |
| `POST /api/ask` | 在生成结束后返回完整 JSON |
| `POST /api/ask/stream` | 通过 SSE 按阶段发送来源和回答正文 |

两条问答路由接收同一个请求格式。 `question` 必填，去除首尾空白后使用，上限为 1000 字符。 `history` 可省略，最多 4 个问答对象，每个回答上限 1600 字符。空长度或字段类型不合法时返回 HTTP 422，全部由空白构成且通过长度校验的问题返回 HTTP 400。

可选的 `corpus_id` 选择 PostgreSQL 中的语料版本。浏览器按会话的绑定值发送该字段。省略时使用服务默认版本，指定的版本不存在时返回 HTTP 404。来源返回它所属版本内的文档 ID，证据栏可以用它打开所在章节。

```json
{
  "question": "那提问时也会生成吗？",
  "history": [
    {"question": "文档向量由谁生成？", "answer": "由语料导入阶段的 Embedding 模型生成。"}
  ]
}
```

## 流式请求按什么顺序返回

浏览器通过 `fetch` 向流式路由发送 POST 请求，然后读取 `text/event-stream` 响应。每帧由 `event:` 与 JSON 的 `data:` 组成，空行分隔。

1. `status` 表示当前阶段。带历史的问题先出现 `rewrite`，然后进入 `retrieval`。
2. `sources` 返回实际检索问题和证据列表。浏览器可以在模型回答结束前打开来源。
3. `status` 的 `generation` 提示即将生成正文。
4. 一个或多个 `delta` 事件返回新增正文，数据中的 `text` 可按顺序追加。
5. `done` 返回完整结果，浏览器用它完成 Markdown 排版并保存成功回答。

遇到有歧义的追问时，`done` 可直接返回 `kind=clarification`，其中 `answer` 是澄清问题，来源暂为空。用户确认后进入正常检索流程。

流建立后的异常以 `error` 事件报告，附带阶段和提示。收到 `error` 或连接结束时缺少 `done`，浏览器会把该轮视为未完成。网页只在流式路径返回 404 或 405 时尝试旧接口。

## 完整响应有哪些字段

完整 JSON 接口的响应与 SSE 的 `done` 同结构。 `question` 是原问题， `retrieval_query` 是实际检索问题， `answer` 是回答， `citations` 是引用编号列表。 `sources` 的每个元素包含 `source_id`、`source`、`heading`、`content`、`rerank_score`。

`trace` 包含改写、检索、生成和总耗时，生成调用 Token 数及 JSON 解析状态。 `config` 包含是否改变了查询文本、候选与最终证据数量设置以及生成模型。供应商未返回 Token 数时， `trace.tokens` 为 `null`。
