# Project Knowledge RAG 的 RRF 融合与证据重排

## RRF 怎样合并关键词和语义候选

BM25 与向量召回各自按相关性排序，输出语料版本内的片段序号。RRF 按名次合并两路列表。单路名次为 `rank` 时，该路贡献为 `1 / (60 + rank)`，名次从 1 开始。两路都命中的片段累加贡献。融合后按 RRF 分数排序并保留最多 20 个候选。

这种融合使用各路相对名次，可以直接合并 BM25 和向量距离等不同量纲的排序。当前候选融合函数是 `src/retrieval/heading_index.py` 的 `fuse_top20`，它复用 `src/retrieval/3_hybrid_retriever.py` 的 `reciprocal_rank_fusion`。

## Rerank 如何选择最终证据

后端将实际检索问题和候选片段的 `retrieval_text` 交给重排模型。模型按问题与文档的相关性返回排序，后端保留前 5 个。模型通过 `RAG_RERANK_MODEL` 选择，目前本地配置为 Voyage `rerank-3`。重排实现位于 `src/retrieval/4_rerank_retriever.py`。

重排返回的文档下标对应传入的候选列表。后端将它还原为语料内的 `global_index`，从同一版本的内存分块读取文件路径、章节、正文和重排分数。

## 证据怎样编号并用于回答

`demo/cli.py` 的 `build_contexts` 按重排结果构造生成上下文，内容包含 `source`、`heading_path`、`content`。生成提示词为这些片段按顺序编号 `S1` 至 `S5`。Web 的 `demo/api.py` 使用同样的结果顺序产生 sources 列表，并附上重排分数。用户在回答里点击某个引用时，证据侧栏用同一编号定位到那一轮的对应片段。

重排分数用于给候选排序及辅助调试。判断是否能回答所问事实由证据约束生成规则处理。证据支持一部分时可回答这些部分，核心信息无证据时返回无法确定。
