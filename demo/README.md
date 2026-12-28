# Demo

冻结后的端到端问答演示。检索与生成都复用已经固定的 Pipeline，不在这里改 Chunking、Rerank 或 Prompt。

```text
Heading-aware Section
→ Recursive Chunking (500 / 100)
→ BM25 Top20 + Dense Top20
→ RRF Top20
→ RAG_RERANK_MODEL
→ Final Top5
→ GENERATOR_MODEL + G1.1
```

包含两个入口：

- `cli.py`：终端里逐条提问
- `api.py`：FastAPI，并托管 `static/index.html`

Web 支持多个独立会话。页面可以回看完整对话，每次提交仅附带当前会话最近四轮成功问答，用于把追问改写为独立的检索问题。新对话从空上下文开始。答案仍基于本轮检索证据，Top5 证据支撑不了问题核心时，回答是 `根据现有资料无法确定。`。CLI 逐题独立处理。

Web 的追问改写由 [5_query_rewrite_generator.py](../src/generation/5_query_rewrite_generator.py) 负责，改写请求失败或返回格式无效时回退到原问题。CLI、E4 评测和完整响应接口使用 [4_!_llm_generator.py](../src/generation/4_!_llm_generator.py)。网页默认使用 [4_2_llm_stream_generator.py](../src/generation/4_2_llm_stream_generator.py) 逐段返回正文。两种生成方式共用证据格式、提示词、采样参数和最终 JSON 解析逻辑。在线模型由 [model_client.py](../src/generation/model_client.py) 读取 `GENERATOR_MODEL`，历史 E4 评测仍显式指定实验模型。

---

## 目录

```text
demo/
├─ api.py              # FastAPI 入口
├─ cli.py              # CLI 入口，检索逻辑也供 API 复用
├─ static/index.html   # Web UI
└─ README.md
```

命令都在仓库根目录执行。`demo` 会导入 `src/` 和 `evaluation/`，不在 `demo/` 目录里启动。

---

## 启动前

在仓库根目录安装依赖，并按 `.env.example` 准备 `.env`：

```powershell
pip install -r requirements.txt
```

```env
DASHSCOPE_API_KEY=your_api_key
DASHSCOPE_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
GENERATOR_MODEL=deepseek-v4.1-flash-1017
```

生成器使用百炼连接配置。更换生成模型时，修改 `GENERATOR_MODEL` 并重启 CLI 或 Web。启用 Voyage 时，Embedding 和重排使用 `VOYAGE_API_KEY`。

---

设置 `DATABASE_URL` 后，API 和 CLI 使用 PostgreSQL。启动数据库并导入语料的步骤见 [数据库指南](../database/README.md)。

## CLI

```powershell
python -m demo.cli
```

启动时会加载语料 Chunk、Embedding 和 BM25。看到 `Ready.` 之后输入问题。`exit`、`quit` 或 `q` 退出。

每次提问打印三块结果：

- **Answer**：带 `[S1]` 这类行内引用的回答
- **Sources**：Top5 的文件、标题路径和 Rerank 分数
- **Trace**：检索耗时、生成耗时、总耗时、Token 和 JSON 是否解析成功

---

## Web

```powershell
python -m uvicorn demo.api:app --host 127.0.0.1 --port 8000
```

| 地址 | 作用 |
| --- | --- |
| http://127.0.0.1:8000 | 问答页面 |
| http://127.0.0.1:8000/docs | Swagger |
| `GET /api/health` | 当前检索链路、默认语料版本和生成模型 |
| `GET /api/corpora` | 已导入的可检索语料版本 |
| `GET /api/corpora/{corpus_id}/documents` | 指定语料版本的文件和分块数量 |
| `GET /api/corpora/{corpus_id}/documents/{document_id}` | 指定版本中文档的章节路径和分块内容 |
| `POST /api/ask` | 一次返回完整的 JSON，兼容原有客户端 |
| `POST /api/ask/stream` | 使用相同请求体，按 SSE 协议分阶段返回，网页默认使用此接口 |

页面支持深浅主题和移动端侧栏。顶部模型名称打开模型配置。输入框旁的「项目知识库」支持在网页选择已入库的版本，并浏览文件和章节。会话保留绑定的版本，选择其他版本时另开会话。曾经保存但没有版本信息的会话，需要在继续问答前确认原版本。

- 按 Enter 发送，Shift + Enter 换行，Ctrl / ⌘ + Shift + O 新建对话。等待回答时可停止浏览器请求，后台已发起的模型调用仍可能继续。
- 点击回答中的 `S1` 等引用可在右侧证据栏定位并展开对应原文。点击回答下方的「来源」可查看该轮的全部文档片段、标题路径和重排分数。流式回答完成后，侧栏会标出实际引用的片段。右上角的侧栏按钮可以重新打开证据栏，Esc 可以收起它。「检索详情」仍显示问题改写、分阶段耗时、生成调用 Token 数和解析状态。
- 在桌面端拖动两侧分界线调整宽度。左栏默认 260 像素，可调范围为 250–520 像素，展开时标题保持单行和固定字号。拖到 250 像素以后，左栏会保持该宽度，鼠标进入距页面左边缘 8 像素以内才会收起。证据栏默认 400 像素，可调范围为 200–800 像素，拖过最小宽度即收起。超过最大宽度停止扩展。窗口空间有限时会为中间的对话区预留宽度。
- 浏览器记住上次调好的宽度。双击分界线恢复默认宽度。也可以按 Tab 聚焦分界线，用左右方向键微调，按 Enter 收起。窗口宽度不超过 800 像素时，两侧改用抽屉，点击遮罩或关闭按钮即可返回聊天。
- 侧栏支持新建、切换、重命名和删除会话。对话和检索证据保存在当前站点的浏览器本地存储中，不写入 PostgreSQL。刷新页面会恢复当前对话。清除浏览器站点数据或在「对话设置」中清空对话会删除这些记录。

`POST /api/ask` 的响应字段：

```text
question
answer
citations
retrieval_query  实际用于检索的问题
sources[]        source_id / source / heading / content / rerank_score
trace            rewrite_ms / retrieval_ms / generation_ms / total_ms / tokens / parse_success
config           query_rewrite / candidate_k / final_k / generator
```

问题不能为空，最长 1000 字。可选字段 `history` 接收最多四个 `{"question": "...", "answer": "..."}` 对象，按时间从早到晚排列。省略 `history` 时直接检索原问题。

可选的 `corpus_id` 选择 PostgreSQL 中的语料版本。带历史时，明确的独立问题仍直接检索。需要补足上下文时调用改写模型，歧义需要由用户确认时，结果带 `kind=clarification`，其中 `answer` 是澄清问题。下一轮可将这次交互以相同的 `kind` 标记提交到历史。

只发送「好的」「谢谢」「OK我明白了」等确认或感谢时，接口返回 `kind=acknowledgement`。这类消息直接获得简短回复，跳过查询改写、检索和生成，也不占用网页的追问历史窗口。「好的，那接下来怎么做？」等包含实际问题的消息按正常流程处理。

### 流式问答

启动或重启本地服务后，确认 `GET /api/health` 返回 `"streaming": true`。在 PowerShell 中可以直接观察逐段返回的内容。

```powershell
curl.exe -N -H 'Content-Type: application/json' --data-raw '{"question":"按地区分页查询电影数量用哪个接口？"}' http://127.0.0.1:8000/api/ask/stream
```

接口返回 `text/event-stream`。每个事件包含 `event` 和 JSON 格式的 `data` 两行，以空行分隔。

1. `status` 通过 `stage` 和 `message` 通知当前阶段。带历史的问题先进入 `rewrite`，然后依次进入 `retrieval` 和 `generation`。
2. `sources` 在生成前提供 `retrieval_query` 和 `sources`，可以先查阅证据。
3. `delta` 的 `text` 是新增正文。按到达顺序拼接即可，模型返回的 JSON 外壳和引用数组不会显示在正文中。
4. `done` 的数据结构与 `/api/ask` 相同，包含完整回答、引用、来源、耗时和生成调用的 Token 用量。页面以它为准完成排版并保存回答。供应商未返回用量时 `trace.tokens` 为 `null`。

请求参数校验失败会在建立流之前返回 HTTP 400 或 422。流开始后的失败以 `error` 事件结束，携带 `stage` 和 `message`。如果连接关闭时没有收到 `done`，客户端应将回答视为未完成。停止、断流或出错的内容不会进入后续问答历史。网页只在流式路由返回 404 或 405 时尝试原接口，避免中途失败后重复调用模型。

离线回归测试可在仓库根目录执行 `python -m unittest discover -s tests -v`，不需要启动数据库或请求外部模型。

在线 Demo：https://project-knowledge-rag.onrender.com
