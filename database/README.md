# PostgreSQL 知识库

原始 Markdown 放在 `corpus/`。PostgreSQL 保存语料库版本、文档元数据、分块和向量。运行时按语料库版本查询 pgvector，并从同一版本的分块构建 BM25。

```text
database/
├── README.md
├── import_corpus.py
├── migrate.py
└── migrations/
    └── 001_initial_schema.sql
```

- `corpora` 以名称和版本标识一次语料快照，记录分块配置、Embedding 模型和输入指纹。
- `documents` 保存所属语料版本、相对路径和内容哈希。
- `chunks` 保存分块顺序、标题路径、证据原文、检索文本和 `vector(1024)` 向量。

## 本地启动

在仓库根目录安装 `requirements.txt`，并在本地 `.env` 填写以下字段。把示例密码换成自己的值，连接串中的密码使用 URL 编码。Compose 将端口绑定在本机，数据存放在命名卷中。

```dotenv
RAG_POSTGRES_PASSWORD=your_local_password
DATABASE_URL=postgresql://rag:your_local_password@127.0.0.1:5432/project_knowledge_rag
RAG_CORPUS_NAME=dalian-neusoft-movie-analysis
RAG_CORPUS_VERSION=P1-10MD-v1
```

```powershell
docker compose up -d --wait postgres
python -m database.migrate
python -m database.import_corpus --corpus-dir corpus/dalian-neusoft-movie-analysis --name dalian-neusoft-movie-analysis --version P1-10MD-v1 --v1-cache cache
python -m uvicorn demo.api:app --host 127.0.0.1 --port 8000
```

V1 导入会用原文重建分块，核对缓存的内容和顺序后复用现有向量。迁移和相同版本的导入均可重复执行。服务启动后，`/api/health` 的 `storage` 显示 `postgresql`。CLI 使用同一份配置。将 `DATABASE_URL` 留空可使用 V1 的文件缓存入口。

## 导入其他 Markdown 语料

```powershell
python -m database.import_corpus --corpus-dir corpus/another-project --name another-project --version v1
```

常规导入会调用当前 Embedding 模型。导入后更新 `RAG_CORPUS_NAME` 和 `RAG_CORPUS_VERSION` 并重启问答服务。若已导入版本的文档发生变化，用新的版本号导入，历史版本可继续用于回归。

## 使用 Voyage 向量化

先在本地 `.env` 中填写 `VOYAGE_API_KEY`。用现有 Markdown 和分块规则导入一个新的语料版本，并生成 1024 维 Voyage 向量。

```powershell
python -m database.import_corpus --corpus-dir corpus/dalian-neusoft-movie-analysis --name dalian-neusoft-movie-analysis --version P1-10MD-v2 --embedding-model voyage-4
```

导入成功后，在本地 `.env` 加上以下设置，再重启 CLI 或 Web。

```dotenv
RAG_CORPUS_VERSION=P1-10MD-v2
RAG_RERANK_MODEL=rerank-3
```

查询读取该语料版本记录的 Embedding 模型。Voyage Embedding 和重排共用 `VOYAGE_API_KEY`。生成模型由 `GENERATOR_MODEL` 选择，百炼连接使用 `DASHSCOPE_API_KEY` 和 `DASHSCOPE_BASE_URL`。
