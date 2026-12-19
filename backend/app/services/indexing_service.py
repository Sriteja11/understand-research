import asyncio
from collections import OrderedDict
import json
from pathlib import Path
import threading
from typing import Any, AsyncIterator, Dict, List, Optional
import uuid

from backend.app.config import settings
from backend.app.db.database import get_db_connection
from backend.app.ingestion import get_parser_for_file
from backend.app.ingestion.base import Chunk, DocumentPage
from backend.app.ingestion.chunker import chunk_document
from backend.app.observability import flush_traces, propagate_trace_attributes, trace_context
from backend.app.retrieval.embedder import get_embedding_provider
from backend.app.retrieval.vector_store import get_vector_store
from backend.app.services.document_service import DocumentService

MAX_JOB_PROGRESS_ENTRIES = 256
DEFAULT_INDEX_BATCH_SIZE = 64

# In-memory progress tracking for active and recently completed indexing jobs
_job_progress: OrderedDict[str, Dict[str, Any]] = OrderedDict()
_progress_lock = threading.Lock()

# Active SSE subscribers: document_id -> set of (event_loop, asyncio.Queue)
_subscribers: Dict[str, set[tuple[asyncio.AbstractEventLoop, asyncio.Queue[Dict[str, Any]]]]] = {}
_subscribers_lock = threading.Lock()

# Per-document concurrency guards to prevent overlapping indexing runs
_active_doc_locks_guard = threading.Lock()
_doc_locks: Dict[str, threading.Lock] = {}
_active_documents: set[str] = set()


def _bounded_cache_set(document_id: str, payload: Dict[str, Any]) -> None:
    with _progress_lock:
        _job_progress[document_id] = dict(payload)
        _job_progress.move_to_end(document_id)
        while len(_job_progress) > MAX_JOB_PROGRESS_ENTRIES:
            evict_key = next(
                (
                    key
                    for key, info in _job_progress.items()
                    if info.get("status") in ("COMPLETED", "FAILED") and key != document_id
                ),
                None,
            )
            if evict_key is None:
                evict_key = next(
                    (key for key in _job_progress if key != document_id),
                    None,
                )
            if evict_key is None:
                break
            _job_progress.pop(evict_key, None)


def _evict_terminal_job(document_id: str, job_id: Optional[str] = None) -> None:
    with _progress_lock:
        entry = _job_progress.get(document_id)
        if not entry:
            return
        if entry.get("status") in ("COMPLETED", "FAILED"):
            if job_id is None or entry.get("job_id") == job_id:
                _job_progress.pop(document_id, None)


def clear_document_progress(document_id: str) -> None:
    """Remove any cached progress entry and lock entry for a deleted document."""
    with _progress_lock:
        _job_progress.pop(document_id, None)
    with _active_doc_locks_guard:
        if document_id not in _active_documents:
            _doc_locks.pop(document_id, None)


def _notify_subscribers(document_id: str, payload: Dict[str, Any]) -> None:
    with _subscribers_lock:
        subs = list(_subscribers.get(document_id, ()))
    for loop, queue in subs:
        try:
            if not loop.is_closed():
                loop.call_soon_threadsafe(queue.put_nowait, dict(payload))
        except RuntimeError:
            pass


class IndexingService:
    """Coordinate parsing, chunking, embedding, and vector upsert."""

    def __init__(
        self,
        embedder: Optional[Any] = None,
        vector_store: Optional[Any] = None,
        batch_size: int = DEFAULT_INDEX_BATCH_SIZE,
    ):
        self.embedder = embedder if embedder is not None else get_embedding_provider()
        self.vector_store = vector_store if vector_store is not None else get_vector_store()
        self.batch_size = max(1, int(batch_size))

    @staticmethod
    def _format_sse_event(event: str, payload: Dict[str, Any]) -> str:
        return f"event: {event}\ndata: {json.dumps(payload)}\n\n"

    @staticmethod
    def _get_progress_snapshot(document_id: str) -> Optional[Dict[str, Any]]:
        with _progress_lock:
            entry = _job_progress.get(document_id)
            return dict(entry) if entry is not None else None

    @staticmethod
    def _get_latest_job_from_db(document_id: str) -> Optional[Dict[str, Any]]:
        with get_db_connection() as conn:
            row = conn.execute(
                """
                SELECT status, progress, error, id AS job_id
                FROM indexing_jobs
                WHERE document_id = ?
                ORDER BY started_at DESC, rowid DESC
                LIMIT 1
                """,
                (document_id,),
            ).fetchone()
            return dict(row) if row else None

    @staticmethod
    def _get_document_from_db(document_id: str) -> Optional[Dict[str, Any]]:
        with get_db_connection() as conn:
            row = conn.execute(
                "SELECT * FROM documents WHERE id = ?", (document_id,)
            ).fetchone()
            return dict(row) if row else None

    @staticmethod
    def is_document_indexing(document_id: str) -> bool:
        with _active_doc_locks_guard:
            return document_id in _active_documents

    def update_job_status(
        self,
        job_id: str,
        document_id: str,
        status: str,
        progress: int,
        error: Optional[str] = None,
        *,
        notify: bool = True,
    ) -> Dict[str, Any]:
        payload = {
            "job_id": job_id,
            "document_id": document_id,
            "status": status,
            "progress": progress,
            "error": error,
        }
        _bounded_cache_set(document_id, payload)
        with get_db_connection() as conn:
            conn.execute(
                """
                UPDATE indexing_jobs
                SET status = ?, progress = ?, error = ?,
                    completed_at = CASE WHEN ? IN ('COMPLETED', 'FAILED') THEN CURRENT_TIMESTAMP ELSE completed_at END
                WHERE id = ?
                """,
                (status, progress, error, status, job_id),
            )
            conn.execute(
                """
                UPDATE documents
                SET status = ?, error = ?, updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (status, error, document_id),
            )
        if notify:
            _notify_subscribers(document_id, payload)
        return payload

    def _parse_pages(self, file_path: str, filename: str) -> List[DocumentPage]:
        with trace_context(
            name="parse-document",
            as_type="span",
            input={"file_path": str(file_path)},
        ) as parse_obs:
            parser = get_parser_for_file(str(file_path))
            pages = parser.parse(str(file_path))
            parse_obs.update(output={"pages_extracted": len(pages)})

        if not pages:
            raise ValueError(f"No pages extracted from {filename}")
        return pages

    def _build_chunks(
        self, document_id: str, filename: str, pages: List[DocumentPage]
    ) -> List[Chunk]:
        with trace_context(
            name="chunk-document",
            as_type="span",
            input={"page_count": len(pages), "chunk_size": settings.chunk_size},
        ) as chunk_obs:
            chunks = chunk_document(
                document_id=document_id,
                document_name=filename,
                pages=pages,
                chunk_size_words=settings.chunk_size,
                chunk_overlap_words=settings.chunk_overlap,
            )
            chunk_obs.update(output={"chunks_created": len(chunks)})

        if not chunks:
            raise ValueError(f"No usable text chunks generated from {filename}")
        return chunks

    def _embed_and_upsert_batches(
        self, document_id: str, job_id: str, chunks: List[Chunk]
    ) -> None:
        batch_size = max(1, int(self.batch_size))
        total_chunks = len(chunks)
        total_batches = (total_chunks + batch_size - 1) // batch_size

        for batch_idx in range(total_batches):
            start = batch_idx * batch_size
            end = min(start + batch_size, total_chunks)
            batch_chunks = chunks[start:end]
            texts = [c.text for c in batch_chunks]
            ids = [c.chunk_id for c in batch_chunks]
            metadatas = [c.metadata for c in batch_chunks]

            if total_batches == 1:
                emb_progress = 70
                idx_progress = 90
            else:
                emb_progress = 45 + int((45 * batch_idx) / total_batches)
                idx_progress = 45 + int((45 * (batch_idx + 0.5)) / total_batches)

            self.update_job_status(job_id, document_id, "EMBEDDING", emb_progress)
            with trace_context(
                name="embed-chunks",
                as_type="embedding",
                model=settings.embedding_model,
                input={
                    "chunks_count": len(batch_chunks),
                    "batch_index": batch_idx,
                    "total_batches": total_batches,
                },
            ) as emb_obs:
                embeddings = self.embedder.embed_documents(texts)
                emb_obs.update(output={"embeddings_generated": len(embeddings)})

            self.update_job_status(job_id, document_id, "INDEXING", idx_progress)
            with trace_context(
                name="chroma-upsert",
                as_type="span",
                input={
                    "records_to_insert": len(ids),
                    "batch_index": batch_idx,
                    "total_batches": total_batches,
                },
            ) as upsert_obs:
                self.vector_store.add(
                    ids=ids,
                    embeddings=embeddings,
                    documents=texts,
                    metadatas=metadatas,
                )
                upsert_obs.update(output={"status": "indexed", "count": len(ids)})

    def _safe_cleanup_vectors(self, document_id: str) -> None:
        try:
            self.vector_store.delete_document(document_id)
        except Exception:
            pass

    def _execute_indexing_pipeline_sync(
        self,
        document_id: str,
        job_id: str,
        file_path: str,
        filename: str,
        clean_vectors: bool = True,
    ) -> bool:
        """Unified synchronous parse -> chunk -> cleanup -> batched embed/upsert pipeline."""
        with _active_doc_locks_guard:
            doc_lock = _doc_locks.setdefault(document_id, threading.Lock())

        terminal_payload: Optional[Dict[str, Any]] = None
        succeeded = False

        with doc_lock:
            with _active_doc_locks_guard:
                _active_documents.add(document_id)
            try:
                with trace_context(
                    name="index-document",
                    as_type="span",
                    input={
                        "document_id": document_id,
                        "filename": filename,
                        "file_path": str(file_path),
                    },
                ) as idx_trace:
                    with propagate_trace_attributes(
                        tags=["ingestion", "indexing"],
                        metadata={"document_id": document_id, "filename": filename},
                    ):
                        upserted_started = False
                        existed_in_db = self._get_document_from_db(document_id) is not None
                        try:
                            source_path = Path(file_path)
                            if not source_path.exists() or not source_path.is_file():
                                raise FileNotFoundError(f"Document file not found: {file_path}")

                            self.update_job_status(job_id, document_id, "PARSING", 20)
                            pages = self._parse_pages(str(file_path), filename)

                            self.update_job_status(job_id, document_id, "CHUNKING", 40)
                            chunks = self._build_chunks(document_id, filename, pages)

                            if existed_in_db and self._get_document_from_db(document_id) is None:
                                self._safe_cleanup_vectors(document_id)
                                clear_document_progress(document_id)
                                return False

                            if clean_vectors:
                                self.vector_store.delete_document(document_id)

                            upserted_started = True
                            self._embed_and_upsert_batches(document_id, job_id, chunks)

                            # Guard against concurrent deletion while embedding/upserting was running
                            if existed_in_db and self._get_document_from_db(document_id) is None:
                                self._safe_cleanup_vectors(document_id)
                                clear_document_progress(document_id)
                                return False

                            with _active_doc_locks_guard:
                                _active_documents.discard(document_id)
                            terminal_payload = self.update_job_status(
                                job_id, document_id, "COMPLETED", 100, notify=False
                            )
                            idx_trace.update(
                                output={
                                    "pages": len(pages),
                                    "chunks": len(chunks),
                                    "status": "COMPLETED",
                                },
                                metadata={
                                    "document_id": document_id,
                                    "filename": filename,
                                },
                            )
                            succeeded = True

                        except Exception as err:
                            # Remove partial chunks if a multi-batch upsert failed mid-flight
                            if upserted_started:
                                self._safe_cleanup_vectors(document_id)
                            err_msg = str(err)
                            with _active_doc_locks_guard:
                                _active_documents.discard(document_id)
                            terminal_payload = self.update_job_status(
                                job_id, document_id, "FAILED", 0, error=err_msg, notify=False
                            )
                            idx_trace.update(level="ERROR", status_message=err_msg)
                            succeeded = False
            finally:
                with _active_doc_locks_guard:
                    _active_documents.discard(document_id)

        # Notify SSE listeners and flush telemetry ONLY after doc_lock and active flag are released
        # so an immediate POST /documents/{id}/reindex after `complete` never races into a 409.
        if terminal_payload is not None:
            _notify_subscribers(document_id, terminal_payload)
        flush_traces()
        return succeeded

    async def index_document(
        self,
        document_id: str,
        job_id: str,
        file_path: str,
        filename: str,
        *,
        clean_vectors: bool = True,
    ) -> None:
        """Execute full indexing pipeline asynchronously without blocking the event loop."""
        await asyncio.to_thread(
            self._execute_indexing_pipeline_sync,
            document_id,
            job_id,
            file_path,
            filename,
            clean_vectors,
        )

    def queue_reindex(self, document_id: str) -> tuple[str, Dict[str, Any]]:
        """Validate document, clean existing vectors, and enqueue a new reindex job."""
        with _active_doc_locks_guard:
            if document_id in _active_documents:
                raise RuntimeError(f"Document {document_id} indexing is already in progress.")
            doc_lock = _doc_locks.setdefault(document_id, threading.Lock())

        with doc_lock:
            with _active_doc_locks_guard:
                if document_id in _active_documents:
                    raise RuntimeError(f"Document {document_id} indexing is already in progress.")

            doc = self._get_document_from_db(document_id)
            if not doc:
                raise LookupError(f"Document {document_id} not found.")

            source_path = Path(doc["path"])
            if not source_path.exists() or not source_path.is_file():
                raise FileNotFoundError(
                    f"Source file for document {document_id} not found on disk."
                )

            # Clean old vectors first so stale chunks cannot persist
            self.vector_store.delete_document(document_id)

            content_hash = doc.get("content_hash") or DocumentService.compute_sha256_file(source_path)
            job_id = f"job_{uuid.uuid4().hex[:8]}"

            with get_db_connection() as conn:
                conn.execute(
                    """
                    UPDATE documents
                    SET status = 'QUEUED', error = NULL, content_hash = ?, updated_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                    """,
                    (content_hash, document_id),
                )
                conn.execute(
                    """
                    INSERT INTO indexing_jobs (id, document_id, status, progress)
                    VALUES (?, ?, 'QUEUED', 0)
                    """,
                    (job_id, document_id),
                )

            payload = {
                "job_id": job_id,
                "document_id": document_id,
                "status": "QUEUED",
                "progress": 0,
                "error": None,
            }
            _bounded_cache_set(document_id, payload)
            _notify_subscribers(document_id, payload)

            doc["status"] = "QUEUED"
            doc["error"] = None
            doc["content_hash"] = content_hash
            return job_id, doc

    async def reindex_document(
        self,
        document_id: str,
        job_id: Optional[str] = None,
        *,
        clean_vectors: Optional[bool] = None,
    ) -> None:
        """Retry or re-index an existing or failed document."""
        if job_id is None:
            job_id, doc = await asyncio.to_thread(self.queue_reindex, document_id)
            should_clean = False
        else:
            doc = await asyncio.to_thread(self._get_document_from_db, document_id)
            if not doc:
                raise LookupError(f"Document {document_id} not found.")
            should_clean = True if clean_vectors is None else clean_vectors

        await self.index_document(
            document_id=document_id,
            job_id=job_id,
            file_path=doc["path"],
            filename=doc["filename"],
            clean_vectors=should_clean,
        )

    async def stream_indexing_progress(self, document_id: str) -> AsyncIterator[str]:
        """Stream SSE events for a document's indexing job."""
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[Dict[str, Any]] = asyncio.Queue()
        sub_entry = (loop, queue)

        with _subscribers_lock:
            _subscribers.setdefault(document_id, set()).add(sub_entry)

        last_state: Optional[tuple[str, int]] = None
        try:
            info = self._get_progress_snapshot(document_id)
            if not info:
                info = await asyncio.to_thread(self._get_latest_job_from_db, document_id)

            if not info:
                yield self._format_sse_event("error", {"error": f"Document {document_id} not found"})
                return

            while True:
                status = info.get("status", "QUEUED")
                progress = int(info.get("progress", 0) or 0)
                error = info.get("error")
                job_id = info.get("job_id")

                current_state = (status, progress)
                if current_state != last_state or status in ("COMPLETED", "FAILED"):
                    last_state = current_state
                    if status == "FAILED":
                        yield self._format_sse_event(
                            "error",
                            {"status": "FAILED", "error": error or "Indexing failed"},
                        )
                        _evict_terminal_job(document_id, job_id)
                        return
                    if status == "COMPLETED":
                        yield self._format_sse_event(
                            "complete",
                            {"status": "COMPLETED", "progress": 100},
                        )
                        _evict_terminal_job(document_id, job_id)
                        return
                    yield self._format_sse_event(
                        "status",
                        {"status": status, "progress": progress},
                    )

                try:
                    info = await asyncio.wait_for(queue.get(), timeout=0.5)
                except asyncio.TimeoutError:
                    latest = self._get_progress_snapshot(document_id)
                    if not latest:
                        latest = await asyncio.to_thread(
                            self._get_latest_job_from_db, document_id
                        )
                    if not latest:
                        yield self._format_sse_event(
                            "error", {"error": f"Document {document_id} not found"}
                        )
                        return
                    info = latest
        finally:
            with _subscribers_lock:
                subs = _subscribers.get(document_id)
                if subs is not None:
                    subs.discard(sub_entry)
                    if not subs:
                        _subscribers.pop(document_id, None)

    @staticmethod
    def _discover_seed_files() -> List[Path]:
        seed_dir = settings.resolve_path(settings.seed_docs_path)
        files: List[Path] = []
        if seed_dir.exists():
            files = (
                list(seed_dir.glob("*.pdf"))
                + list(seed_dir.glob("*.txt"))
                + list(seed_dir.glob("*.md"))
            )
        if not files:
            alt_dir = settings.resolve_path("Research papers")
            if alt_dir.exists():
                files = (
                    list(alt_dir.glob("*.pdf"))
                    + list(alt_dir.glob("*.txt"))
                    + list(alt_dir.glob("*.md"))
                )
        return sorted(files)

    @staticmethod
    def _sync_existing_seed_record(file_path: Path, content_hash: str) -> None:
        filename = file_path.name
        with get_db_connection() as conn:
            existing = conn.execute(
                "SELECT id, content_hash FROM documents WHERE filename = ? AND is_seed = 1",
                (filename,),
            ).fetchone()
            if not existing:
                existing = conn.execute(
                    "SELECT id, content_hash FROM documents WHERE filename = ?",
                    (filename,),
                ).fetchone()
            if not existing:
                doc_id = f"seed_{uuid.uuid4().hex[:8]}"
                job_id = f"job_{uuid.uuid4().hex[:8]}"
                conn.execute(
                    """
                    INSERT INTO documents (id, filename, path, file_type, file_size, status, is_seed, content_hash)
                    VALUES (?, ?, ?, ?, ?, 'COMPLETED', 1, ?)
                    """,
                    (
                        doc_id,
                        filename,
                        str(file_path),
                        file_path.suffix.lower(),
                        file_path.stat().st_size,
                        content_hash,
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO indexing_jobs (id, document_id, status, progress, completed_at)
                    VALUES (?, ?, 'COMPLETED', 100, CURRENT_TIMESTAMP)
                    """,
                    (job_id, doc_id),
                )
            elif not existing["content_hash"]:
                conn.execute(
                    "UPDATE documents SET content_hash = ? WHERE id = ?",
                    (content_hash, existing["id"]),
                )

    @staticmethod
    def _prepare_seed_job(file_path: Path, content_hash: str) -> tuple[str, str]:
        filename = file_path.name
        file_size = file_path.stat().st_size
        job_id = f"job_{uuid.uuid4().hex[:8]}"
        with get_db_connection() as conn:
            existing = conn.execute(
                "SELECT id FROM documents WHERE filename = ? AND is_seed = 1",
                (filename,),
            ).fetchone()
            if existing:
                doc_id = existing["id"]
                conn.execute(
                    """
                    UPDATE documents
                    SET path = ?, file_type = ?, file_size = ?, status = 'QUEUED', error = NULL,
                        content_hash = ?, updated_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                    """,
                    (str(file_path), file_path.suffix.lower(), file_size, content_hash, doc_id),
                )
            else:
                doc_id = f"seed_{uuid.uuid4().hex[:8]}"
                conn.execute(
                    """
                    INSERT INTO documents (id, filename, path, file_type, file_size, status, is_seed, content_hash)
                    VALUES (?, ?, ?, ?, ?, 'QUEUED', 1, ?)
                    """,
                    (doc_id, filename, str(file_path), file_path.suffix.lower(), file_size, content_hash),
                )
            conn.execute(
                """
                INSERT INTO indexing_jobs (id, document_id, status, progress)
                VALUES (?, ?, 'QUEUED', 0)
                """,
                (job_id, doc_id),
            )
        return doc_id, job_id

    def index_seed_documents(self) -> int:
        """Scan seed directory synchronously and index any unindexed research papers."""
        pdf_files = self._discover_seed_files()
        if not pdf_files:
            return 0

        indexed_names = self.vector_store.list_indexed_document_names()
        with get_db_connection() as conn:
            seed_rows = {
                r["filename"]: dict(r)
                for r in conn.execute(
                    "SELECT id, filename, file_size, content_hash, status FROM documents WHERE is_seed = 1"
                ).fetchall()
            }
        indexed_count = 0

        for p in pdf_files:
            if p.name in indexed_names:
                existing_row = seed_rows.get(p.name)
                if (
                    existing_row
                    and existing_row.get("status") == "COMPLETED"
                    and existing_row.get("content_hash")
                    and existing_row.get("file_size") == p.stat().st_size
                ):
                    continue
                content_hash = DocumentService.compute_sha256_file(p)
                self._sync_existing_seed_record(p, content_hash)
                continue

            content_hash = DocumentService.compute_sha256_file(p)
            doc_id, job_id = self._prepare_seed_job(p, content_hash)
            if self._execute_indexing_pipeline_sync(
                document_id=doc_id,
                job_id=job_id,
                file_path=str(p),
                filename=p.name,
            ):
                indexed_count += 1

        return indexed_count


_default_indexing_service = None
_indexing_service_lock = threading.Lock()


def get_indexing_service() -> IndexingService:
    global _default_indexing_service
    if _default_indexing_service is None:
        with _indexing_service_lock:
            if _default_indexing_service is None:
                _default_indexing_service = IndexingService()
    return _default_indexing_service
