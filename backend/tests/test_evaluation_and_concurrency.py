import asyncio
import json
import time
import urllib.request
from pathlib import Path
from typing import Any, Dict, List

import pytest

import backend.app.observability.langfuse_client as langfuse_client_mod
import backend.app.services.document_service as doc_service_mod
import backend.app.services.indexing_service as idx_service_mod
from backend.app.config import settings, is_placeholder_secret
from backend.app.db.database import get_db_connection, init_db
from backend.app.retrieval.vector_store import SearchResult
from backend.app.schemas.chat import ChatResponse, Citation, EvidenceItem
from backend.app.services.chat_service import ChatService
from backend.app.services.document_service import DocumentService
from backend.app.services.evaluation_service import EvaluationService
from backend.app.services.indexing_service import IndexingService
from backend.tests.test_ingestion_pipeline import FakeEmbedder, FakeVectorStore


@pytest.fixture
def isolated_backend_db(tmp_path, monkeypatch):
    db_path = tmp_path / "isolated_eval.db"
    upload_dir = tmp_path / "uploads"
    seed_dir = tmp_path / "seed"
    results_dir = tmp_path / "eval_results"
    upload_dir.mkdir(parents=True, exist_ok=True)
    seed_dir.mkdir(parents=True, exist_ok=True)
    results_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(settings, "sqlite_path", str(db_path))
    monkeypatch.setattr(settings, "upload_path", str(upload_dir))
    monkeypatch.setattr(settings, "seed_docs_path", str(seed_dir))
    monkeypatch.setattr(settings, "langfuse_enabled", False)
    monkeypatch.setattr(langfuse_client_mod, "_langfuse_client", None)
    monkeypatch.setattr(langfuse_client_mod, "_client_initialized", True)

    init_db()
    return {
        "tmp_path": tmp_path,
        "db_path": db_path,
        "upload_dir": upload_dir,
        "results_dir": results_dir,
    }


def test_placeholder_secrets_keep_langfuse_noop(monkeypatch):
    monkeypatch.setattr(settings, "langfuse_enabled", True)
    monkeypatch.setattr(settings, "langfuse_public_key", "pk-lf-...")
    monkeypatch.setattr(settings, "langfuse_secret_key", "sk-lf-...")
    monkeypatch.delenv("LANGFUSE_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_SECRET_KEY", raising=False)
    monkeypatch.setattr(langfuse_client_mod, "_langfuse_client", None)
    monkeypatch.setattr(langfuse_client_mod, "_client_initialized", False)

    assert is_placeholder_secret("pk-lf-...") is True
    assert is_placeholder_secret("your_openrouter_api_key_here") is True
    assert is_placeholder_secret("sk-or-v1-realkey") is False
    assert langfuse_client_mod.get_langfuse_client() is None

    langfuse_client_mod._langfuse_client = None
    langfuse_client_mod._client_initialized = False


@pytest.mark.asyncio
async def test_evaluation_metrics_refusal_latency_and_session_isolation(isolated_backend_db, monkeypatch):
    dataset_file = isolated_backend_db["tmp_path"] / "dataset.json"
    dataset_file.write_text(
        json.dumps(
            [
                {
                    "id": "Q1",
                    "type": "answerable",
                    "question": "What is attention?",
                    "expected_documents": ["Attention.pdf"],
                },
                {
                    "id": "Q2",
                    "type": "unanswerable",
                    "question": "What is battery life of Vision Pro?",
                    "expected_documents": [],
                },
                {
                    "id": "Q3",
                    "type": "unanswerable",
                    "question": "Who won the 1990 World Cup?",
                    "expected_documents": [],
                },
            ]
        ),
        encoding="utf-8",
    )

    class FakeEvalChatService:
        def __init__(self):
            self.calls: List[Dict[str, Any]] = []

        async def execute_chat(self, query: str, session_id: str = None, top_k: int = 10, persist_session: bool = True):
            self.calls.append({"query": query, "persist_session": persist_session})
            if "attention" in query.lower():
                return ChatResponse(
                    session_id=session_id or "s",
                    answer="Attention computes dot products [Doc: Attention.pdf, Page: 1, Chunk: c1].",
                    evidence=[
                        EvidenceItem(
                            document="Attention.pdf",
                            chunk_id="c1",
                            page=1,
                            section="Intro",
                            text="Attention",
                            score=0.9,
                        )
                    ],
                    citations=[Citation(document="Attention.pdf", chunk_id="c1", page=1)],
                    grounded=True,
                    latency_ms=12.0,
                    trace_id="trace-active-123",
                )
            if "vision pro" in query.lower():
                return ChatResponse(
                    session_id=session_id or "s",
                    answer="Insufficient evidence",
                    evidence=[],
                    citations=[],
                    grounded=False,
                    latency_ms=5.0,
                    trace_id=None,
                )
            # Wrongly answers an unanswerable question even with trace_id=None
            return ChatResponse(
                session_id=session_id or "s",
                answer="West Germany won in 1990.",
                evidence=[],
                citations=[],
                grounded=True,
                latency_ms=8.0,
                trace_id=None,
            )

    async def fast_sleep(_sec):
        return None

    import backend.app.services.evaluation_service as eval_mod
    monkeypatch.setattr(eval_mod.asyncio, "sleep", fast_sleep)

    fake_chat = FakeEvalChatService()
    eval_svc = EvaluationService(chat_service=fake_chat)
    eval_svc.dataset_path = dataset_file
    eval_svc.results_dir = isolated_backend_db["results_dir"]

    summary = await eval_svc.run_evaluation()

    assert summary.total_questions == 3
    # Q1 answerable -> refusal_correct=True (must NOT be False when trace_id is present!)
    assert summary.results[0].refusal_correct is True
    # Q2 unanswerable -> refused -> True
    assert summary.results[1].refusal_correct is True
    # Q3 unanswerable -> failed to refuse -> False (must NOT flip to True when trace_id is None!)
    assert summary.results[2].refusal_correct is False
    assert summary.refusal_accuracy == 0.5
    # Latency must measure execute_chat only (not 1.5s sleep)
    assert all(r.latency_ms < 1000.0 for r in summary.results)
    # Evaluation runs must never pollute sessions table
    assert all(c["persist_session"] is False for c in fake_chat.calls)
    with get_db_connection() as conn:
        session_count = conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
        assert session_count == 0


@pytest.mark.asyncio
async def test_chat_stream_error_recovery_and_nonblocking(isolated_backend_db):
    class SlowFailingRetrieval:
        def __init__(self, fail: bool = False):
            self.fail = fail

        def retrieve(self, query: str, initial_top_k: int = 10, final_top_k: int = 6):
            time.sleep(0.12)
            if self.fail:
                raise RuntimeError("Vector index offline")
            return (
                [
                    SearchResult(
                        chunk_id="c1",
                        document_id="d1",
                        document_name="paper.pdf",
                        page_number=1,
                        section="Intro",
                        text="Self-attention relates positions.",
                        score=0.85,
                    )
                ],
                True,
            )

    class EmptyLLM:
        async def generate(self, prompt: str, system_prompt: str = "") -> str:
            return ""

        async def stream(self, prompt: str, system_prompt: str = ""):
            if False:
                yield ""

    # 1. Invalid empty query must NOT create an empty session in SQLite
    chat_err = ChatService(retrieval_service=SlowFailingRetrieval(fail=True), llm_provider=EmptyLLM())
    events = [ev async for ev in chat_err.chat_stream("   ")]
    assert len(events) == 1
    assert events[0].startswith("event: error\n")
    with get_db_connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 0

    # 2. Pre-LLM retrieval exception must emit SSE event: error and NOT crash ASGI stream
    err_events = [ev async for ev in chat_err.chat_stream("What is attention?")]
    assert any(ev.startswith("event: error\n") for ev in err_events)
    assert "Vector index offline" in err_events[-1]

    # 3. Empty LLM response must emit event: error and NOT store a blank assistant message
    #    AND slow retrieval runs off the event loop (ticker advances smoothly)
    chat_empty = ChatService(retrieval_service=SlowFailingRetrieval(fail=False), llm_provider=EmptyLLM())
    ticks = 0
    stop = asyncio.Event()

    async def ticker():
        nonlocal ticks
        while not stop.is_set():
            ticks += 1
            await asyncio.sleep(0.015)

    t_task = asyncio.create_task(ticker())
    empty_events = [ev async for ev in chat_empty.chat_stream("What is attention?")]
    stop.set()
    await t_task

    assert ticks >= 4
    assert any(ev.startswith("event: error\n") for ev in empty_events)
    assert not any(ev.startswith("event: complete\n") for ev in empty_events)
    with get_db_connection() as conn:
        assistant_msgs = conn.execute("SELECT COUNT(*) FROM messages WHERE role = 'assistant'").fetchone()[0]
        user_msgs = conn.execute("SELECT COUNT(*) FROM messages WHERE role = 'user'").fetchone()[0]
        assert assistant_msgs == 0
        assert user_msgs == 0

    # 4. Client disconnect mid-stream leaves NO orphan user message in session
    class SlowStreamingLLM:
        async def generate(self, prompt: str, system_prompt: str = "") -> str:
            return "full"

        async def stream(self, prompt: str, system_prompt: str = ""):
            yield "partial "
            await asyncio.sleep(0.5)
            yield "never reached"

    chat_abort = ChatService(retrieval_service=SlowFailingRetrieval(fail=False), llm_provider=SlowStreamingLLM())
    stream_gen = chat_abort.chat_stream("What is attention?", session_id="sess_abort_test")
    saw_token = False
    async for ev in stream_gen:
        if ev.startswith("event: token\n"):
            saw_token = True
            await stream_gen.aclose()
            break
    assert saw_token is True
    with get_db_connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM messages WHERE session_id = 'sess_abort_test'").fetchone()[0] == 0


@pytest.mark.asyncio
async def test_immediate_reindex_after_sse_complete_never_returns_409(isolated_backend_db, monkeypatch):
    fake_store = FakeVectorStore()
    monkeypatch.setattr(doc_service_mod, "get_vector_store", lambda: fake_store)
    monkeypatch.setattr(idx_service_mod, "get_vector_store", lambda: fake_store)
    monkeypatch.setattr(idx_service_mod, "get_embedding_provider", lambda: FakeEmbedder())

    idx_service_mod._job_progress.clear()
    idx_service_mod._active_documents.clear()

    # Slow Langfuse flush must NOT delay active-flag release before SSE `complete`
    monkeypatch.setattr(idx_service_mod, "flush_traces", lambda: time.sleep(0.25))

    doc_svc = DocumentService()
    idx_svc = IndexingService(embedder=FakeEmbedder(), vector_store=fake_store)
    doc_id, job_id, saved_path = doc_svc.create_uploaded_document(
        "race_test.txt",
        b"Scaled dot-product attention computes query-key similarity weights. " * 4,
    )

    events_seen = []

    async def watch_and_reindex():
        async for frame in idx_svc.stream_indexing_progress(doc_id):
            events_seen.append(frame)
            if frame.startswith("event: complete"):
                # Immediately call queue_reindex with zero delay
                new_job_id, doc_row = idx_svc.queue_reindex(doc_id)
                assert new_job_id != job_id
                assert doc_row["status"] == "QUEUED"
                break

    watcher = asyncio.create_task(watch_and_reindex())
    await asyncio.sleep(0.02)
    await idx_svc.index_document(doc_id, job_id, saved_path, "race_test.txt")
    await asyncio.wait_for(watcher, timeout=3.0)
    assert any(f.startswith("event: complete") for f in events_seen)


@pytest.mark.asyncio
async def test_new_inquiry_session_auto_titling_and_eval_cleanup(isolated_backend_db):
    from backend.app.api.sessions import _list_sessions_sync, _create_session_sync

    # 1. UI-created session with placeholder title "New Inquiry" auto-titles on save_turn
    sess = _create_session_sync("New Inquiry")
    assert sess.title == "New Inquiry"

    chat_svc = ChatService()
    chat_svc.save_turn(
        sess.id,
        "How does scaled dot-product attention work in Transformers?",
        "It scales dot products by 1/sqrt(d_k).",
    )
    listed = {s.id: s.title for s in _list_sessions_sync()}
    assert listed[sess.id] == "How does scaled dot-product attention work in Transformers?"

    # 2. Pre-existing "New Inquiry" session with a user message also backfills via list_sessions
    sess2 = _create_session_sync("New Inquiry")
    chat_svc.save_message(sess2.id, "user", "Explain multi-head attention projections across heads.")
    listed2 = {s.id: s.title for s in _list_sessions_sync()}
    assert listed2[sess2.id] == "Explain multi-head attention projections across heads."

    # 3. Stale empty eval_sess_* rows are pruned by init_db() and excluded from list_sessions
    with get_db_connection() as conn:
        conn.execute(
            "INSERT INTO sessions (id, title) VALUES ('eval_sess_legacy123', 'New Research Session')"
        )
    assert "eval_sess_legacy123" not in {s.id for s in _list_sessions_sync()}
    init_db()
    with get_db_connection() as conn:
        assert (
            conn.execute("SELECT COUNT(*) FROM sessions WHERE id = 'eval_sess_legacy123'").fetchone()[0]
            == 0
        )


@pytest.mark.asyncio
async def test_concurrent_delete_during_indexing_cleans_orphan_vectors(isolated_backend_db, monkeypatch):
    fake_store = FakeVectorStore()
    monkeypatch.setattr(doc_service_mod, "get_vector_store", lambda: fake_store)
    monkeypatch.setattr(idx_service_mod, "get_vector_store", lambda: fake_store)

    doc_svc = DocumentService()
    doc_id, job_id, saved_path = doc_svc.create_uploaded_document(
        "concurrent_del.txt",
        b"Transformer self-attention computes weighted sums over value vectors. " * 4,
    )

    class DeletingEmbedder(FakeEmbedder):
        def embed_documents(self, texts: List[str]) -> List[List[float]]:
            # Simulate user deleting the document while embedding is in progress
            doc_svc.delete_document(doc_id)
            return super().embed_documents(texts)

    idx_svc = IndexingService(embedder=DeletingEmbedder(), vector_store=fake_store)
    await idx_svc.index_document(doc_id, job_id, saved_path, "concurrent_del.txt")

    assert fake_store.count() == 0
    assert doc_svc.get_document(doc_id) is None


def test_run_app_dual_stack_sockets():
    import uvicorn
    import threading
    from fastapi import FastAPI
    from run_app import create_dual_stack_sockets

    mini = FastAPI()

    @mini.get("/health")
    def health():
        return {"status": "healthy"}

    socks = create_dual_stack_sockets(0)
    assert len(socks) >= 1
    port = socks[0].getsockname()[1]

    srv = uvicorn.Server(uvicorn.Config(mini, host="0.0.0.0", port=port, log_level="warning"))
    thread = threading.Thread(target=lambda: srv.run(sockets=socks), daemon=True)
    thread.start()
    try:
        time.sleep(0.3)
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=3) as resp:
            assert json.loads(resp.read().decode())["status"] == "healthy"
        with urllib.request.urlopen(f"http://localhost:{port}/health", timeout=3) as resp:
            assert json.loads(resp.read().decode())["status"] == "healthy"
    finally:
        srv.should_exit = True
        thread.join(timeout=3)
        for s in socks:
            try:
                s.close()
            except Exception:
                pass
