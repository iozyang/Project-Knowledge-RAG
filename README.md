# Project Knowledge RAG

**[中文](./README.md) | [English](./README_EN.md)**

> 一个面向真实软件项目知识检索与面试式项目问答的 RAG 系统，强调固定 Benchmark、证据约束回答、来源引用，以及证据不足时的拒答能力。

**[在线 Demo](https://project-knowledge-rag.onrender.com)** · **[Swagger API](https://project-knowledge-rag.onrender.com/docs)** · **[实验文档](./evaluation/docs/)** · **[Benchmark](./benchmark/)**

当前版本 **[v1.1.0](https://github.com/iozyang/Project-Knowledge-RAG/releases/tag/v1.1.0)**。更新记录见 [Releases](https://github.com/iozyang/Project-Knowledge-RAG/releases)。

> 在线 Demo 部署于 Render Free。长时间无访问后首次请求可能需要等待冷启动。

---

## 从提问到核对原文

选择知识库和版本，问“按地区分页查询电影数量用哪个接口？”，再追问“那每页默认多少条？”。点击答案中的引用，可以在证据侧栏核对参数表、所在章节和重排分数。

- **知识库与版本**。仓库提供[电影分析项目](./corpus/dalian-neusoft-movie-analysis/)和[RAG 系统本身](./corpus/project-knowledge-rag/)两套 Markdown 语料。数据库模式下每个会话绑定一个版本，文件模式只使用随仓库提供的电影项目快照。
- **多轮问答**。网页在浏览器本地保存会话，每次最多发送最近 4 轮有效问答。系统会补全追问中的指代，存在歧义时先澄清。单独回复“谢谢”等确认语会跳过检索和生成。
- **流式输出与证据核验**。网页通过 SSE 逐段展示回答，支持查看检索问题、浏览文档章节和调整两侧栏宽度。CLI 逐题独立处理。
- **检索复测**。在 45 道可回答题上，PostgreSQL + voyage-4 + rerank-3 的混合检索 Recall@5 为 **90.22%**，单路向量检索为 **89.85%**。[复测记录](./evaluation/runs/retrieval/e4_postgres_voyage_ab_20261228/)只评估检索。下文保留早期 Qwen 配置的实验结果，便于复现。

## 历史基准实验结果


### Retrieval

最终冻结的检索链路：

```text
Heading-aware Section
→ Recursive Chunking (500 / 100)
→ heading_path + content
→ BM25 Top20 + Dense Top20
→ RRF Top20
→ Qwen Reranker
→ Final Top5
```

| 指标 | 结果 |
| --- | ---: |
| Hit@5 | **97.78%** |
| Recall@5 | **90.74%** |
| MRR@5 | **77.48%** |
| Candidate K | **20** |
| Final K | **5** |
| Gold Evidence Chunk Coverage | **73 / 73（100%）** |

最高 Recall 的备选方案 `Recursive + Raw Union → Reranker` 达到 **91.48% Recall@5**，但平均需要 **31.71 个 Reranker 候选**。

最终冻结的 Heading-aware + RRF 方案只牺牲 **0.74 个百分点**的 Recall，却将 Reranker 候选规模减少约 **36.9%**，同时 MRR 更高（**77.48% vs. 77.07%**），因此作为效果、排序质量与候选预算之间的最终工程取舍。

### Generation

最终冻结的生成链路：

```text
Top5 Retrieved Contexts
→ G1.1 Grounded Prompt
→ qwen3.8-flash
→ JSON Answer + Inline [Sx] Citations
```

| 指标 | 结果 |
| --- | ---: |
| Answer Correctness | **93.61%** |
| Faithfulness | **94.29%** |
| Unsupported Claim Rate | **5.71%** |
| Citation Accuracy | **94.29%** |
| Citation Coverage | **95.61%** |
| Unanswerable Abstention | **5 / 5** |
| False Abstention | **0 / 45** |
| JSON Parse Success | **98%** |

---

## 在线问答架构

```mermaid
flowchart TD
    A[Web / API] --> B{Intent}
    B -->|Acknowledgement| C[Local reply]
    B -->|Follow-up| D[Query rewrite]
    D -->|Ambiguous| E[Clarification]
    D -->|Resolved| F[Retrieval query]
    B -->|Independent| F
    F --> G[BM25 Top 20]
    F --> H[Dense Top 20]
    G --> I[RRF Top 20]
    H --> I
    I --> J[Rerank Top 5]
    J --> K[Grounded generation]
    K --> L[JSON / SSE with citations]
```

## Benchmark

Benchmark 在正式优化 Retrieval 与 Generation 之前，从冻结项目语料中构建。

| 项目 | 数量 |
| --- | ---: |
| Corpus Version | `P1-10MD-v1` |
| Benchmark Version | `v1` |
| 文档数 | **10** |
| 问题数 | **50** |
| 可回答问题 | **45** |
| 不可回答问题 | **5** |
| Gold Evidence | **73** |
| Single-hop | **26** |
| Multi-evidence | **19** |
| No-evidence | **5** |
| Cross-document | **7** |

问题类型覆盖 factual、parameter、module responsibility、data flow、architecture reasoning、implementation detail、cross-document 和 unanswerable。

Benchmark 同时经过自动验证和人工语义审核。Final Freeze Audit 曾发现 11 个 Evidence / Hop 标注问题，在正式 Freeze 前进行了定向修复，之后重新完成语义复核与 Validator 验证。

详细记录：

- [`benchmark/benchmark_quality_report.md`](./benchmark/benchmark_quality_report.md)
- [`benchmark/benchmark_coverage.md`](./benchmark/benchmark_coverage.md)
- [`benchmark/final_freeze_audit_report.md`](./benchmark/final_freeze_audit_report.md)
- [`benchmark/final_freeze_repair_report.md`](./benchmark/final_freeze_repair_report.md)

---

## Retrieval 实验

Retrieval Pipeline 不是预先堆叠组件得到的，而是根据固定 Benchmark 下的控制实验逐步收敛。

| 阶段 | Pipeline | Recall@5 | MRR@5 |
| --- | --- | ---: | ---: |
| E0 | Recursive 500/100 + BM25 Top5 | 60.74% | 34.59% |
| E1 | Recursive + Dense Top5 | 75.19% | 52.85% |
| E2 | Recursive + RRF Top5 | 71.85% | 55.15% |
| E3 | Recursive + RRF20 → Rerank5 | 89.26% | 76.93% |
| E4 | **Heading-aware + RRF20 → Rerank5** | **90.74%** | **77.48%** |
| E5 | Recursive + Raw Union → Rerank5 | **91.48%** | 77.07% |

几个关键实验结论：

1. **Dense Retrieval 整体优于 BM25，但不能直接替代 BM25。** Trace 分析发现，BM25 仍能补回部分 Dense 漏掉的词法证据，尤其是精确字段、代码标识符等查询。

2. **RRF 更适合作为 Candidate Generator，而不是 Final Ranker。** RRF Top20 提高了 Candidate Recall，但 RRF Top5 的 Recall 反而低于 Dense Top5。加入 Reranker 后，更好的候选集才真正转化为 Final Top5 收益。

3. **Heading-aware Chunking 在固定候选预算下提高了 Candidate Quality。** 在 `Candidate K = 20` 不变的情况下，Heading-aware RRF Top20 的 Candidate Recall 得到提升。

4. **没有机械选择最高 Recall 的 Pipeline。** Raw Union 虽然 Recall 更高，但显著扩大了 Reranker 输入规模。最终方案是效果、排序质量与候选预算之间的工程折中。

详细实验：

- [`1_RAG_Baseline_实验记录.md`](./evaluation/docs/1_RAG_Baseline_实验记录.md)
- [`2_RAG_Retrieval_Baseline后实验记录.md`](./evaluation/docs/2_RAG_Retrieval_Baseline后实验记录.md)
- [`3_RAG_Reranker_实验记录.md`](./evaluation/docs/3_RAG_Reranker_实验记录.md)
- [`4_RAG_Retrieval_Baseline_to_Freeze_实验总结_最终版.md`](./evaluation/docs/4_RAG_Retrieval_Baseline_to_Freeze_实验总结_最终版.md)

原始实验 Summary / Trace 保存在 [`evaluation/runs/retrieval`](./evaluation/runs/retrieval/)。

---

## Generation 实验

Generation 与 Retrieval 分开评估，并使用冻结的 Retrieval Context。

主要评价指标包括：

```text
Answer Correctness
Faithfulness / Unsupported Claim Rate
Abstention
Citation Accuracy / Citation Coverage
JSON Parse Success
Token Usage
Latency
```

### 实验演进

| 阶段 | Generator / Prompt | Correctness | Faithfulness | Abstention | Citation Coverage |
| --- | --- | ---: | ---: | ---: | ---: |
| E1 | 7B + naive G0 | 72.50% | 78.29% | 0 / 5 | 70.69% |
| E3 | 7B + strict G1 | 52.50% | 76.35% | 2 / 5 | 7.01% |
| E3.1 | 7B + refined G1.1 | 59.72% | 78.37% | 2 / 5 | 30.44% |
| E4 | **qwen3.8-flash + G1.1** | **93.61%** | **94.29%** | **5 / 5** | **95.61%** |

实验表明，Prompt 约束并不是越严格越好。

在较弱的 7B Generator 上，同时加强 Grounding、Abstention、Citation、JSON 等约束后出现了规则竞争、False Abstention 和 Citation Coverage 大幅下降。

G1.1 通过减少规则冲突有所改善，但真正的大幅提升来自 E4：保持 Prompt 和冻结 Context 不变，只替换 Generator 为 `qwen3.8-flash`。这一实验把 **Prompt Design 问题**与 **Model Capability Bottleneck（模型能力瓶颈）**区分开来。

工程侧还单独验证了异步化：在模型与 Prompt 不变的前提下，同步流程改为异步后，Generation Wall Time 约提升 **2.83×**，Evaluation Wall Time 约提升 **3.08×**。

详细实验：

- [`5_RAG_Generation_E1-E3_实验阶段总结.md`](./evaluation/docs/5_RAG_Generation_E1-E3_实验阶段总结.md)
- [`6_RAG_Generation_E3-E3.1_Prompt优化实验总结.md`](./evaluation/docs/6_RAG_Generation_E3-E3.1_Prompt优化实验总结.md)
- [`7_RAG_Generation_E4_模型升级实验总结.md`](./evaluation/docs/7_RAG_Generation_E4_模型升级实验总结.md)

原始输出、Summary 和 Eval Trace 保存在 [`evaluation/runs/generation`](./evaluation/runs/generation/)。

---

## Web Demo

[API & CLI](./demo/README.md) · [PostgreSQL + pgvector](./database/README.md) · [Tests](./tests/test_ask_stream.py)

- `GET /api/health` · `GET /api/corpora`
- `GET /api/corpora/{corpus_id}/documents` · `GET /api/corpora/{corpus_id}/documents/{document_id}`
- `POST /api/ask` (JSON) · `POST /api/ask/stream` (SSE)

```bash
curl -N http://127.0.0.1:8000/api/ask/stream -H "Content-Type: application/json" -d '{"question":"What does this project do?"}'
```

## 本地运行

本地支持文件缓存和 PostgreSQL + pgvector 两种后端。数据库启动和语料导入见 [数据库配置与导入](./database/README.md)。

### 1. 安装依赖

```bash
pip install -r requirements.txt
```

### 2. 配置环境变量

根据 `.env.example` 创建 `.env`：

```env
DASHSCOPE_API_KEY=your_api_key
DASHSCOPE_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
GENERATOR_MODEL=deepseek-v4.1-flash-1017
```

### 3. CLI Demo

```bash
python -m demo.cli
```

### 4. Web Demo

```bash
python -m uvicorn demo.api:app --host 127.0.0.1 --port 8000
```

访问：

```text
http://127.0.0.1:8000
```

Swagger：

```text
http://127.0.0.1:8000/docs
```

---

## 部署与验证

Render 跟踪 GitHub 的 main 分支。构建命令为 `pip install -r requirements.txt`，启动命令为 `python -m uvicorn demo.api:app --host 0.0.0.0 --port $PORT`。将上面的百炼配置写入服务环境变量，密钥不要提交到仓库。

未设置 `DATABASE_URL` 时使用随仓库提供的索引。多库部署需在服务可访问的 PostgreSQL 上启用 pgvector，按[入库指南](./database/README.md)迁移并导入各个版本，再设置默认库和版本。使用 Voyage 时配置 `VOYAGE_API_KEY`，重排可设置 `RAG_RERANK_MODEL=rerank-3`。Git 推送不会复制本机数据库。

通过 `/api/health` 核对存储模式和模型配置。运行 `python -m unittest discover -s tests` 检查问答接口。

## 实验原则

项目在实验过程中遵循以下原则：

- Benchmark 一旦冻结，不因为 Retrieval 失败而修改题目迎合结果；
- 尽可能一次只改变一个主要实验变量；
- 区分 Candidate Recall 与 Final Ranking Quality；
- 使用固定 Benchmark 和 Regression Trace，而不是围绕单个 Query 调 Prompt；
- 保留失败实验与负结果，用它们解释后续工程决策；
- 当证据已经足够支持工程选择时停止继续优化。

---

## License

当前仓库**未提供开源许可证**。
