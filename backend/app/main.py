import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from backend.app.config import settings
from backend.app.db.database import init_db
from backend.app.services.indexing_service import get_indexing_service
from backend.app.api.chat import router as chat_router
from backend.app.api.documents import router as documents_router
from backend.app.api.sessions import router as sessions_router
from backend.app.api.evaluation import router as evaluation_router
from backend.app.api.audio import router as audio_router
from backend.app.observability import get_langfuse_client, shutdown_tracing, is_tracing_enabled


def _warmup_runtime_services() -> None:
    """Pre-load retrieval models, corpus cache, and observability client off the event loop."""
    try:
        from backend.app.services.retrieval_service import get_retrieval_service
        retrieval = get_retrieval_service()
        retrieval.vector_store.get_all_chunks()
    except Exception as e:
        print(f"Retrieval warmup notice: {e}")

    try:
        get_langfuse_client()
    except Exception as e:
        print(f"Langfuse warmup notice: {e}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup: Initialize SQLite database and index seed documents off the event loop
    await asyncio.to_thread(init_db)

    try:
        idx_service = await asyncio.to_thread(get_indexing_service)
        indexed = await asyncio.to_thread(idx_service.index_seed_documents)
        if indexed > 0:
            print(f"Indexed {indexed} seed documents.")
        else:
            print("Seed documents already indexed.")
    except Exception as e:
        print(f"Seed indexing notice: {e}")

    warmup_task = asyncio.create_task(asyncio.to_thread(_warmup_runtime_services))

    try:
        yield
    finally:
        if not warmup_task.done():
            warmup_task.cancel()
            try:
                await warmup_task
            except (asyncio.CancelledError, Exception):
                pass
        # Shutdown cleanups: ensure Langfuse traces are flushed
        await asyncio.to_thread(shutdown_tracing)

app = FastAPI(
    title="Evidence-Grounded AI Research Assistant API",
    description="Local RAG application for answering technical questions from AI research papers.",
    version="1.0.0",
    lifespan=lifespan
)

# Enable CORS for React frontend
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Include API routers
app.include_router(chat_router)
app.include_router(documents_router)
app.include_router(sessions_router)
app.include_router(evaluation_router)
app.include_router(audio_router)

@app.get("/health")
def health_check():
    return {
        "status": "healthy",
        "provider": settings.llm_provider,
        "embedding_model": settings.embedding_model,
        "audio_model": "Whistle (16.9 MB)",
        "langfuse_observability": "connected" if is_tracing_enabled() else "disabled"
    }

# Serve built frontend if available
frontend_dist = Path("frontend/dist").resolve()


def _resolve_spa_asset(rel_path: str) -> Path | None:
    """Safely resolve a path inside frontend_dist, rejecting directory escapes."""
    clean_rel = rel_path.lstrip("/\\")
    if not clean_rel:
        return None
    target = (frontend_dist / clean_rel).resolve()
    if target == frontend_dist or not target.is_relative_to(frontend_dist):
        return None
    return target


@app.middleware("http")
async def spa_navigation_middleware(request, call_next):
    accept = request.headers.get("accept", "")
    if request.method == "GET" and "text/html" in accept:
        path = request.url.path
        if not path.startswith(("/docs", "/redoc", "/openapi.json", "/health")):
            index_file = frontend_dist / "index.html"
            if index_file.exists():
                target = _resolve_spa_asset(path)
                if not (target and target.exists() and target.is_file()):
                    return FileResponse(str(index_file))
    return await call_next(request)

if frontend_dist.exists() and (frontend_dist / "assets").exists():
    app.mount("/assets", StaticFiles(directory=str(frontend_dist / "assets")), name="assets")

@app.get("/{full_path:path}")
async def serve_spa(full_path: str):
    clean_rel = full_path.lstrip("/\\")
    if clean_rel:
        resolved = (frontend_dist / clean_rel).resolve()
        if resolved != frontend_dist and not resolved.is_relative_to(frontend_dist):
            raise HTTPException(status_code=404, detail="Not found")
        if resolved.exists() and resolved.is_file():
            return FileResponse(str(resolved))
    index_file = frontend_dist / "index.html"
    if index_file.exists():
        return FileResponse(str(index_file))
    return {"message": "Evidence-Grounded AI Research Assistant API. Frontend not yet built."}

