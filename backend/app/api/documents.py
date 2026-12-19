import asyncio
from typing import List

from fastapi import APIRouter, BackgroundTasks, File, HTTPException, UploadFile
from fastapi.responses import StreamingResponse

from backend.app.schemas.documents import (
    DocumentResponse,
    DocumentUploadResponse,
    IndexingStatusResponse,
)
from backend.app.services.document_service import get_document_service
from backend.app.services.indexing_service import (
    clear_document_progress,
    get_indexing_service,
)

router = APIRouter(prefix="/documents", tags=["documents"])


@router.post("/upload", response_model=DocumentUploadResponse)
async def upload_document(background_tasks: BackgroundTasks, file: UploadFile = File(...)):
    """Upload document (.pdf, .txt, .md) with streaming size checks and trigger background indexing."""
    doc_service = get_document_service()

    if not file.filename:
        raise HTTPException(status_code=400, detail="Filename missing.")

    try:
        result = await doc_service.create_uploaded_document_stream(file.filename, file)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    finally:
        await file.close()

    if result["duplicate"]:
        message = "Duplicate document detected; returning existing record."
    else:
        idx_service = get_indexing_service()
        background_tasks.add_task(
            idx_service.index_document,
            document_id=result["document_id"],
            job_id=result["job_id"],
            file_path=result["file_path"],
            filename=result["filename"],
        )
        message = "Document uploaded. Indexing in progress."

    return DocumentUploadResponse(
        document_id=result["document_id"],
        filename=result["filename"],
        status=result["status"],
        job_id=result["job_id"],
        message=message,
        content_hash=result["content_hash"],
        duplicate=result["duplicate"],
    )


@router.get("", response_model=List[DocumentResponse])
async def list_documents():
    """List all seed and uploaded documents."""
    doc_service = get_document_service()
    docs = await asyncio.to_thread(doc_service.list_documents)
    return [
        DocumentResponse(
            id=d["id"],
            filename=d["filename"],
            file_type=d["file_type"],
            file_size=d["file_size"],
            status=d["status"],
            is_seed=bool(d.get("is_seed", 0)),
            content_hash=d.get("content_hash"),
            error=d.get("error"),
            created_at=str(d.get("created_at", "")),
            updated_at=str(d.get("updated_at", "")),
        )
        for d in docs
    ]


@router.get("/{document_id}/status", response_model=IndexingStatusResponse)
async def get_document_status(document_id: str):
    """Retrieve indexing status and percentage progress."""
    doc_service = get_document_service()
    job = await asyncio.to_thread(doc_service.get_indexing_job, document_id)
    if not job:
        raise HTTPException(status_code=404, detail="Document job not found.")
    return IndexingStatusResponse(
        document_id=document_id,
        job_id=job["id"],
        status=job["status"],
        progress=job["progress"],
        error=job.get("error"),
    )


@router.get("/{document_id}/events")
async def stream_document_events(document_id: str):
    """Stream indexing progress updates via SSE."""
    idx_service = get_indexing_service()
    generator = idx_service.stream_indexing_progress(document_id)
    return StreamingResponse(
        generator,
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/{document_id}/reindex", response_model=DocumentUploadResponse)
async def reindex_document(document_id: str, background_tasks: BackgroundTasks):
    """Clean existing vectors and re-index an existing or failed document."""
    idx_service = get_indexing_service()
    try:
        job_id, doc = await asyncio.to_thread(idx_service.queue_reindex, document_id)
    except (LookupError, FileNotFoundError) as e:
        raise HTTPException(status_code=404, detail=str(e))
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    background_tasks.add_task(
        idx_service.reindex_document,
        document_id=document_id,
        job_id=job_id,
        clean_vectors=False,
    )

    return DocumentUploadResponse(
        document_id=document_id,
        filename=doc["filename"],
        status="QUEUED",
        job_id=job_id,
        message="Document queued for re-indexing.",
        content_hash=doc.get("content_hash"),
        duplicate=False,
    )


@router.delete("/{document_id}")
async def delete_document(document_id: str):
    """Delete a document from vector index and database."""
    doc_service = get_document_service()
    success = await asyncio.to_thread(doc_service.delete_document, document_id)
    if not success:
        raise HTTPException(status_code=404, detail="Document not found.")
    clear_document_progress(document_id)
    return {"message": f"Document {document_id} deleted successfully."}
