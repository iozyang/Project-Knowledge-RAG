import os
from pathlib import Path

from dotenv import load_dotenv
import psycopg
from psycopg.rows import dict_row


PROJECT_ROOT = Path(__file__).resolve().parents[2]
V1_CORPUS_NAME = "dalian-neusoft-movie-analysis"
V1_CORPUS_VERSION = "P1-10MD-v1"


def database_url():
    load_dotenv(PROJECT_ROOT / ".env", encoding="utf-8-sig")
    return os.getenv("DATABASE_URL", "").strip()


def require_database_url():
    url = database_url()
    if not url:
        raise SystemExit("Set DATABASE_URL in the project .env or process environment.")
    return url


def connect(url):
    return psycopg.connect(url, connect_timeout=5)


def vector_literal(vector):
    return str([float(value) for value in vector])


class CorpusNotFoundError(ValueError):
    pass


def list_corpora(url):
    with connect(url) as connection, connection.cursor(row_factory=dict_row) as cursor:
        return cursor.execute(
            """
            SELECT p.id, p.name, p.version, p.embedding_model,
                   count(DISTINCT d.id) AS document_count, count(c.document_id) AS chunk_count
            FROM corpora p
            JOIN documents d ON d.corpus_id = p.id
            LEFT JOIN chunks c ON c.document_id = d.id
            GROUP BY p.id
            HAVING count(c.document_id) > 0
            ORDER BY p.name, p.id DESC
            """
        ).fetchall()


class PostgresCorpus:
    def __init__(self, url, name=None, version=None, embedding_model=None, *, corpus_id=None):
        self.url = url
        with connect(url) as connection:
            if corpus_id is None:
                row = connection.execute(
                    "SELECT id, name, version, embedding_model FROM corpora WHERE name = %s AND version = %s",
                    (name, version),
                ).fetchone()
            else:
                row = connection.execute(
                    "SELECT id, name, version, embedding_model FROM corpora WHERE id = %s",
                    (corpus_id,),
                ).fetchone()
        if row is None:
            raise CorpusNotFoundError("该知识库版本不存在。")
        self.corpus_id, self.name, self.version, self.embedding_model = row
        if embedding_model is not None and self.embedding_model != embedding_model:
            raise ValueError(f"Corpus uses {self.embedding_model}, but the query model is {embedding_model}.")

    def list_documents(self):
        with connect(self.url) as connection, connection.cursor(row_factory=dict_row) as cursor:
            return cursor.execute(
                """
                SELECT d.id, d.source_path, count(c.document_id) AS chunk_count
                FROM documents d
                LEFT JOIN chunks c ON c.document_id = d.id
                WHERE d.corpus_id = %s
                GROUP BY d.id
                ORDER BY d.source_path
                """,
                (self.corpus_id,),
            ).fetchall()

    def read_document(self, document_id):
        with connect(self.url) as connection, connection.cursor(row_factory=dict_row) as cursor:
            document = cursor.execute(
                "SELECT id, source_path FROM documents WHERE corpus_id = %s AND id = %s",
                (self.corpus_id, document_id),
            ).fetchone()
            if document is None:
                raise CorpusNotFoundError("该知识库版本中没有这篇文档。")
            chunks = cursor.execute(
                """
                SELECT c.chunk_index, c.heading_path, c.content
                FROM chunks c JOIN documents d ON d.id = c.document_id
                WHERE d.corpus_id = %s AND c.document_id = %s
                ORDER BY c.chunk_index
                """,
                (self.corpus_id, document_id),
            ).fetchall()
            return {**document, "chunks": chunks}

    def load_chunks(self):
        with connect(self.url) as connection, connection.cursor(row_factory=dict_row) as cursor:
            chunks = cursor.execute(
                """
                SELECT d.source_path || '::' || c.chunk_index AS chunk_id,
                       d.id AS document_id, d.source_path AS source, c.heading_path, c.content,
                       c.retrieval_text, c.global_index
                FROM documents d
                JOIN chunks c ON c.document_id = d.id
                WHERE d.corpus_id = %s
                ORDER BY c.global_index
                """,
                (self.corpus_id,),
            ).fetchall()
        if not chunks or any(chunk["global_index"] != index for index, chunk in enumerate(chunks)):
            raise ValueError("Corpus has missing or invalid chunk indices.")
        return chunks

    def dense_top_k(self, query_vector, top_k):
        with connect(self.url) as connection:
            rows = connection.execute(
                """
                SELECT c.global_index
                FROM documents d
                JOIN chunks c ON c.document_id = d.id
                WHERE d.corpus_id = %s
                ORDER BY c.embedding <=> %s::vector(1024), c.global_index DESC
                LIMIT %s
                """,
                (self.corpus_id, vector_literal(query_vector), top_k),
            )
            return [index for (index,) in rows]
