# Understand Research — Audit, Findings, Fixes, and Verification Report

**Workspace:** `c:\Users\srite\Code\understand-research`  
**Scope:** Cross-stack API/contract audit, backend reliability & performance fixes, frontend React/SSE/KaTeX/UI fixes, container/config remediation, automated test runs, live HTTP/SSE verification, and Playwright MCP browser verification.

---

## 1. Findings

### 1.1 Cross-Stack & API Contract Findings

1. **`POST /sessions` silently ignored JSON body `title`** (`backend/app/api/sessions.py`, `frontend/src/api/sessions.ts`, `backend/tests/test_api.py`):
   - `create_session(title: Optional[str] = "New Research Session")` defined `title` as a bare scalar parameter, causing FastAPI to treat it as a query parameter. Both `createSession` (`frontend/src/api/sessions.ts`) and `test_sessions_lifecycle` (`backend/tests/test_api.py`) sent JSON `{"title": ...}`, which FastAPI ignored and persisted as `"New Research Session"`.
2. **`'New Inquiry'` session auto-titling regression** (`frontend/src/pages/ChatPage.tsx`, `backend/app/services/chat_service.py`, `backend/app/api/sessions.py`):
   - Once `POST /sessions` respected JSON `title`, `ChatPage` created new sessions with `title = "New Inquiry"`, whereas `ChatService.save_message`, `ChatService.save_turn`, and `list_sessions` only replaced `title` when `title = 'New Research Session'`, `NULL`, or empty. UI-created threads stayed permanently titled `"New Inquiry"` after `fetchSessions()` refreshed the sidebar.
3. **Evaluation runs polluted user chat sessions** (`backend/app/services/evaluation_service.py`, `backend/app/services/chat_service.py`):
   - `EvaluationService.run_evaluation` called `ChatService.execute_chat(..., session_id=f"eval_sess_{run_id}")`, which unconditionally called `ensure_session`, persisting `eval_sess_*` rows in SQLite `sessions` (verified directly in `data/app.db`: `eval_sess_eval_9c4e5909`, plus `eval_sess_eval_7819de28` during baseline QA) and surfacing empty threads in `GET /sessions`.
4. **FastAPI `422` validation error payloads formatted as `"[object Object]"`** (`frontend/src/api/chat.ts`, `documents.ts`, `evaluation.ts`, `audio.ts`):
   - FastAPI returns `422` `detail` as an array of `{loc, msg, type}` objects. Passing `errJson.detail` directly to `new Error(...)` rendered `"[object Object]"`. Additionally, the chat composer `<textarea>` lacked `maxLength={2000}` matching `ChatRequest.message` (`backend/app/schemas/chat.py`).
5. **Document upload & TypeScript schema mismatches** (`frontend/src/types/index.ts`, `frontend/src/api/documents.ts`, `frontend/src/pages/DocumentsPage.tsx`, `backend/app/schemas/documents.py`):
   - `DocumentItem` omitted `content_hash?: string | null`; `EvaluationResult.answer_preview` was typed `string` instead of `string | null` (matching `EvaluationResultItem`); `uploadDocument` typed only `{ document_id, job_id }` and `DocumentsPage` ignored `duplicate`, `status`, and `message` from `DocumentUploadResponse`.
6. **SQLite UTC timestamp parsing** (`backend/app/db/database.py`, `frontend/src/pages/ChatPage.tsx`):
   - SQLite `CURRENT_TIMESTAMP` emits `"YYYY-MM-DD HH:MM:SS"` in UTC without `T` or `Z`, which `new Date(...)` interpreted in local timezone or failed on strict parsers.
7. **Windows `localhost` IPv6 fallback latency (`~2s`)** (`run_app.py`, `frontend/vite.config.ts`):
   - `uvicorn.run(..., host="0.0.0.0", port=8000)` bound IPv4 only, causing Windows `localhost` connections (`::1` first) to stall ~2 seconds before falling back to `127.0.0.1` (`2016.5–2065.1 ms` vs `2.2–6.0 ms` in QA baseline, `[::1]:8000` failing in `2028.7 ms`). `frontend/vite.config.ts` also proxied to `http://localhost:8000`.

### 1.2 Backend, Runtime & Configuration Findings

1. **`EvaluationService` scoring, latency, and startup/endpoint bugs** (`backend/app/services/evaluation_service.py`, `backend/app/api/evaluation.py`):
   - `else: refusal_correct = True` was indented under `if chat_res.trace_id:` instead of `if q_type == "unanswerable":`, leaving `refusal_correct=False` on non-unanswerable cases when Langfuse was active and overwriting failed unanswerables to `True` when `trace_id` was `None`.
   - `await asyncio.sleep(1.5)` executed inside `start_t`..`latency`, inflating every question's `latency_ms` by `~1500 ms` (including after the final question).
   - `EvaluationService.__init__()` eagerly called `get_chat_service()`, synchronously loading `SentenceTransformer`, `CrossEncoder`, ChromaDB, and the LLM provider on `GET /evaluation` (causing `8563.3 ms` cold latency in QA baseline).
   - `POST /evaluation/run` did not enforce `ge=1` on `limit`, so `limit=0` ran the suite instead of returning `422`.
2. **Immediate `POST /documents/{id}/reindex` `409` race** (`backend/app/services/indexing_service.py`):
   - `_execute_indexing_pipeline_sync` released `_active_documents` in `finally:` *after* calling `update_job_status(..., "COMPLETED", 100)` (which notified SSE `complete` subscribers) and `flush_traces()`. Calling `/reindex` immediately after `COMPLETED` / `complete` raced into `409 Conflict` (reproduced twice in QA baseline).
   - Concurrent document deletion during embedding could also leave orphan vectors in ChromaDB.
3. **Event-loop blocking & SQLite concurrency** (`backend/app/services/chat_service.py`, `backend/app/api/sessions.py`, `backend/app/api/audio.py`, `backend/app/api/chat.py`, `backend/app/main.py`, `backend/app/db/database.py`):
   - Synchronous retrieval/reranking, SQLite queries, Whisper/Whistle transcription, and Langfuse flushes ran directly inside `async def` handlers and `chat_stream`, stalling concurrent `GET /health` probes up to `1387.5 ms` and `1511.1 ms` during `POST /chat`.
   - SQLite connections lacked `busy_timeout = 30000`, `PRAGMA foreign_keys = ON`, `WAL` mode, and indexes on hot columns (`messages(session_id, created_at)`, `sessions(updated_at DESC)`, `documents(created_at DESC)`). `DELETE /sessions/{session_id}` returned `200` on missing IDs instead of `404`.
4. **Chat SSE error handling, orphan messages, and LLM provider edge cases** (`backend/app/services/chat_service.py`, `backend/app/llm/openrouter.py`, `gemini.py`, `ollama.py`, `backend/app/prompts/answer.py`):
   - `chat_stream` inserted a `user` message eagerly before completion; client disconnects/aborts left orphan `user` rows (verified in QA baseline), and errors before `llm_provider.stream` crashed the ASGI stream without `event: error`.
   - `format_context_block` used `or` fallbacks on item fields (mishandling `0.0` scores) and did not escape XML boundary tags in retrieved chunks.
   - `OpenRouterProvider.stream` lacked fast-fail on `401`/`403`, failed silently or without clear error when all candidate models hit `429` or empty streams, and used a 90s blanket timeout. `GeminiProvider.stream` could retry `429` after yielding partial tokens, and `OllamaProvider` did not surface JSON `"error"` payloads.
5. **Retrieval caching, startup, audio, and path traversal** (`backend/app/retrieval/*.py`, `backend/app/api/audio.py`, `backend/app/services/audio_service.py`, `backend/app/main.py`):
   - `SentenceTransformer` and `CrossEncoder` bypassed local HF cache checks on startup; `HybridReranker.lexical_search` re-tokenized the corpus per query; `rerank()` invoked `cross_encoder.predict` twice for expanded queries; `ChromaVectorStore._cached_chunks` and singleton factories lacked synchronization.
   - `POST /audio/transcribe` wrapped `HTTPException(400)` for empty files inside `except Exception`, returning `500`; had no upload size guard; and `AudioService` did not cleanly reject 0-sample or invalid-geometry WAVs with `400`.
   - `main.py` SPA asset resolution lacked `.resolve().is_relative_to(frontend_dist)` path-traversal protection.
6. **Config, placeholder secrets, and Docker files** (`.env.example`, `backend/app/config.py`, `backend/app/observability/langfuse_client.py`, `docker-compose.yml`, `Dockerfile.backend`, `requirements.txt`):
   - `.env.example` had duplicate `LLM_PROVIDER` definitions, `RERANK_TOP_K=4` vs `config.py` default `6`, and non-empty placeholders (`your_openrouter_api_key_here`, `pk-lf-...`, `sk-lf-...`) that triggered Langfuse `auth_check()` calls and OpenRouter 401s when `run_app.py` copied `.env.example` to `.env`.
   - `docker-compose.yml` used deprecated `version: '3.8'`, hardcoded `LLM_PROVIDER=gemini`, and omitted OpenRouter/Ollama/Langfuse variables. `Dockerfile.backend` omitted a frontend build stage and `HEALTHCHECK`, and the repo lacked `.dockerignore`. `requirements.txt` listed unused `pypdf>=5.0.0` and `sse-starlette>=2.1.0` while omitting direct `numpy` and `pyyaml` dependencies.

### 1.3 Frontend & Live Browser Audit Findings

1. **Inline citation delimiter bug & inspector matching** (`frontend/src/pages/ChatPage.tsx`, `frontend/src/components/ChatMessageItem.tsx`):
   - `#cite__` anchors serialized payload fields with `::` but split on `__`, falling back to placeholder text instead of opening the retrieved evidence excerpt. Evidence lookups also did not prioritize `chunk_id`.
2. **LaTeX math unrendered & Markdown underscore corruption** (`frontend/src/components/ChatMessageItem.tsx`, verified in Phase 1 Playwright audit):
   - `\(...\)` and `\[...\]` rendered literally with stripped backslashes, and adjacent math subscripts (`\hat{a}_t`, `c_t`, `c_{t+1}`, `d_k`, `Σ_{i=1}^{d_k}`) were parsed by Markdown as `<em>...</em>` italics, corrupting equations and prose.
3. **Chat SSE stream parsing, race conditions & UI states** (`frontend/src/api/chat.ts`, `frontend/src/pages/ChatPage.tsx`, `frontend/src/components/ChatMessageItem.tsx`):
   - `streamChat` lacked `AbortSignal`, CRLF normalization, trailing buffer flush on EOF, multi-line `data:` joining, and terminal-event error reporting (leaving `isStreaming` stuck if the stream dropped).
   - Switching/deleting sessions mid-stream could bleed tokens across sessions; stopping before the first token left an empty card displaying `"Source Grounded"`; stream errors also displayed `"Source Grounded"`; React StrictMode could double-create initial sessions; and `event: evidence` gave no intermediate progress transition before the first token.
4. **Documents SSE lifecycle & `fetchDocuments` cancellation** (`frontend/src/api/documents.ts`, `frontend/src/pages/DocumentsPage.tsx`, `frontend/src/components/Navigation.tsx`):
   - Native `EventSource` `'error'` events (`e.data === undefined`) parsed `'{}'` and marked healthy jobs `'FAILED'`; subscriptions leaked on unmount; in-progress docs did not resume SSE on mount; failed docs had no Retry action; and `Navigation` + `ChatPage` fired duplicate `/documents` fetches where aborting one caller's `AbortSignal` could abort the shared request.
5. **AudioInput stale closure & permission feedback** (`frontend/src/components/AudioInput.tsx`, `frontend/src/utils/audioRecorder.ts`):
   - The 30s auto-stop `setInterval` captured a stale `stopAndTranscribe` closure (`isRecording === false`), sticking recording at `0:30`; `status?.available === false` did not disable mic recording; `getUserMedia` lacked a pending indicator and unmount/cancel cancellation; and `ScriptProcessorNode` routed directly to `destination` without a muted `GainNode`.
6. **Missing `ErrorBoundary`, dark-mode contrast, layout & bundle issues** (`frontend/src/App.tsx`, `frontend/src/components/ErrorBoundary.tsx`, `frontend/src/components/Navigation.tsx`, `frontend/src/index.css`, `frontend/index.html`, `frontend/vite.config.ts`):
   - Lazy-loaded routes lacked an `ErrorBoundary`; dark mode active tabs/toggles retained a bright white top inset shadow (`rgba(255,255,255,0.9)`) and light `.kbd-shortcut` pills; scrolled sidebar items bled behind `Filter threads…`; the 1-line `HELM` hero card centered vertically instead of top-aligning; missing favicon caused repeated `/favicon.ico` requests; and all dependencies shipped in one unsplit `439.77 kB` JS bundle.

---

## 2. Fixes Implemented

### 2.1 Backend Fixes

- **Sessions & SQLite Concurrency** (`backend/app/api/sessions.py`, `backend/app/schemas/sessions.py`, `backend/app/db/database.py`, `backend/app/services/chat_service.py`):
  - Added `SessionCreateRequest` with optional `Body(default=None)` + `Query` fallback in `create_session`; updated `delete_session` to return `404` when `rowcount == 0`; offloaded all session endpoints via `asyncio.to_thread`.
  - Added shared `DEFAULT_SESSION_TITLES = ("New Research Session", "New Inquiry")` and `format_session_title()` across `save_message`, `save_turn`, and `_list_sessions_sync`, plus a pre-update `SELECT` check to avoid write locks on clean reads and `, rowid ASC/DESC` tie-breakers.
  - Filtered `id NOT LIKE 'eval_sess_%'` in `_list_sessions_sync` and pruned legacy empty `eval_sess_%` rows in `init_db()`.
  - Enabled SQLite `timeout=30.0`, `PRAGMA busy_timeout = 30000`, `PRAGMA foreign_keys = ON`, `PRAGMA journal_mode = WAL`, `PRAGMA synchronous = NORMAL`, and indexes on `documents(content_hash)`, `documents(created_at DESC)`, `indexing_jobs(document_id, started_at)`, `messages(session_id, created_at)`, and `sessions(updated_at DESC)`.
- **Evaluation Service & Endpoints** (`backend/app/services/evaluation_service.py`, `backend/app/api/evaluation.py`):
  - Made `EvaluationService.chat_service` a lazy, lock-guarded property so `GET /evaluation` never initializes ML models; offloaded `get_latest_results`, `load_dataset`, SQLite inserts (`_persist_result_sync`), and `export_results` to `asyncio.to_thread`; added `ge=1` to `limit` in `run_evaluation`.
  - Fixed `refusal_correct` indentation (`else: refusal_correct = True` paired with `if q_type == "unanswerable":`), measured `latency` before `asyncio.sleep(1.5)` (skipping sleep after the last case), and passed `persist_session=False` to `execute_chat`.
- **Indexing & Document Concurrency** (`backend/app/services/indexing_service.py`, `backend/app/services/document_service.py`, `backend/app/api/documents.py`):
  - In `_execute_indexing_pipeline_sync`, cleared `_active_documents` and released `doc_lock` *before* emitting terminal SSE notifications (`_notify_subscribers`) and calling `flush_traces()`, and guarded `queue_reindex` with `_doc_locks` and `_active_documents`.
  - Added mid-flight DB deletion checks inside `_execute_indexing_pipeline_sync` to remove partial Chroma vectors if a document is deleted during embedding; pruned `_doc_locks` in `clear_document_progress`; skipped redundant SHA-256 hashing for already-`COMPLETED` seed records; added `, rowid DESC` ordering and thread-safe singleton locking in `DocumentService`.
- **Chat Streaming, Security & LLM Providers** (`backend/app/services/chat_service.py`, `backend/app/api/chat.py`, `backend/app/prompts/answer.py`, `backend/app/prompts/security.py`, `backend/app/services/security_service.py`, `backend/app/llm/openrouter.py`, `gemini.py`, `ollama.py`):
  - Made `ChatService` dependencies lazy/lock-guarded; validated queries before session writes; persisted `user` + `assistant` messages atomically in `save_turn()` only on completion so disconnects leave zero orphan messages; wrapped post-validation streaming in `try/except` emitting `event: error`; rejected empty LLM streams; offloaded retrieval, DB turns, Langfuse score recording/flushing to `asyncio.to_thread`.
  - Added `_get_field` (preserving `0.0` scores) and `sanitize_boundary_tags` in `format_context_block`.
  - Updated `OpenRouterProvider` (`is_placeholder_secret` rejection, `httpx.Timeout(connect=10.0, read=25.0, write=10.0, pool=10.0)`, `401`/`403` fast-fail via `PermissionError`, SSE JSON `error` handling, raising `RuntimeError` when all candidates fail/429), `GeminiProvider.stream` (`yielded_any` guard against duplicate retry output), and `OllamaProvider` (surfacing JSON `error` responses).
- **Retrieval Caching & Thread Safety** (`backend/app/retrieval/embedder.py`, `reranker.py`, `vector_store.py`, `backend/app/services/retrieval_service.py`):
  - Added `local_files_only=True` cache-first initialization with network fallback in `LocalSentenceTransformerEmbedder` and `HybridReranker._load_cross_encoder`.
  - Added bounded `OrderedDict` token-frequency cache (`_MAX_TOKEN_CACHE_ENTRIES = 4096`) in `HybridReranker.lexical_search`, batched query + expanded-query pairs in `CrossEncoder.predict` and `embed_documents`, protected `ChromaVectorStore._cached_chunks` with `threading.RLock` + `_cache_version`, and locked all singleton `get_*()` accessors.
- **Audio, SPA Security, Startup & Config** (`backend/app/api/audio.py`, `backend/app/services/audio_service.py`, `backend/app/main.py`, `backend/app/config.py`, `backend/app/observability/langfuse_client.py`, `run_app.py`, `.env.example`, `docker-compose.yml`, `Dockerfile.backend`, `.dockerignore`, `requirements.txt`):
  - Fixed `transcribe_audio` HTTPException handling, added chunked max-size checks and `await file.close()`, offloaded `service.transcribe` to `asyncio.to_thread`, and rejected empty/0-frame/invalid WAVs with HTTP `400`.
  - Added `_resolve_spa_asset` and `.resolve().is_relative_to(frontend_dist)` checks in `backend/app/main.py`; offloaded `lifespan` `init_db` / `index_seed_documents` and added background `_warmup_runtime_services`.
  - Added `create_dual_stack_sockets(8000)` (`0.0.0.0` + `::` with `IPV6_V6ONLY`) and retrieval/Langfuse pre-warming in `run_app.py`, using `importlib.util.find_spec` in `bootstrap()`.
  - Added `is_placeholder_secret()` in `config.py` / `langfuse_client.py`; cleaned `.env.example` (`RERANK_TOP_K=6`, blank placeholder keys, single `LLM_PROVIDER=openrouter`); updated `docker-compose.yml` (removed `version`, parameterized OpenRouter/Gemini/Ollama/Langfuse env vars); added multi-stage `frontend-builder` + `HEALTHCHECK` to `Dockerfile.backend`; created `.dockerignore`; cleaned `requirements.txt` (removed unused `pypdf`/`sse-starlette`, added `numpy>=1.26.0` and `pyyaml>=6.0`).

### 2.2 Frontend Fixes

- **Markdown, LaTeX & Citation Inspector** (`frontend/src/utils/markdown.ts`, `frontend/src/components/ChatMessageItem.tsx`, `frontend/src/utils/papers.ts`, `frontend/package.json`):
  - Added `katex`, `remark-math`, and `rehype-katex` (bundled offline with KaTeX `.woff2`/`.woff`/`.ttf` assets). Implemented `formatAssistantMarkdown` to protect code/links/URLs, normalize `\[...\]` / `\(...\)`, preserve standalone currency (`$5`), and wrap bare math (`√d_k`, `Σ_{i=1}^{d_k}`, `c_{t+1}`, `d_k`, `QK^T`) before Markdown emphasis runs.
  - Fixed `parseCitationHref` to handle `::` (and legacy `__`) delimiters and prioritized `chunk_id` matching in `findMatchingEvidence`. Added `formatShortDate` for SQLite UTC timestamps.
- **Chat Streaming & Session State** (`frontend/src/api/chat.ts`, `frontend/src/pages/ChatPage.tsx`, `frontend/src/types/index.ts`):
  - Rewrote `streamChat` with `AbortSignal`, split-chunk `\r\n` normalization, EOF buffer flushing, multi-line `data:` support, and unexpected-close error callback.
  - Added `AbortController` cleanup across session switches/deletes/unmounts, monotonic `streamTokenRef`, `requestAnimationFrame` token batching, `handleStopStreaming` with `isStopped` state (`Stopped` badge instead of `Source Grounded`), `isError` badge (`Request Error`), `maxLength={2000}`, and `"Searching papers and verifying citations…"` -> `"Synthesizing grounded answer…"` transition on `event: evidence`.
- **API Clients, Documents SSE & Deduplication** (`frontend/src/api/errors.ts`, `documents.ts`, `sessions.ts`, `evaluation.ts`, `audio.ts`, `frontend/src/pages/DocumentsPage.tsx`):
  - Added `extractApiError` across all API clients so FastAPI 422 arrays format cleanly.
  - Updated `subscribeToDocumentEvents` to distinguish server JSON `event: error` frames from native `EventSource` disconnects (`pollStatusFallback` via `/documents/{id}/status`), tracked/cleaned active subscriptions in `DocumentsPage`, resumed SSE for in-progress documents on mount, handled `duplicate` upload responses, and added Retry (`reindexDocument`) for `FAILED` docs.
  - Added TTL + in-flight deduplication in `fetchDocuments` with `raceWithAbortSignal` so one caller aborting does not cancel shared requests for mounted siblings.
- **Audio Input & Recorder** (`frontend/src/components/AudioInput.tsx`, `frontend/src/utils/audioRecorder.ts`):
  - Fixed the 30s auto-stop stale closure via `isRecordingRef` + reactive `useEffect`; gated recording on `isAudioUnavailable`; added `isRequestingPermission` (`"Requesting microphone…"`), unmount/cancel guard (`recordingAttemptRef`), `AbortController` cancellation, and muted `GainNode` audio graph routing.
- **Routing, ErrorBoundary, Dark Mode, Layout & Bundle** (`frontend/src/App.tsx`, `frontend/src/components/ErrorBoundary.tsx`, `frontend/src/components/Navigation.tsx`, `frontend/src/index.css`, `frontend/index.html`, `frontend/vite.config.ts`):
  - Added `ErrorBoundary` + `lazyWithRetry` around `Suspense`/`Routes`; added inline SVG favicon in `index.html`; fixed dark-mode shadows (`.nav-active-pill`, `.segmented-pill-active`) and `.dark .kbd-shortcut`; added `overflow-hidden` and filter-header separation on the chat sidebar; top-aligned hero prompt cards; replaced `role="tab"` with `aria-current="page"`; pointed Vite proxy targets to `127.0.0.1:8000`; and split chunks (`vendor-react`, `vendor-markdown`, `vendor-icons`, lazy `DocumentsPage`/`EvaluationPage`).

---

## 3. Reliability & Performance Improvements (Observed Before vs. After)

| Area / Metric | Baseline Observed | Post-Fix Observed | Source |
| :--- | :--- | :--- | :--- |
| **`pytest` Full Suite** | `120 passed, 2 warnings in 61.74s` | `135 passed, 2 warnings in 49.39s` (`38.01s` warm) | `@backend-dev` #12/#15; verifier `task-196` |
| **Frontend Prod Build (`npm run build`)** | Single JS bundle `index-KlRpgtg3.js` (`439.77 kB` / gzip `130.98 kB`) | Split chunks (`index-C3CrmQ5v.js` `75.17 kB`, lazy routes `17.03–17.90 kB`, bundled KaTeX fonts/CSS), built in `4.36s` | `@frontend-dev` #10/#21; verifier `task-237` |
| **`localhost/health` (Windows IPv6)** | `[2016.5, 2065.1, 2035.8] ms` (`[::1]:8000` failed in `2028.7 ms`) | `[5.6, 16.2, 15.3, 2.3, 2.2] ms` (`[::1]:8000` connected in `13.9 ms`) | `@qa` #11, #20 |
| **Cold `GET /evaluation`** | `8563.3 ms` | `29.0 ms` (~295x faster) | `@qa` #6/#11, #20 |
| **Event-Loop Responsiveness During `POST /chat`** | Concurrent `GET /health` spiked to `1387.5 ms` & `1511.1 ms` (154 probes) | Concurrent `GET /health` stayed `2.1–27.1 ms` (`>50ms=[]`, 80 probes, all `200`) | `@qa` #11, #20 |
| **Model Cache-First Load** | `14.51 s` (embedder) / `8.81 s` (cross-encoder) | `0.20 s` (embedder) / `0.15 s` (cross-encoder) | `@backend-dev` #12 |
| **Document Upload SSE + Immediate Reindex** | `.md` SSE `250.4 ms`; `POST /reindex` at `0 ms` returned `409 Conflict` | `.md` SSE `116.2 ms`; `POST /reindex` at `0 ms` returned `200 QUEUED` (`48.7 ms`) -> `COMPLETED` | `@qa` #11, #20 |
| **Initial Browser Page Load & Deduplication** | Duplicate `GET /documents` (2x), `/favicon.ico` requests, `eval_sess_*` in sidebar | `GET /documents` fired `1` time, `0` `/favicon.ico` requests, `0` `eval_sess_*` rows, `TTFB=104.8 ms`, `loadEventEnd=235.5 ms` | Playwright Phase 2 (`@coordinator` #30) |

---

## 4. Verification Results

### 4.1 Automated Backend Tests & Frontend Build

- **Full Backend Test Suite** (`.venv\Scripts\python.exe -m pytest -v` after final backend edits): **`135 passed, 2 warnings in 49.39s`**, covering API lifecycle/SPA/traversal (`test_api.py`), audio resampling/error handling (`test_audio.py`), ingestion parsers/chunker/pipeline (`test_ingestion*.py`), OpenRouter retry/error paths (`test_openrouter.py`), hybrid retrieval/reranker caching (`test_retrieval.py`), security boundaries (`test_security.py`), observability (`test_observability.py`), and evaluation/concurrency/dual-stack/session-auto-titling (`test_evaluation_and_concurrency.py`).
- **Frontend TypeScript & Production Build** (`npm run build` / `tsc && vite build` after final frontend edits): exited **`0`** in **`4.36s`**, transforming **`1876` modules** into `frontend/dist/` (plus `.\node_modules\.bin\tsc.cmd --noEmit --noUnusedLocals --noUnusedParameters` exit `0` reported by `@frontend-dev`).
- **Post-Rebuild API & SPA Smoke Run** (`.venv\Scripts\python.exe -m pytest backend/tests/test_api.py -v` after final `frontend/dist/` build): **`7 passed, 2 warnings in 10.33s`**.

### 4.2 Live Server HTTP, SSE & Concurrency Verification (`@qa` #20, #23)

Verified against the restarted `python -u run_app.py` server on `http://localhost:8000` / `http://127.0.0.1:8000`:
- `localhost/health` (`2.2–16.2 ms`), `127.0.0.1/health` (`1.5–22.8 ms`), and `[::1]:8000` (`13.9 ms`) all succeeded.
- `GET /evaluation` (`29.0 ms`, `eval_9c4e5909`), `POST /evaluation/run?limit=0` (`422`), and `GET /sessions` (`28.1 ms`, zero `eval_sess_*` rows).
- Grounded `POST /chat` SSE (`ttfb=10.0 ms`, `evidence=1418.8 ms`, `first_token=8086.3 ms`, `complete=12094.2 ms`, `total=12531.7 ms`, `192` tokens, `2` citations, `3` evidence chunks), non-blocking `GET /health` concurrency (`2.1–27.1 ms`), out-of-scope refusal (`1497.9 ms`, `grounded=False`), `POST /chat/sync` (`200` in `43727.0 ms`), `POST /chat/feedback` (`200`, `1537.2 ms`).
- `POST /sessions` JSON `{"title": "New Inquiry"}` persisted `"New Inquiry"` and auto-titled after 1 turn; mid-stream `POST /chat` disconnect left `0` orphan messages; `DELETE` missing session returned `404`.
- `.md` upload (`15.0 ms`) -> `/events` SSE (`116.2 ms`) -> immediate `POST /reindex` at `0 ms` (`200 QUEUED`) -> `COMPLETED`, duplicate upload (`200`, `duplicate=true`), temporary doc cleanup (`10` preserved docs).
- `GET /audio/status` (`2.5 ms`, `available=true`), `POST /audio/transcribe` (0.5s silent WAV `200` in `68.4 ms`; 0-byte WAV `400` in `2.0 ms`; corrupt WAV `400` in `2.0 ms`).
- Rebuilt SPA routes (`/`, `/chat`, `/documents`, `/evaluation` -> `200`, inline SVG icon, zero `/favicon.ico`), split JS/CSS and `KaTeX_Main-Regular-B22Nviop.woff2` assets (`200`), and path-traversal attempts (`404`, no `.env` leakage).

### 4.3 Live Playwright MCP Browser E2E Verification (`@coordinator` #30)

Verified end-to-end in browser on `http://localhost:8000`:
- **Cleanliness & Load**: `0` console errors, `0` warnings, `0` failed network requests across `27` requests (`[200] OK`); initial load `TTFB=104.8 ms`, `domInteractive=165.2 ms`, `domContentLoadedEventEnd=231.0 ms`, `loadEventEnd=235.5 ms`.
- **LaTeX & Citation Inspector**: On `sess_b60389dd` (ReAct), `5` `.katex` nodes rendered with `0` `.katex-error` and `0` `<em>` underscore corruptions; inline `button.citation-chip` opened real Page 4 evidence (`95% relevance`, `INTRODUCTION`).
- **Chat Streaming, Auto-Title, Refusal, Stop**: Grounded attention query transitioned `"Searching papers and verifying citations…"` (`49 ms`) -> `"Synthesizing grounded answer…"` (`3,391 ms`), TTFT `18,072 ms`, total `22,224 ms` (`22.1s`), rendered `5` `.katex` elements, auto-titled the sidebar thread, and opened Page 4 evidence; out-of-scope query refused in `2,740 ms` (`Insufficient Evidence`); mid-stream Stop (`1,429 ms`) showed neutral `Stopped` badge (`"Generation stopped before any response was received."`); temporary sessions deleted cleanly (`Threads (28)` restored).
- **Dark Mode, Layout, Documents, Evaluation, Audio & Responsive**: Verified `<html class="dark">` pill shadows and `#14141c` `<kbd>` badges, sidebar scroll clipping (`bleedsBehindFilter: false`), top-aligned hero cards (`16.8 px`), lazy-loaded `/documents` (`DocumentsPage-DvJIYgor.js`) upload/SSE (`269 ms`)/delete (`10 -> 11 -> 10`), lazy-loaded `/evaluation` (`EvaluationPage-C4wQlZiH.js`, `GET /evaluation` `70.9 ms`), Audio UI (`Whistle (16.9 MB)`, language popover, `Listen`/`Stop`), and `390x844` mobile layout (`hasHorizontalDocOverflow: false`).
