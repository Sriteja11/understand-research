import asyncio
import hashlib
import os
import re
import threading
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from backend.app.config import settings
from backend.app.db.database import get_db_connection
from backend.app.retrieval.vector_store import get_vector_store

ALLOWED_UPLOAD_EXTENSIONS = {".pdf", ".txt", ".md"}
UPLOAD_STREAM_CHUNK_SIZE = 64 * 1024


class DocumentService:
    """Manage documents and indexing jobs."""

    ALLOWED_EXTENSIONS = ALLOWED_UPLOAD_EXTENSIONS
    UPLOAD_CHUNK_SIZE = UPLOAD_STREAM_CHUNK_SIZE

    def __init__(
        self,
        upload_dir: Optional[Path] = None,
        seed_dir: Optional[Path] = None,
    ):
        self._upload_dir_override: Optional[Path] = Path(upload_dir) if upload_dir is not None else None
        self._seed_dir_override: Optional[Path] = Path(seed_dir) if seed_dir is not None else None
        self.upload_dir.mkdir(parents=True, exist_ok=True)
        self.seed_dir.mkdir(parents=True, exist_ok=True)

    @property
    def upload_dir(self) -> Path:
        path = (
            self._upload_dir_override
            if self._upload_dir_override is not None
            else settings.resolve_path(settings.upload_path)
        )
        path.mkdir(parents=True, exist_ok=True)
        return path

    @upload_dir.setter
    def upload_dir(self, value: Path) -> None:
        self._upload_dir_override = Path(value)

    @property
    def seed_dir(self) -> Path:
        path = (
            self._seed_dir_override
            if self._seed_dir_override is not None
            else settings.resolve_path(settings.seed_docs_path)
        )
        path.mkdir(parents=True, exist_ok=True)
        return path

    @seed_dir.setter
    def seed_dir(self, value: Path) -> None:
        self._seed_dir_override = Path(value)

    @staticmethod
    def _safe_unlink(path: Path) -> None:
        try:
            if path.exists() and path.is_file():
                path.unlink()
        except OSError:
            pass

    @staticmethod
    def compute_sha256_bytes(content: bytes) -> str:
        return hashlib.sha256(content).hexdigest()

    @staticmethod
    def compute_sha256_file(file_path: Path) -> str:
        hasher = hashlib.sha256()
        with open(file_path, "rb") as f:
            while chunk := f.read(UPLOAD_STREAM_CHUNK_SIZE):
                hasher.update(chunk)
        return hasher.hexdigest()

    @classmethod
    def sanitize_filename(cls, filename: str) -> str:
        """Strip directory components, reject null bytes/traversal, and clean unsafe chars."""
        if not filename or not isinstance(filename, str) or not filename.strip():
            raise ValueError("Filename missing.")

        if "\x00" in filename:
            raise ValueError("Invalid filename: null bytes are not allowed.")

        # Strip directory components across both POSIX and Windows separators
        basename = filename.replace("\\", "/").split("/")[-1]
        if basename in {"", ".", ".."}:
            raise ValueError("Invalid filename.")

        # Clean unsafe chars (including commas/brackets for citation regex compatibility)
        cleaned = re.sub(r"[^A-Za-z0-9._ -]", "_", basename).strip()
        while ".." in cleaned:
            cleaned = cleaned.replace("..", ".")
        cleaned = cleaned.strip(" .")

        if not cleaned or cleaned in {".", ".."}:
            raise ValueError("Invalid filename.")

        stem, ext = os.path.splitext(cleaned)
        ext = ext.lower()
        stem = stem.strip(" .")
        if not stem or stem in {".", ".."}:
            raise ValueError("Invalid filename.")

        if ext not in cls.ALLOWED_EXTENSIONS:
            raise ValueError(f"Unsupported file format '{ext}'. Allowed: .pdf, .txt, .md")

        if len(stem) > 180:
            stem = stem[:180].rstrip(" ._") or "document"

        safe_name = f"{stem}{ext}"
        if "/" in safe_name or "\\" in safe_name or ".." in safe_name or "\x00" in safe_name:
            raise ValueError("Invalid filename.")

        return safe_name

    def _build_safe_dest_path(self, doc_id: str, clean_filename: str) -> Path:
        resolved_upload_dir = self.upload_dir.resolve()
        dest_path = (resolved_upload_dir / f"{doc_id}_{clean_filename}").resolve()
        if dest_path == resolved_upload_dir or not dest_path.is_relative_to(resolved_upload_dir):
            raise ValueError("Resolved destination path escapes upload directory.")
        return dest_path

    def list_documents(self) -> List[Dict[str, Any]]:
        with get_db_connection() as conn:
            rows = conn.execute(
                "SELECT * FROM documents ORDER BY created_at DESC, rowid DESC"
            ).fetchall()
            return [dict(r) for r in rows]

    def get_document(self, doc_id: str) -> Optional[Dict[str, Any]]:
        with get_db_connection() as conn:
            row = conn.execute(
                "SELECT * FROM documents WHERE id = ?", (doc_id,)
            ).fetchone()
            return dict(row) if row else None

    def get_document_by_hash(self, content_hash: str) -> Optional[Dict[str, Any]]:
        if not content_hash:
            return None
        with get_db_connection() as conn:
            rows = conn.execute(
                "SELECT * FROM documents WHERE content_hash = ? ORDER BY created_at DESC, rowid DESC",
                (content_hash,)
            ).fetchall()
            for row in rows:
                doc = dict(row)
                if doc.get("status") != "FAILED":
                    doc_path = Path(doc["path"])
                    if doc_path.exists() and doc_path.is_file():
                        return doc
            return None

    def get_indexing_job(self, document_id: str) -> Optional[Dict[str, Any]]:
        with get_db_connection() as conn:
            row = conn.execute(
                "SELECT * FROM indexing_jobs WHERE document_id = ? ORDER BY started_at DESC, rowid DESC LIMIT 1",
                (document_id,)
            ).fetchone()
            return dict(row) if row else None

    def _ensure_job_record(self, document_id: str, status: str) -> str:
        job_id = f"job_{uuid.uuid4().hex[:8]}"
        progress = 100 if status == "COMPLETED" else 0
        with get_db_connection() as conn:
            conn.execute(
                """
                INSERT INTO indexing_jobs (id, document_id, status, progress, completed_at)
                VALUES (?, ?, ?, ?, CASE WHEN ? IN ('COMPLETED', 'FAILED') THEN CURRENT_TIMESTAMP ELSE NULL END)
                """,
                (job_id, document_id, status, progress, status)
            )
        return job_id

    def _insert_document_and_job(
        self,
        doc_id: str,
        job_id: str,
        filename: str,
        dest_path: Path,
        ext: str,
        file_size: int,
        content_hash: str,
    ) -> None:
        try:
            with get_db_connection() as conn:
                conn.execute(
                    """
                    INSERT INTO documents (id, filename, path, file_type, file_size, status, is_seed, content_hash)
                    VALUES (?, ?, ?, ?, ?, 'QUEUED', 0, ?)
                    """,
                    (doc_id, filename, str(dest_path), ext, file_size, content_hash)
                )
                conn.execute(
                    """
                    INSERT INTO indexing_jobs (id, document_id, status, progress)
                    VALUES (?, ?, 'QUEUED', 0)
                    """,
                    (job_id, doc_id)
                )
        except Exception:
            self._safe_unlink(dest_path)
            raise

    def create_uploaded_document(self, filename: str, content: bytes) -> tuple[str, str, str]:
        """Save uploaded bytes, create document and indexing records atomically."""
        clean_filename = self.sanitize_filename(filename)
        ext = os.path.splitext(clean_filename)[1].lower()

        max_bytes = settings.max_upload_size_mb * 1024 * 1024
        if len(content) > max_bytes:
            raise ValueError(f"File size exceeds maximum allowed of {settings.max_upload_size_mb} MB")

        if len(content) == 0:
            raise ValueError("Uploaded file is empty (0 bytes).")

        content_hash = self.compute_sha256_bytes(content)
        existing = self.get_document_by_hash(content_hash)
        if existing:
            job = self.get_indexing_job(existing["id"])
            job_id = job["id"] if job else self._ensure_job_record(existing["id"], existing["status"])
            return existing["id"], job_id, existing["path"]

        doc_id = f"doc_{uuid.uuid4().hex[:8]}"
        job_id = f"job_{uuid.uuid4().hex[:8]}"
        dest_path = self._build_safe_dest_path(doc_id, clean_filename)

        try:
            with open(dest_path, "wb") as f:
                f.write(content)
        except Exception:
            self._safe_unlink(dest_path)
            raise

        self._insert_document_and_job(
            doc_id=doc_id,
            job_id=job_id,
            filename=clean_filename,
            dest_path=dest_path,
            ext=ext,
            file_size=len(content),
            content_hash=content_hash,
        )

        return doc_id, job_id, str(dest_path)

    async def create_uploaded_document_stream(self, filename: str, upload_file: Any) -> Dict[str, Any]:
        """Stream an uploaded file to disk with incremental byte-limit and SHA-256 checks."""
        clean_filename = self.sanitize_filename(filename)
        ext = os.path.splitext(clean_filename)[1].lower()
        max_bytes = settings.max_upload_size_mb * 1024 * 1024

        doc_id = f"doc_{uuid.uuid4().hex[:8]}"
        job_id = f"job_{uuid.uuid4().hex[:8]}"
        dest_path = self._build_safe_dest_path(doc_id, clean_filename)

        hasher = hashlib.sha256()
        total_bytes = 0
        read_chunk_size = min(
            self.UPLOAD_CHUNK_SIZE,
            max(1024, int(max_bytes) + 1) if max_bytes > 0 else 1024,
        )

        try:
            out_file = await asyncio.to_thread(open, dest_path, "wb")
            try:
                while True:
                    chunk = await upload_file.read(read_chunk_size)
                    if not chunk:
                        break
                    total_bytes += len(chunk)
                    if total_bytes > max_bytes:
                        raise ValueError(
                            f"File size exceeds maximum allowed of {settings.max_upload_size_mb} MB"
                        )
                    hasher.update(chunk)
                    await asyncio.to_thread(out_file.write, chunk)
            finally:
                await asyncio.to_thread(out_file.close)

            if total_bytes == 0:
                raise ValueError("Uploaded file is empty (0 bytes).")

            content_hash = hasher.hexdigest()

            existing = await asyncio.to_thread(self.get_document_by_hash, content_hash)
            if existing:
                self._safe_unlink(dest_path)
                existing_job = await asyncio.to_thread(self.get_indexing_job, existing["id"])
                existing_job_id = (
                    existing_job["id"]
                    if existing_job
                    else await asyncio.to_thread(
                        self._ensure_job_record, existing["id"], existing["status"]
                    )
                )
                return {
                    "document_id": existing["id"],
                    "job_id": existing_job_id,
                    "file_path": existing["path"],
                    "filename": existing["filename"],
                    "status": existing["status"],
                    "content_hash": content_hash,
                    "duplicate": True,
                }

            await asyncio.to_thread(
                self._insert_document_and_job,
                doc_id,
                job_id,
                clean_filename,
                dest_path,
                ext,
                total_bytes,
                content_hash,
            )
        except Exception:
            self._safe_unlink(dest_path)
            raise

        return {
            "document_id": doc_id,
            "job_id": job_id,
            "file_path": str(dest_path),
            "filename": clean_filename,
            "status": "QUEUED",
            "content_hash": content_hash,
            "duplicate": False,
        }

    def delete_document(self, doc_id: str) -> bool:
        doc = self.get_document(doc_id)
        if not doc:
            return False

        # Remove from vector store
        store = get_vector_store()
        store.delete_document(doc_id)

        # Remove physical file only when strictly inside upload_dir
        raw_path = doc.get("path")
        if raw_path:
            try:
                resolved_upload_dir = self.upload_dir.resolve()
                resolved_file_path = Path(raw_path).resolve()
                if (
                    resolved_file_path != resolved_upload_dir
                    and resolved_file_path.is_relative_to(resolved_upload_dir)
                    and resolved_file_path.is_file()
                ):
                    resolved_file_path.unlink()
            except OSError:
                pass

        # Remove database records
        with get_db_connection() as conn:
            conn.execute("DELETE FROM indexing_jobs WHERE document_id = ?", (doc_id,))
            conn.execute("DELETE FROM documents WHERE id = ?", (doc_id,))

        return True


_default_document_service = None
_document_service_lock = threading.Lock()


def get_document_service() -> DocumentService:
    global _default_document_service
    if _default_document_service is None:
        with _document_service_lock:
            if _default_document_service is None:
                _default_document_service = DocumentService()
    return _default_document_service
