from pathlib import Path

from src.retrieval.postgres_store import connect, require_database_url


MIGRATIONS = Path(__file__).with_name("migrations")


def main():
    # Apply migrations and record them in one transaction. The lock serializes runners.
    with connect(require_database_url()) as connection:
        connection.execute("SELECT pg_advisory_xact_lock(319501)")
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS rag_schema_migrations (
                name text PRIMARY KEY,
                applied_at timestamptz NOT NULL DEFAULT now()
            )
            """
        )
        applied = {
            name for (name,) in connection.execute("SELECT name FROM rag_schema_migrations")
        }
        pending = sorted(path for path in MIGRATIONS.glob("*.sql") if path.name not in applied)
        for path in pending:
            connection.execute(path.read_text(encoding="utf-8"))
            connection.execute("INSERT INTO rag_schema_migrations (name) VALUES (%s)", (path.name,))

    for path in pending:
        print(f"Applied {path.name}")
    if not pending:
        print("Database schema is up to date.")


if __name__ == "__main__":
    main()
