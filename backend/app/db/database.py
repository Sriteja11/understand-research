import os
import sqlite3
from pathlib import Path
from contextlib import contextmanager
from backend.app.config import settings

DEFAULT_SESSION_TITLES = ("New Research Session", "New Inquiry")


def format_session_title(content: str, fallback: str = "New Research Session") -> str:
    """Derive a concise single-line session title from the first user query."""
    clean = " ".join((content or "").split())
    if not clean:
        return fallback
    return clean[:57] + "..." if len(clean) > 60 else clean


def get_db_path() -> Path:
    p = settings.resolve_path(settings.sqlite_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    return p

@contextmanager
def get_db_connection():
    path = get_db_path()
    conn = sqlite3.connect(str(path), timeout=30.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 30000")
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

def init_db():
    with get_db_connection() as conn:
        try:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = NORMAL")
        except sqlite3.OperationalError:
            pass
        cursor = conn.cursor()
        cursor.executescript("""
        CREATE TABLE IF NOT EXISTS sessions (
            id TEXT PRIMARY KEY,
            title TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS messages (
            id TEXT PRIMARY KEY,
            session_id TEXT NOT NULL,
            role TEXT NOT NULL,
            content TEXT NOT NULL,
            metadata_json TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(session_id) REFERENCES sessions(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS documents (
            id TEXT PRIMARY KEY,
            filename TEXT NOT NULL,
            path TEXT NOT NULL,
            file_type TEXT NOT NULL,
            file_size INTEGER DEFAULT 0,
            status TEXT NOT NULL,
            is_seed INTEGER DEFAULT 0,
            content_hash TEXT,
            error TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS indexing_jobs (
            id TEXT PRIMARY KEY,
            document_id TEXT NOT NULL,
            status TEXT NOT NULL,
            progress INTEGER DEFAULT 0,
            error TEXT,
            started_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            completed_at TIMESTAMP,
            FOREIGN KEY(document_id) REFERENCES documents(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS evaluation_results (
            id TEXT PRIMARY KEY,
            run_id TEXT NOT NULL,
            question_id TEXT NOT NULL,
            question_text TEXT NOT NULL,
            question_type TEXT NOT NULL,
            retrieval_hit INTEGER DEFAULT 0,
            citation_correct INTEGER DEFAULT 0,
            grounded INTEGER DEFAULT 0,
            refusal_correct INTEGER DEFAULT 0,
            latency_ms REAL DEFAULT 0.0,
            answer_preview TEXT,
            details_json TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        """)

        # Idempotent schema migrations for pre-existing SQLite databases
        doc_columns = {
            row["name"]
            for row in cursor.execute("PRAGMA table_info(documents)").fetchall()
        }
        if "content_hash" not in doc_columns:
            cursor.execute("ALTER TABLE documents ADD COLUMN content_hash TEXT")

        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_documents_content_hash ON documents(content_hash)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_documents_created_at ON documents(created_at DESC)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_indexing_jobs_document_id ON indexing_jobs(document_id, started_at)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_messages_session_id ON messages(session_id, created_at)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_sessions_updated_at ON sessions(updated_at DESC)"
        )
        # Clean up legacy empty eval sessions left by older benchmark runs
        cursor.execute(
            """
            DELETE FROM sessions
            WHERE id LIKE 'eval_sess_%'
              AND NOT EXISTS (SELECT 1 FROM messages m WHERE m.session_id = sessions.id)
            """
        )

