import asyncio
import json
import threading
import time
import uuid
import re
from typing import AsyncIterator, List, Dict, Any, Optional
from backend.app.config import settings
from backend.app.db.database import (
    DEFAULT_SESSION_TITLES,
    format_session_title,
    get_db_connection,
)
from backend.app.retrieval.vector_store import SearchResult
from backend.app.services.retrieval_service import get_retrieval_service
from backend.app.services.security_service import get_security_service
from backend.app.llm import get_llm_provider
from backend.app.prompts.answer import SYSTEM_PROMPT, build_rag_prompt
from backend.app.schemas.chat import Citation, EvidenceItem, ChatResponse
from backend.app.observability import (
    trace_context,
    propagate_trace_attributes,
    get_trace_id,
    flush_traces
)

CITATION_REGEX = re.compile(
    r"\[(?:Doc|Document):\s*([^,]+),\s*(?:Page|p):\s*(\d+),\s*(?:Chunk):\s*([^\]]+)\]",
    re.IGNORECASE
)

class ChatService:
    """Orchestrate retrieval, security checks, LLM generation, and SSE events."""

    def __init__(
        self,
        retrieval_service: Optional[Any] = None,
        security_service: Optional[Any] = None,
        llm_provider: Optional[Any] = None,
    ):
        self._retrieval_service = retrieval_service
        self._security_service = security_service
        self._llm_provider = llm_provider
        self._init_lock = threading.Lock()

    @property
    def retrieval_service(self):
        if self._retrieval_service is None:
            with self._init_lock:
                if self._retrieval_service is None:
                    self._retrieval_service = get_retrieval_service()
        return self._retrieval_service

    @retrieval_service.setter
    def retrieval_service(self, value):
        self._retrieval_service = value

    @property
    def security_service(self):
        if self._security_service is None:
            with self._init_lock:
                if self._security_service is None:
                    self._security_service = get_security_service()
        return self._security_service

    @security_service.setter
    def security_service(self, value):
        self._security_service = value

    @property
    def llm_provider(self):
        if self._llm_provider is None:
            with self._init_lock:
                if self._llm_provider is None:
                    self._llm_provider = get_llm_provider()
        return self._llm_provider

    @llm_provider.setter
    def llm_provider(self, value):
        self._llm_provider = value

    def get_active_model_name(self) -> str:
        """Resolve current LLM model name for Langfuse generation observation."""
        if settings.llm_provider == "gemini":
            return settings.llm_model
        elif settings.llm_provider == "ollama":
            return settings.ollama_model
        return settings.openrouter_model

    def ensure_session(self, session_id: Optional[str]) -> str:
        sid = session_id or f"sess_{uuid.uuid4().hex[:8]}"
        with get_db_connection() as conn:
            exists = conn.execute("SELECT id FROM sessions WHERE id = ?", (sid,)).fetchone()
            if not exists:
                conn.execute(
                    "INSERT INTO sessions (id, title) VALUES (?, ?)",
                    (sid, "New Research Session")
                )
        return sid

    def save_message(self, session_id: str, role: str, content: str, metadata: Optional[Dict[str, Any]] = None):
        msg_id = f"msg_{uuid.uuid4().hex[:8]}"
        meta_json = json.dumps(metadata) if metadata else None
        placeholders = ", ".join("?" for _ in DEFAULT_SESSION_TITLES)
        with get_db_connection() as conn:
            conn.execute(
                """
                INSERT INTO messages (id, session_id, role, content, metadata_json)
                VALUES (?, ?, ?, ?, ?)
                """,
                (msg_id, session_id, role, content, meta_json)
            )

            # If this is a user message and session has default title, set title to first message
            if role == "user":
                clean_title = format_session_title(content)
                conn.execute(
                    f"""
                    UPDATE sessions
                    SET title = ?, updated_at = CURRENT_TIMESTAMP
                    WHERE id = ? AND (title IN ({placeholders}) OR title IS NULL OR trim(title) = '')
                    """,
                    (clean_title, session_id, *DEFAULT_SESSION_TITLES)
                )
            else:
                conn.execute(
                    "UPDATE sessions SET updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (session_id,)
                )

    def save_turn(
        self,
        session_id: Optional[str],
        user_content: str,
        assistant_content: str,
        assistant_metadata: Optional[Dict[str, Any]] = None,
    ) -> str:
        """Atomically persist both user and assistant messages for a completed turn."""
        sid = session_id or f"sess_{uuid.uuid4().hex[:8]}"
        user_msg_id = f"msg_{uuid.uuid4().hex[:8]}"
        asst_msg_id = f"msg_{uuid.uuid4().hex[:8]}"
        meta_json = json.dumps(assistant_metadata) if assistant_metadata else None
        clean_title = format_session_title(user_content)
        placeholders = ", ".join("?" for _ in DEFAULT_SESSION_TITLES)

        with get_db_connection() as conn:
            exists = conn.execute("SELECT id FROM sessions WHERE id = ?", (sid,)).fetchone()
            if not exists:
                conn.execute(
                    "INSERT INTO sessions (id, title) VALUES (?, ?)",
                    (sid, clean_title),
                )
            else:
                conn.execute(
                    f"""
                    UPDATE sessions
                    SET title = ?, updated_at = CURRENT_TIMESTAMP
                    WHERE id = ? AND (title IN ({placeholders}) OR title IS NULL OR trim(title) = '')
                    """,
                    (clean_title, sid, *DEFAULT_SESSION_TITLES),
                )
            conn.execute(
                """
                INSERT INTO messages (id, session_id, role, content, metadata_json)
                VALUES (?, ?, 'user', ?, NULL)
                """,
                (user_msg_id, sid, user_content),
            )
            conn.execute(
                """
                INSERT INTO messages (id, session_id, role, content, metadata_json)
                VALUES (?, ?, 'assistant', ?, ?)
                """,
                (asst_msg_id, sid, assistant_content, meta_json),
            )
            conn.execute(
                "UPDATE sessions SET updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (sid,),
            )
        return sid

    def extract_citations(self, text: str, evidence: List[SearchResult]) -> List[Citation]:
        citations: List[Citation] = []
        matches = CITATION_REGEX.findall(text)
        seen = set()

        for doc_match, page_match, chunk_match in matches:
            clean_chunk = chunk_match.strip()
            key = f"{doc_match.strip()}_{page_match.strip()}_{clean_chunk}"
            if key not in seen:
                seen.add(key)
                citations.append(
                    Citation(
                        document=doc_match.strip(),
                        page=int(page_match.strip()),
                        chunk_id=clean_chunk
                    )
                )

        # If LLM didn't emit exact regex citations but answered with evidence, extract citations from used evidence
        if not citations and evidence and "insufficient evidence" not in text.lower():
            for ev in evidence[:3]:
                citations.append(
                    Citation(
                        document=ev.document_name,
                        page=ev.page_number,
                        chunk_id=ev.chunk_id
                    )
                )
        return citations

    async def chat_stream(
        self,
        query: str,
        session_id: Optional[str] = None,
        top_k: int = 10
    ) -> AsyncIterator[str]:
        """Execute RAG chat and yield SSE formatted events."""
        start_time = time.time()
        model_name = self.get_active_model_name()

        # 1. Validate query BEFORE creating a session row
        try:
            clean_query = self.security_service.validate_query(query)
        except ValueError as e:
            yield f"event: error\ndata: {json.dumps({'error': str(e)})}\n\n"
            return

        try:
            sid = session_id or f"sess_{uuid.uuid4().hex[:8]}"

            with trace_context(
                name="chat-turn",
                as_type="span",
                input={"query": clean_query}
            ) as root_trace:
                with propagate_trace_attributes(
                    session_id=sid,
                    tags=["rag", f"provider:{settings.llm_provider}", f"model:{model_name}"],
                    metadata={
                        "top_k": str(top_k),
                        "provider": settings.llm_provider,
                        "embedding_model": settings.embedding_model,
                        "session_id": sid
                    }
                ):
                    trace_id = get_trace_id()

                    # 2. Check for injection attempt in query
                    with trace_context(
                        name="security-check",
                        as_type="span",
                        input={"query": clean_query}
                    ) as sec_obs:
                        security_report = self.security_service.inspect_content(clean_query)
                        sec_obs.update(
                            output={
                                "has_injection": security_report["has_injection"],
                                "risk_score": security_report.get("risk_score", 0.0)
                            }
                        )

                    # 3. Retrieve evidence off the event loop
                    evidence_results, is_sufficient = await asyncio.to_thread(
                        self.retrieval_service.retrieve,
                        clean_query,
                        top_k,
                        settings.rerank_top_k
                    )

                    # Emit retrieval event
                    yield f"event: retrieval\ndata: {json.dumps({'query': clean_query, 'candidate_count': len(evidence_results), 'has_injection_warning': security_report['has_injection']})}\n\n"

                    # 4. Handle insufficient evidence
                    if not is_sufficient or not evidence_results:
                        refusal_text = "Insufficient evidence"
                        latency = round((time.time() - start_time) * 1000, 2)

                        await asyncio.to_thread(
                            self.save_turn,
                            sid,
                            clean_query,
                            refusal_text,
                            {"evidence": [], "citations": [], "grounded": False, "latency_ms": latency, "trace_id": trace_id}
                        )

                        yield f"event: evidence\ndata: {json.dumps({'evidence': []})}\n\n"
                        yield f"event: token\ndata: {json.dumps({'text': refusal_text})}\n\n"
                        yield f"event: complete\ndata: {json.dumps({'session_id': sid, 'trace_id': trace_id, 'answer': refusal_text, 'evidence': [], 'citations': [], 'grounded': False, 'latency_ms': latency})}\n\n"

                        root_trace.update(
                            output={"answer": refusal_text, "grounded": False, "citations_count": 0},
                            metadata={"grounded": False, "insufficient_evidence": True, "latency_ms": latency}
                        )
                        await asyncio.to_thread(flush_traces)
                        return

                    # 5. Format evidence payload
                    evidence_payload = [
                        {
                            "document": ev.document_name,
                            "chunk_id": ev.chunk_id,
                            "page": ev.page_number,
                            "section": ev.section,
                            "text": ev.text,
                            "score": ev.score
                        }
                        for ev in evidence_results
                    ]
                    yield f"event: evidence\ndata: {json.dumps({'evidence': evidence_payload})}\n\n"

                    # 6. Build RAG prompt with security boundary wrapping
                    prompt = build_rag_prompt(clean_query, evidence_results)

                    # 7. Stream LLM tokens with generation observation
                    full_tokens: List[str] = []
                    with trace_context(
                        name="generate-answer",
                        as_type="generation",
                        model=model_name,
                        model_parameters={"temperature": 0.1, "top_p": 0.9},
                        input=[
                            {"role": "system", "content": SYSTEM_PROMPT},
                            {"role": "user", "content": prompt}
                        ]
                    ) as gen_obs:
                        try:
                            async for token in self.llm_provider.stream(prompt, SYSTEM_PROMPT):
                                full_tokens.append(token)
                                yield f"event: token\ndata: {json.dumps({'text': token})}\n\n"
                        except Exception as e:
                            gen_obs.update(
                                level="ERROR",
                                status_message=str(e)
                            )
                            root_trace.update(
                                level="ERROR",
                                status_message=str(e)
                            )
                            await asyncio.to_thread(flush_traces)
                            err_msg = f"LLM generation failed: {str(e)}"
                            yield f"event: error\ndata: {json.dumps({'error': err_msg})}\n\n"
                            return

                        answer_text = "".join(full_tokens).strip()
                        if not answer_text:
                            err_msg = "LLM generation returned an empty response."
                            gen_obs.update(level="ERROR", status_message=err_msg)
                            root_trace.update(level="ERROR", status_message=err_msg)
                            await asyncio.to_thread(flush_traces)
                            yield f"event: error\ndata: {json.dumps({'error': err_msg})}\n\n"
                            return

                        approx_in_tokens = (len(SYSTEM_PROMPT) + len(prompt)) // 4
                        approx_out_tokens = len(answer_text) // 4
                        gen_obs.update(
                            output=answer_text,
                            model=model_name,
                            usage_details={
                                "input": approx_in_tokens,
                                "output": approx_out_tokens,
                                "total": approx_in_tokens + approx_out_tokens
                            }
                        )

                    latency = round((time.time() - start_time) * 1000, 2)

                    # Check if LLM itself declared insufficient evidence
                    is_grounded = True
                    if "insufficient evidence" in answer_text.lower():
                        is_grounded = False

                    # 8. Extract citations
                    with trace_context(
                        name="extract-citations",
                        as_type="span",
                        input={"answer_length": len(answer_text), "evidence_count": len(evidence_results)}
                    ) as cite_obs:
                        citations = self.extract_citations(answer_text, evidence_results) if is_grounded else []
                        citations_payload = [c.model_dump() for c in citations]
                        cite_obs.update(
                            output={
                                "citations_count": len(citations),
                                "citations": citations_payload
                            }
                        )

                    yield f"event: citation\ndata: {json.dumps({'citations': citations_payload})}\n\n"

                    # Save user + assistant messages atomically before emitting complete
                    await asyncio.to_thread(
                        self.save_turn,
                        sid,
                        clean_query,
                        answer_text,
                        {
                            "evidence": evidence_payload,
                            "citations": citations_payload,
                            "grounded": is_grounded,
                            "latency_ms": latency,
                            "trace_id": trace_id
                        }
                    )

                    # 9. Emit complete event
                    complete_payload = {
                        "session_id": sid,
                        "trace_id": trace_id,
                        "answer": answer_text,
                        "evidence": evidence_payload,
                        "citations": citations_payload,
                        "grounded": is_grounded,
                        "latency_ms": latency
                    }
                    yield f"event: complete\ndata: {json.dumps(complete_payload)}\n\n"

                    root_trace.update(
                        output={
                            "answer": answer_text,
                            "grounded": is_grounded,
                            "citations_count": len(citations),
                            "latency_ms": latency
                        },
                        metadata={
                            "grounded": is_grounded,
                            "latency_ms": latency,
                            "evidence_count": len(evidence_results)
                        }
                    )
                    await asyncio.to_thread(flush_traces)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            yield f"event: error\ndata: {json.dumps({'error': f'Chat processing error: {str(e)}'})}\n\n"

    async def execute_chat(
        self,
        query: str,
        session_id: Optional[str] = None,
        top_k: int = 10,
        persist_session: bool = True
    ) -> ChatResponse:
        """Non-streaming chat execution for programmatic evaluation."""
        start_time = time.time()
        clean_query = self.security_service.validate_query(query)
        if persist_session:
            sid = await asyncio.to_thread(self.ensure_session, session_id)
        else:
            sid = session_id or f"eval_sess_{uuid.uuid4().hex[:8]}"
        model_name = self.get_active_model_name()

        with trace_context(
            name="chat-turn",
            as_type="span",
            input={"query": clean_query}
        ) as root_trace:
            with propagate_trace_attributes(
                session_id=sid,
                tags=["rag", f"provider:{settings.llm_provider}", f"model:{model_name}"],
                metadata={
                    "top_k": str(top_k),
                    "provider": settings.llm_provider,
                    "embedding_model": settings.embedding_model,
                    "session_id": sid
                }
            ):
                trace_id = get_trace_id()

                with trace_context(
                    name="security-check",
                    as_type="span",
                    input={"query": clean_query}
                ) as sec_obs:
                    security_report = self.security_service.inspect_content(clean_query)
                    sec_obs.update(
                        output={
                            "has_injection": security_report["has_injection"],
                            "risk_score": security_report.get("risk_score", 0.0)
                        }
                    )

                evidence_results, is_sufficient = await asyncio.to_thread(
                    self.retrieval_service.retrieve,
                    clean_query,
                    top_k,
                    settings.rerank_top_k
                )

                latency = round((time.time() - start_time) * 1000, 2)

                if not is_sufficient or not evidence_results:
                    root_trace.update(
                        output={"answer": "Insufficient evidence", "grounded": False, "citations_count": 0},
                        metadata={"grounded": False, "insufficient_evidence": True, "latency_ms": latency}
                    )
                    await asyncio.to_thread(flush_traces)
                    return ChatResponse(
                        session_id=sid,
                        answer="Insufficient evidence",
                        evidence=[],
                        citations=[],
                        grounded=False,
                        latency_ms=latency,
                        trace_id=trace_id
                    )

                evidence_items = [
                    EvidenceItem(
                        document=ev.document_name,
                        chunk_id=ev.chunk_id,
                        page=ev.page_number,
                        section=ev.section,
                        text=ev.text,
                        score=ev.score
                    )
                    for ev in evidence_results
                ]

                prompt = build_rag_prompt(clean_query, evidence_results)
                with trace_context(
                    name="generate-answer",
                    as_type="generation",
                    model=model_name,
                    model_parameters={"temperature": 0.1, "top_p": 0.9},
                    input=[
                        {"role": "system", "content": SYSTEM_PROMPT},
                        {"role": "user", "content": prompt}
                    ]
                ) as gen_obs:
                    try:
                        answer_text = await self.llm_provider.generate(prompt, SYSTEM_PROMPT)
                        approx_in_tokens = (len(SYSTEM_PROMPT) + len(prompt)) // 4
                        approx_out_tokens = len(answer_text) // 4
                        gen_obs.update(
                            output=answer_text,
                            model=model_name,
                            usage_details={
                                "input": approx_in_tokens,
                                "output": approx_out_tokens,
                                "total": approx_in_tokens + approx_out_tokens
                            }
                        )
                    except Exception as e:
                        gen_obs.update(level="ERROR", status_message=str(e))
                        root_trace.update(level="ERROR", status_message=str(e))
                        await asyncio.to_thread(flush_traces)
                        raise

                total_latency = round((time.time() - start_time) * 1000, 2)

                is_grounded = True
                if "insufficient evidence" in answer_text.lower():
                    is_grounded = False

                with trace_context(
                    name="extract-citations",
                    as_type="span",
                    input={"answer_length": len(answer_text), "evidence_count": len(evidence_results)}
                ) as cite_obs:
                    citations = self.extract_citations(answer_text, evidence_results) if is_grounded else []
                    cite_obs.update(
                        output={
                            "citations_count": len(citations),
                            "citations": [c.model_dump() for c in citations]
                        }
                    )

                root_trace.update(
                    output={
                        "answer": answer_text,
                        "grounded": is_grounded,
                        "citations_count": len(citations),
                        "latency_ms": total_latency
                    },
                    metadata={
                        "grounded": is_grounded,
                        "latency_ms": total_latency,
                        "evidence_count": len(evidence_results)
                    }
                )
                await asyncio.to_thread(flush_traces)

                return ChatResponse(
                    session_id=sid,
                    answer=answer_text,
                    evidence=evidence_items,
                    citations=citations,
                    grounded=is_grounded,
                    latency_ms=total_latency,
                    trace_id=trace_id
                )


_default_chat_service = None
_chat_service_lock = threading.Lock()


def get_chat_service() -> ChatService:
    global _default_chat_service
    if _default_chat_service is None:
        with _chat_service_lock:
            if _default_chat_service is None:
                _default_chat_service = ChatService()
    return _default_chat_service

