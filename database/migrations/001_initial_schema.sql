CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE corpora (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name text NOT NULL,
    version text NOT NULL,
    chunking_config jsonb NOT NULL,
    embedding_model text NOT NULL,
    source_fingerprint text NOT NULL,
    UNIQUE (name, version)
);

CREATE TABLE documents (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    corpus_id bigint NOT NULL REFERENCES corpora (id),
    source_path text NOT NULL,
    content_sha256 text NOT NULL,
    UNIQUE (corpus_id, source_path)
);

CREATE TABLE chunks (
    document_id bigint NOT NULL REFERENCES documents (id),
    chunk_index integer NOT NULL CHECK (chunk_index >= 0),
    global_index integer NOT NULL CHECK (global_index >= 0),
    heading_path text NOT NULL,
    content text NOT NULL,
    retrieval_text text NOT NULL,
    embedding vector(1024) NOT NULL,
    PRIMARY KEY (document_id, chunk_index)
);
