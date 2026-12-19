import asyncio
import uuid
from typing import List, Optional
from fastapi import APIRouter, Body, HTTPException, Query
from backend.app.db.database import (
    DEFAULT_SESSION_TITLES,
    format_session_title,
    get_db_connection,
)
from backend.app.schemas.sessions import SessionCreateRequest, SessionResponse, MessageResponse

router = APIRouter(prefix="/sessions", tags=["sessions"])


def _list_sessions_sync() -> List[SessionResponse]:
    placeholders = ", ".join("?" for _ in DEFAULT_SESSION_TITLES)
    with get_db_connection() as conn:
        # Only take a write lock if there are actually default-titled sessions with user messages
        pending_rows = conn.execute(
            f"""
            SELECT s.id, (
                SELECT m.content
                FROM messages m
                WHERE m.session_id = s.id AND m.role = 'user'
                ORDER BY m.created_at ASC, m.rowid ASC
                LIMIT 1
            ) AS first_query
            FROM sessions s
            WHERE (s.title IN ({placeholders}) OR s.title IS NULL OR trim(s.title) = '')
              AND EXISTS (
                SELECT 1 FROM messages m
                WHERE m.session_id = s.id AND m.role = 'user'
              )
            """,
            DEFAULT_SESSION_TITLES,
        ).fetchall()

        for pending in pending_rows:
            conn.execute(
                "UPDATE sessions SET title = ? WHERE id = ?",
                (format_session_title(pending["first_query"]), pending["id"]),
            )

        rows = conn.execute("""
            SELECT id, title, created_at, updated_at 
            FROM sessions 
            WHERE id NOT LIKE 'eval_sess_%'
            ORDER BY updated_at DESC, rowid DESC
        """).fetchall()

        return [
            SessionResponse(
                id=r["id"],
                title=r["title"] or "New Research Session",
                created_at=str(r["created_at"]),
                updated_at=str(r["updated_at"])
            )
            for r in rows
        ]


def _create_session_sync(title: str) -> SessionResponse:
    sid = f"sess_{uuid.uuid4().hex[:8]}"
    with get_db_connection() as conn:
        conn.execute(
            "INSERT INTO sessions (id, title) VALUES (?, ?)",
            (sid, title)
        )
        row = conn.execute("SELECT * FROM sessions WHERE id = ?", (sid,)).fetchone()
        return SessionResponse(
            id=row["id"],
            title=row["title"],
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"])
        )


def _get_session_sync(session_id: str) -> Optional[SessionResponse]:
    with get_db_connection() as conn:
        s_row = conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
        if not s_row:
            return None

        m_rows = conn.execute(
            "SELECT * FROM messages WHERE session_id = ? ORDER BY created_at ASC, rowid ASC",
            (session_id,)
        ).fetchall()

        messages = [
            MessageResponse(
                id=m["id"],
                session_id=m["session_id"],
                role=m["role"],
                content=m["content"],
                metadata_json=m["metadata_json"],
                created_at=str(m["created_at"])
            )
            for m in m_rows
        ]

        return SessionResponse(
            id=s_row["id"],
            title=s_row["title"],
            created_at=str(s_row["created_at"]),
            updated_at=str(s_row["updated_at"]),
            messages=messages
        )


def _delete_session_sync(session_id: str) -> bool:
    with get_db_connection() as conn:
        conn.execute("DELETE FROM messages WHERE session_id = ?", (session_id,))
        cur = conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
        return cur.rowcount > 0


@router.get("", response_model=List[SessionResponse])
async def list_sessions():
    return await asyncio.to_thread(_list_sessions_sync)


@router.post("", response_model=SessionResponse)
async def create_session(
    body: Optional[SessionCreateRequest] = Body(default=None),
    title: Optional[str] = Query(default=None, max_length=200),
):
    raw_title = body.title if (body is not None and body.title is not None) else title
    resolved_title = (raw_title or "").strip() or "New Research Session"
    return await asyncio.to_thread(_create_session_sync, resolved_title)


@router.get("/{session_id}", response_model=SessionResponse)
async def get_session(session_id: str):
    session = await asyncio.to_thread(_get_session_sync, session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found.")
    return session


@router.delete("/{session_id}")
async def delete_session(session_id: str):
    deleted = await asyncio.to_thread(_delete_session_sync, session_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Session not found.")
    return {"message": f"Session {session_id} deleted."}

