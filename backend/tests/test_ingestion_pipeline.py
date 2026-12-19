import asyncio
import json
import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

import pytest
from fastapi.testclient import TestClient

import backend.app.observability.langfuse_client as langfuse_client_mod
import backend.app.services.document_service as doc_service_mod
import backend.app.services.indexing_service as idx_service_mod
from backend.app.config import settings
from backend.app.db.database import get_db_connection, init_db
from backend.app.main import app
from backend.app.retrieval.vector_store import SearchResult, VectorStore
from backend.app.services.document_service import DocumentService
from backend.app.services.indexing_service import IndexingService


class FakeEmbedder:
    """Fast deterministic mock embedding provider for pipeline tests."""

    def __init__(self, delay_s: float = 0.0):
        self.delay_s = delay_s
        self.calls: List[List[str]] = []

    def embed_documents(self, texts: List[str]) -> List[List[float]]:
        if self.delay_s > 0:
            time.sleep(self.delay_s)
        self.calls.append(list(texts))
        return [[float(len(t) % 17 + 1), 0.5, 0.25] for t in texts]

    def embed_query(self, text: str) -> List[float]:
        return [float(len(text) % 17 + 1), 0.5, 0.25]


class FakeVectorStore(VectorStore):
    """In-memory mock VectorStore recording add and delete calls."""

    def __init__(self):
        self.records: Dict[str, Dict[str, Any]] = {}
        self.add_calls: List[int] = []
        self.delete_calls: List[str] = []
        self.op_order: List[tuple[str, Any]] = []

    def add(
        self,
        ids: List[str],
        embeddings: List[List[float]],
        documents: List[str],
        metadatas: List[Dict[str, Any]],
    ) -> None:
        self.add_calls.append(len(ids))
        self.op_order.append(("add", list(ids)))
        for cid, emb, doc_text, meta in zip(ids, embeddings, documents, metadatas):
            self.records[cid] = {
                "id": cid,
                "embedding": emb,
                "document": doc_text,
                "metadata": dict(meta),
            }

    def search(
        self,
        query_embedding: List[float],
        top_k: int = 10,
        filter_metadata: Optional[Dict[str, Any]] = None,
    ) -> List[SearchResult]:
        return []

    def delete_document(self, document_id: str) -> None:
        self.delete_calls.append(document_id)
        self.op_order.append(("delete", document_id))
        to_delete = [
            cid
            for cid, rec in self.records.items()
            if rec["metadata"].get("document_id") == document_id
        ]
        for cid in to_delete:
            self.records.pop(cid, None)

    def count(self) -> int:
        return len(self.records)

    def list_indexed_document_names(self) -> Set[str]:
        return {
            str(rec["metadata"]["document_name"])
            for rec in self.records.values()
            if "document_name" in rec["metadata"]
        }


class StreamingSpyUploadFile:
    """Mock UploadFile tracking incremental chunk sizes read."""

    def __init__(self, filename: str, payload: bytes):
        self.filename = filename
        self._payload = payload
        self._offset = 0
        self.read_sizes: List[int] = []
        self.total_bytes_read = 0
        self.closed = False

    async def read(self, size: int = -1) -> bytes:
        self.read_sizes.append(size)
        if self._offset >= len(self._payload):
            return b""
        if size is None or size < 0:
            chunk = self._payload[self._offset :]
        else:
            chunk = self._payload[self._offset : self._offset + size]
        self._offset += len(chunk)
        self.total_bytes_read += len(chunk)
        return chunk

    async def close(self) -> None:
        self.closed = True


@pytest.fixture
def isolated_env(tmp_path, monkeypatch):
    """Isolate SQLite DB, upload/seed dirs, settings, and mock embedder/vector store."""
    upload_dir = tmp_path / "vault_storage"
    seed_dir = tmp_path / "seed_papers"
    chroma_dir = tmp_path / "chroma_db"
    db_path = tmp_path / "test_app.db"

    upload_dir.mkdir(parents=True, exist_ok=True)
    seed_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(settings, "upload_path", str(upload_dir))
    monkeypatch.setattr(settings, "seed_docs_path", str(seed_dir))
    monkeypatch.setattr(settings, "chroma_path", str(chroma_dir))
    monkeypatch.setattr(settings, "sqlite_path", str(db_path))
    monkeypatch.setattr(settings, "langfuse_enabled", False)
    monkeypatch.setattr(settings, "max_upload_size_mb", 50)
    monkeypatch.setattr(langfuse_client_mod, "_langfuse_client", None)
    monkeypatch.setattr(langfuse_client_mod, "_client_initialized", True)

    fake_embedder = FakeEmbedder()
    fake_store = FakeVectorStore()

    monkeypatch.setattr(idx_service_mod, "get_embedding_provider", lambda: fake_embedder)
    monkeypatch.setattr(idx_service_mod, "get_vector_store", lambda: fake_store)
    monkeypatch.setattr(doc_service_mod, "get_vector_store", lambda: fake_store)

    doc_service_mod._default_document_service = None
    idx_service_mod._default_indexing_service = None
    idx_service_mod._job_progress.clear()
    idx_service_mod._active_documents.clear()

    init_db()

    yield {
        "tmp_path": tmp_path,
        "upload_dir": upload_dir,
        "seed_dir": seed_dir,
        "db_path": db_path,
        "embedder": fake_embedder,
        "vector_store": fake_store,
    }

    doc_service_mod._default_document_service = None
    idx_service_mod._default_indexing_service = None
    idx_service_mod._job_progress.clear()
    idx_service_mod._active_documents.clear()


def _parse_sse_frames(body: str) -> List[Dict[str, Any]]:
    frames: List[Dict[str, Any]] = []
    for raw_frame in body.strip().split("\n\n"):
        if not raw_frame.strip():
            continue
        event_name = None
        data_lines: List[str] = []
        for line in raw_frame.splitlines():
            if line.startswith("event:"):
                event_name = line[len("event:") :].strip()
            elif line.startswith("data:"):
                data_lines.append(line[len("data:") :].strip())
        assert len(data_lines) == 1, f"Expected single-line JSON data frame, got: {raw_frame!r}"
        frames.append({"event": event_name, "data": json.loads(data_lines[0])})
    return frames


def test_path_traversal_sanitization_and_rejection(isolated_env):
    doc_service = DocumentService()
    upload_dir = isolated_env["upload_dir"]
    outside_target = isolated_env["tmp_path"] / "escape.txt"

    # POSIX and Windows traversal attempts are stripped to safe basename inside upload_dir
    doc_id, job_id, saved_path = doc_service.create_uploaded_document(
        "../../escape.txt",
        b"Safe research content for testing path traversal sanitization.",
    )
    resolved_saved = Path(saved_path).resolve()
    assert resolved_saved.is_relative_to(upload_dir.resolve())
    assert resolved_saved.exists()
    assert not outside_target.exists()
    doc = doc_service.get_document(doc_id)
    assert doc is not None
    assert doc["filename"] == "escape.txt"

    doc_id2, _, saved_path2 = doc_service.create_uploaded_document(
        r"..\..\sub\my, [v2]..paper.md",
        b"# Heading\n\nSecond document body for sanitization checks.",
    )
    resolved_saved2 = Path(saved_path2).resolve()
    assert resolved_saved2.is_relative_to(upload_dir.resolve())
    doc2 = doc_service.get_document(doc_id2)
    assert doc2 is not None
    assert "/" not in doc2["filename"]
    assert "\\" not in doc2["filename"]
    assert ".." not in doc2["filename"]
    assert "," not in doc2["filename"]
    assert "[" not in doc2["filename"]
    assert "]" not in doc2["filename"]

    # Null bytes, pure traversal names, and disallowed extensions are rejected
    for bad_name in ["evil\x00.txt", "..", ".", "folder/", ".txt", "malware.exe"]:
        with pytest.raises(ValueError):
            doc_service.create_uploaded_document(bad_name, b"payload")


@pytest.mark.asyncio
async def test_streaming_upload_size_limit_aborts_early(isolated_env, monkeypatch):
    monkeypatch.setattr(settings, "max_upload_size_mb", 0.002)  # ~2097 bytes
    doc_service = DocumentService()
    upload_dir = isolated_env["upload_dir"]

    oversized = b"A" * 20_000
    spy_file = StreamingSpyUploadFile("large_paper.txt", oversized)

    with pytest.raises(ValueError, match="exceeds maximum allowed"):
        await doc_service.create_uploaded_document_stream("large_paper.txt", spy_file)

    # Verify streaming stopped well before reading the entire 20 KB payload
    assert spy_file.total_bytes_read < len(oversized)
    # Verify no partial file remains on disk and no DB record was inserted
    assert list(upload_dir.iterdir()) == []
    assert doc_service.list_documents() == []


def test_upload_endpoint_sanitizes_and_rejects_oversized(isolated_env, monkeypatch):
    client = TestClient(app)
    upload_dir = isolated_env["upload_dir"]

    # Upload with path traversal filename via HTTP endpoint
    res = client.post(
        "/documents/upload",
        files={
            "file": (
                "../../../nested/attention_notes.txt",
                b"Scaled dot-product attention computes softmax over query key dot products. " * 4,
                "text/plain",
            )
        },
    )
    assert res.status_code == 200
    body = res.json()
    assert body["filename"] == "attention_notes.txt"
    assert body["content_hash"]
    assert body["duplicate"] is False

    # Uploaded file must reside strictly inside upload_dir
    files_on_disk = list(upload_dir.iterdir())
    assert len(files_on_disk) == 1
    assert files_on_disk[0].name.endswith("_attention_notes.txt")

    # Oversized upload via HTTP endpoint returns 400 and cleans partial file
    monkeypatch.setattr(settings, "max_upload_size_mb", 0.001)  # ~1048 bytes
    oversized_res = client.post(
        "/documents/upload",
        files={"file": ("too_big.txt", b"X" * 5000, "text/plain")},
    )
    assert oversized_res.status_code == 400
    assert "exceeds maximum allowed" in oversized_res.json()["detail"]
    assert len(list(upload_dir.iterdir())) == 1  # Still only the first valid file

    # Empty upload returns 400
    empty_res = client.post(
        "/documents/upload",
        files={"file": ("empty.txt", b"", "text/plain")},
    )
    assert empty_res.status_code == 400


def test_atomic_db_rollback_removes_disk_file(isolated_env, monkeypatch):
    doc_service = DocumentService()
    upload_dir = isolated_env["upload_dir"]

    def failing_conn():
        raise sqlite3.OperationalError("Simulated SQLite write failure")

    monkeypatch.setattr(doc_service_mod, "get_db_connection", failing_conn)

    with pytest.raises(sqlite3.OperationalError, match="Simulated SQLite write failure"):
        doc_service.create_uploaded_document(
            "atomic_test.txt",
            b"Important document content that must not orphan on disk.",
        )

    assert list(upload_dir.iterdir()) == []


@pytest.mark.asyncio
async def test_atomic_db_rollback_removes_streamed_file(isolated_env, monkeypatch):
    doc_service = DocumentService()
    upload_dir = isolated_env["upload_dir"]

    def failing_conn():
        raise sqlite3.OperationalError("Simulated SQLite write failure during stream")

    monkeypatch.setattr(doc_service_mod, "get_db_connection", failing_conn)
    spy_file = StreamingSpyUploadFile(
        "stream_atomic.txt",
        b"Streamed payload that must be unlinked on DB rollback." * 5,
    )

    with pytest.raises(sqlite3.OperationalError, match="Simulated SQLite write failure"):
        await doc_service.create_uploaded_document_stream("stream_atomic.txt", spy_file)

    assert list(upload_dir.iterdir()) == []


def test_idempotent_db_migration_preserves_legacy_rows(tmp_path, monkeypatch):
    legacy_db = tmp_path / "legacy.db"
    monkeypatch.setattr(settings, "sqlite_path", str(legacy_db))

    # Create pre-migration schema without content_hash column
    conn = sqlite3.connect(str(legacy_db))
    conn.executescript(
        """
        CREATE TABLE documents (
            id TEXT PRIMARY KEY,
            filename TEXT NOT NULL,
            path TEXT NOT NULL,
            file_type TEXT NOT NULL,
            file_size INTEGER DEFAULT 0,
            status TEXT NOT NULL,
            is_seed INTEGER DEFAULT 0,
            error TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        INSERT INTO documents (id, filename, path, file_type, file_size, status, is_seed)
        VALUES ('doc_legacy', 'legacy.txt', '/tmp/legacy.txt', '.txt', 42, 'COMPLETED', 0);
        """
    )
    conn.commit()
    conn.close()

    # Running init_db twice must be idempotent and preserve legacy row
    init_db()
    init_db()

    with get_db_connection() as check_conn:
        cols = {
            r["name"]
            for r in check_conn.execute("PRAGMA table_info(documents)").fetchall()
        }
        assert "content_hash" in cols
        row = check_conn.execute(
            "SELECT * FROM documents WHERE id = 'doc_legacy'"
        ).fetchone()
        assert row is not None
        assert row["filename"] == "legacy.txt"
        assert row["content_hash"] is None


def test_delete_document_path_safety(isolated_env):
    doc_service = DocumentService()
    upload_dir = isolated_env["upload_dir"]
    tmp_path = isolated_env["tmp_path"]

    # 1. File inside upload_dir (note: upload_dir path has NO 'uploads' substring!)
    assert "uploads" not in str(upload_dir).lower()
    doc_id, _, saved_path = doc_service.create_uploaded_document(
        "removable.txt",
        b"Content stored in custom vault folder for safe deletion test.",
    )
    assert Path(saved_path).exists()
    assert doc_service.delete_document(doc_id) is True
    assert not Path(saved_path).exists()
    assert doc_id in isolated_env["vector_store"].delete_calls
    assert doc_service.get_document(doc_id) is None

    # 2. External file whose path contains 'uploads' substring MUST NOT be deleted
    external_uploads = tmp_path / "external_uploads"
    external_uploads.mkdir(parents=True, exist_ok=True)
    protected_file = external_uploads / "do_not_delete.txt"
    protected_file.write_text("protected seed/external file", encoding="utf-8")

    with get_db_connection() as conn:
        conn.execute(
            """
            INSERT INTO documents (id, filename, path, file_type, file_size, status, is_seed)
            VALUES ('doc_ext', 'do_not_delete.txt', ?, '.txt', 28, 'COMPLETED', 0)
            """,
            (str(protected_file),),
        )

    assert doc_service.delete_document("doc_ext") is True
    assert protected_file.exists()
    assert doc_service.get_document("doc_ext") is None

    # 3. Path with '..' traversal out of upload_dir MUST NOT delete external file
    outside_secret = tmp_path / "outside_secret.txt"
    outside_secret.write_text("must stay intact", encoding="utf-8")
    traversal_path = str(upload_dir / ".." / "outside_secret.txt")
    with get_db_connection() as conn:
        conn.execute(
            """
            INSERT INTO documents (id, filename, path, file_type, file_size, status, is_seed)
            VALUES ('doc_trav', 'outside_secret.txt', ?, '.txt', 16, 'COMPLETED', 0)
            """,
            (traversal_path,),
        )
    assert doc_service.delete_document("doc_trav") is True
    assert outside_secret.exists()


def test_duplicate_upload_detection_via_sha256(isolated_env):
    client = TestClient(app)
    payload = b"Self-attention connects all positions with constant number of operations. " * 3

    res1 = client.post(
        "/documents/upload",
        files={"file": ("first_copy.txt", payload, "text/plain")},
    )
    assert res1.status_code == 200
    d1 = res1.json()
    assert d1["duplicate"] is False

    res2 = client.post(
        "/documents/upload",
        files={"file": ("second_copy.txt", payload, "text/plain")},
    )
    assert res2.status_code == 200
    d2 = res2.json()
    assert d2["duplicate"] is True
    assert d2["document_id"] == d1["document_id"]
    assert d2["content_hash"] == d1["content_hash"]

    # Only 1 document row and 1 uploaded file exist
    assert len(list(isolated_env["upload_dir"].iterdir())) == 1
    assert len(client.get("/documents").json()) == 1


@pytest.mark.asyncio
async def test_non_blocking_batched_indexing_and_live_sse(isolated_env, monkeypatch):
    monkeypatch.setattr(settings, "chunk_size", 12)
    monkeypatch.setattr(settings, "chunk_overlap", 2)

    doc_service = DocumentService()
    slow_embedder = FakeEmbedder(delay_s=0.12)
    store = isolated_env["vector_store"]
    idx_service = IndexingService(embedder=slow_embedder, vector_store=store, batch_size=64)

    # Create a large enough text file to produce >130 chunks (3 batches: 64, 64, remaining)
    words = [f"token{i}" for i in range(1500)]
    large_text = (" ".join(words)).encode("utf-8")
    doc_id, job_id, saved_path = doc_service.create_uploaded_document("batched_paper.txt", large_text)

    collected_events: List[Dict[str, Any]] = []

    async def consume_sse():
        async for chunk in idx_service.stream_indexing_progress(doc_id):
            collected_events.extend(_parse_sse_frames(chunk))

    ticks = 0

    async def event_loop_ticker(stop_event: asyncio.Event):
        nonlocal ticks
        while not stop_event.is_set():
            ticks += 1
            await asyncio.sleep(0.015)

    stop_event = asyncio.Event()
    sse_task = asyncio.create_task(consume_sse())
    ticker_task = asyncio.create_task(event_loop_ticker(stop_event))

    # Give SSE subscriber a tick to attach before starting indexing
    await asyncio.sleep(0.02)
    await idx_service.index_document(doc_id, job_id, saved_path, "batched_paper.txt")
    await asyncio.wait_for(sse_task, timeout=5.0)
    stop_event.set()
    await ticker_task

    # Event loop stayed responsive across 3 x 0.12s blocking embed calls
    assert ticks >= 8

    # Verify batching (64 per batch)
    assert len(store.add_calls) >= 3
    assert store.add_calls[0] == 64
    assert store.add_calls[1] == 64
    assert sum(store.add_calls) == store.count()

    # Verify SSE stream yielded intermediate progress and terminal complete event
    statuses = [ev["data"].get("status") for ev in collected_events]
    assert "PARSING" in statuses
    assert "CHUNKING" in statuses
    assert "EMBEDDING" in statuses
    assert "INDEXING" in statuses
    assert collected_events[-1]["event"] == "complete"
    assert collected_events[-1]["data"] == {"status": "COMPLETED", "progress": 100}

    # Terminal SSE delivery must evict finished job from _job_progress
    assert doc_id not in idx_service_mod._job_progress


def test_seed_indexing_marks_zero_chunk_failure_as_failed(isolated_env):
    seed_dir = isolated_env["seed_dir"]

    # Valid seed document
    valid_seed = seed_dir / "valid_seed.txt"
    valid_seed.write_text(
        "Transformer architectures rely entirely on self-attention to compute sequence representations.",
        encoding="utf-8",
    )

    # Non-empty file containing only a page marker that cleans to empty text -> 0 usable chunks
    tiny_seed = seed_dir / "tiny_zero_chunks.txt"
    tiny_seed.write_text("Page 1 of 5", encoding="utf-8")

    idx_service = IndexingService()
    indexed_count = idx_service.index_seed_documents()

    assert indexed_count == 1
    doc_service = DocumentService()
    docs = {d["filename"]: d for d in doc_service.list_documents()}

    assert docs["valid_seed.txt"]["status"] == "COMPLETED"
    assert docs["tiny_zero_chunks.txt"]["status"] == "FAILED"
    assert docs["tiny_zero_chunks.txt"]["error"]
    assert "No usable text chunks" in docs["tiny_zero_chunks.txt"]["error"]

    job = doc_service.get_indexing_job(docs["tiny_zero_chunks.txt"]["id"])
    assert job is not None
    assert job["status"] == "FAILED"
    assert job["progress"] == 0

    # Re-running seed indexing must not create duplicate DB rows
    idx_service.index_seed_documents()
    assert len(doc_service.list_documents()) == 2


def test_sse_json_escaping_and_cache_eviction(isolated_env):
    client = TestClient(app)
    idx_service = IndexingService()

    with get_db_connection() as conn:
        conn.execute(
            """
            INSERT INTO documents (id, filename, path, file_type, file_size, status, is_seed)
            VALUES ('doc_err', 'broken.pdf', '/tmp/broken.pdf', '.pdf', 100, 'QUEUED', 0)
            """
        )
        conn.execute(
            """
            INSERT INTO indexing_jobs (id, document_id, status, progress)
            VALUES ('job_err', 'doc_err', 'QUEUED', 0)
            """
        )

    tricky_error = 'Parse failed at "line 1"\nC:\\bad\\path\\broken.pdf\r\nDetail: {\'bad\': true}'
    idx_service.update_job_status("job_err", "doc_err", "FAILED", 0, error=tricky_error)
    assert "doc_err" in idx_service_mod._job_progress

    res = client.get("/documents/doc_err/events")
    assert res.status_code == 200
    frames = _parse_sse_frames(res.text)
    assert len(frames) == 1
    assert frames[0]["event"] == "error"
    assert frames[0]["data"]["status"] == "FAILED"
    assert frames[0]["data"]["error"] == tricky_error

    # Evicted from in-memory progress cache after terminal event delivery
    assert "doc_err" not in idx_service_mod._job_progress

    # Subsequent SSE connection still gets terminal error cleanly from SQLite fallback
    res2 = client.get("/documents/doc_err/events")
    assert res2.status_code == 200
    frames2 = _parse_sse_frames(res2.text)
    assert frames2[0]["data"]["error"] == tricky_error

    # Bounded cache size prevents unbounded memory growth when SSE isn't consumed
    cap = idx_service_mod.MAX_JOB_PROGRESS_ENTRIES
    for i in range(cap + 25):
        idx_service_mod._bounded_cache_set(
            f"doc_bulk_{i}",
            {
                "job_id": f"job_bulk_{i}",
                "document_id": f"doc_bulk_{i}",
                "status": "COMPLETED",
                "progress": 100,
                "error": None,
            },
        )
    assert len(idx_service_mod._job_progress) == cap


def test_reindex_endpoint_cleans_stale_vectors_and_retries_failed_docs(isolated_env):
    client = TestClient(app)
    store = isolated_env["vector_store"]

    # Upload initial document
    upload_res = client.post(
        "/documents/upload",
        files={
            "file": (
                "paper_v1.txt",
                b"Attention mechanisms allow modeling dependencies without regard to distance. " * 3,
                "text/plain",
            )
        },
    )
    assert upload_res.status_code == 200
    doc_id = upload_res.json()["document_id"]
    first_job_id = upload_res.json()["job_id"]
    initial_chunk_ids = set(store.records.keys())
    assert len(initial_chunk_ids) >= 1

    # Inject a stale chunk for the same document_id to simulate prior run leftovers
    stale_id = f"{doc_id}_stale_ghost_chunk"
    store.records[stale_id] = {
        "id": stale_id,
        "embedding": [0.1, 0.2, 0.3],
        "document": "Stale leftover chunk",
        "metadata": {"document_id": doc_id, "document_name": "paper_v1.txt"},
    }

    # Re-index existing document
    reindex_res = client.post(f"/documents/{doc_id}/reindex")
    assert reindex_res.status_code == 200
    re_data = reindex_res.json()
    assert re_data["document_id"] == doc_id
    assert re_data["job_id"] != first_job_id
    assert re_data["status"] == "QUEUED"

    # Stale chunk must be removed and delete must precede re-upsert
    assert stale_id not in store.records
    assert doc_id in store.delete_calls
    delete_idx = store.op_order.index(("delete", doc_id))
    last_add_idx = max(i for i, op in enumerate(store.op_order) if op[0] == "add")
    assert delete_idx < last_add_idx

    status_res = client.get(f"/documents/{doc_id}/status")
    assert status_res.status_code == 200
    assert status_res.json()["status"] == "COMPLETED"
    assert status_res.json()["progress"] == 100

    # Test recovering a FAILED document via /reindex once file content is fixed
    doc_service = DocumentService()
    doc = doc_service.get_document(doc_id)
    assert doc is not None
    with get_db_connection() as conn:
        conn.execute("UPDATE documents SET status = 'FAILED', error = 'Transient error' WHERE id = ?", (doc_id,))
    retry_res = client.post(f"/documents/{doc_id}/reindex")
    assert retry_res.status_code == 200
    assert client.get(f"/documents/{doc_id}/status").json()["status"] == "COMPLETED"

    # Missing document returns 404
    assert client.post("/documents/nonexistent_doc/reindex").status_code == 404

    # Missing file on disk returns 404
    Path(doc["path"]).unlink()
    assert client.post(f"/documents/{doc_id}/reindex").status_code == 404

    # Active indexing document returns 409 Conflict
    idx_service_mod._active_documents.add(doc_id)
    try:
        assert client.post(f"/documents/{doc_id}/reindex").status_code == 409
    finally:
        idx_service_mod._active_documents.discard(doc_id)


@pytest.mark.asyncio
async def test_mid_batch_failure_cleans_partial_vectors_and_allows_direct_reindex(
    isolated_env, monkeypatch
):
    monkeypatch.setattr(settings, "chunk_size", 10)
    monkeypatch.setattr(settings, "chunk_overlap", 1)

    class FailingSecondBatchEmbedder(FakeEmbedder):
        def __init__(self):
            super().__init__()
            self.fail_on_second = True

        def embed_documents(self, texts: List[str]) -> List[List[float]]:
            if self.fail_on_second and len(self.calls) >= 1:
                raise RuntimeError("Simulated embedder timeout on batch 2")
            return super().embed_documents(texts)

    doc_service = DocumentService()
    embedder = FailingSecondBatchEmbedder()
    store = isolated_env["vector_store"]
    idx_service = IndexingService(embedder=embedder, vector_store=store, batch_size=5)

    words = [f"word{i}" for i in range(120)]
    doc_id, job_id, saved_path = doc_service.create_uploaded_document(
        "partial_fail.txt", (" ".join(words)).encode("utf-8")
    )

    await idx_service.index_document(doc_id, job_id, saved_path, "partial_fail.txt")

    doc = doc_service.get_document(doc_id)
    assert doc is not None
    assert doc["status"] == "FAILED"
    assert "Simulated embedder timeout" in (doc["error"] or "")
    # Partial batch 1 vectors must have been cleaned up on failure
    assert store.count() == 0

    # Fix embedder and directly invoke reindex_document without pre-queuing
    embedder.fail_on_second = False
    await idx_service.reindex_document(doc_id)
    doc_after = doc_service.get_document(doc_id)
    assert doc_after is not None
    assert doc_after["status"] == "COMPLETED"
    assert store.count() > 0


@pytest.mark.asyncio
async def test_real_indexing_errors_survive_active_langfuse_client(isolated_env, monkeypatch):
    import sys
    import types

    recorded_exits: List[tuple[Any, Any]] = []

    class MockObservationCM:
        def __init__(self, name: str, fail_enter: bool = False, fail_exit: bool = False):
            self.name = name
            self.fail_enter = fail_enter
            self.fail_exit = fail_exit

        def update(self, **kwargs):
            pass

        def __enter__(self):
            if self.fail_enter:
                raise ConnectionError("Langfuse __enter__ unavailable")
            return self

        def __exit__(self, exc_type, exc_val, exc_tb):
            recorded_exits.append((self.name, exc_type))
            if self.fail_exit:
                raise ConnectionError("Langfuse __exit__ unavailable")
            return False

    class MockLangfuseClient:
        def start_as_current_observation(self, name: str = "", **kwargs):
            return MockObservationCM(name=name)

        def flush(self):
            pass

    mock_langfuse_mod = types.ModuleType("langfuse")
    mock_langfuse_mod.propagate_attributes = lambda **kwargs: MockObservationCM(
        name="propagate_attributes"
    )
    monkeypatch.setitem(sys.modules, "langfuse", mock_langfuse_mod)
    monkeypatch.setattr(langfuse_client_mod, "_langfuse_client", MockLangfuseClient())
    monkeypatch.setattr(langfuse_client_mod, "_client_initialized", True)

    class ExplodingEmbedder(FakeEmbedder):
        def embed_documents(self, texts: List[str]) -> List[List[float]]:
            raise RuntimeError("Simulated active-Langfuse embed error")

    doc_service = DocumentService()
    idx_service = IndexingService(
        embedder=ExplodingEmbedder(),
        vector_store=isolated_env["vector_store"],
    )
    doc_id, job_id, saved_path = doc_service.create_uploaded_document(
        "langfuse_err.txt",
        b"Sufficient text content so parsing and chunking succeed before embedding fails.",
    )

    await idx_service.index_document(doc_id, job_id, saved_path, "langfuse_err.txt")

    doc = doc_service.get_document(doc_id)
    assert doc is not None
    assert doc["status"] == "FAILED"
    assert doc["error"] == "Simulated active-Langfuse embed error"
    assert ("embed-chunks", RuntimeError) in recorded_exits

    # Also verify __enter__ / __exit__ telemetry failures never swallow caller exceptions
    monkeypatch.setattr(
        langfuse_client_mod._langfuse_client,
        "start_as_current_observation",
        lambda name="", **kwargs: MockObservationCM(name=name, fail_enter=True),
    )
    with pytest.raises(ValueError, match="real caller error"):
        with langfuse_client_mod.trace_context("enter-fails") as span:
            assert isinstance(span, langfuse_client_mod.NoOpObservation)
            raise ValueError("real caller error")

    monkeypatch.setattr(
        langfuse_client_mod._langfuse_client,
        "start_as_current_observation",
        lambda name="", **kwargs: MockObservationCM(name=name, fail_exit=True),
    )
    with pytest.raises(ValueError, match="caller error survives exit failure"):
        with langfuse_client_mod.trace_context("exit-fails"):
            raise ValueError("caller error survives exit failure")

    monkeypatch.setattr(
        mock_langfuse_mod,
        "propagate_attributes",
        lambda **kwargs: MockObservationCM(name="propagate", fail_exit=True),
    )
    with pytest.raises(ValueError, match="caller error survives propagate exit"):
        with langfuse_client_mod.propagate_trace_attributes(tags=["test"]):
            raise ValueError("caller error survives propagate exit")
