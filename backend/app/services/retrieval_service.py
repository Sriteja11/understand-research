from typing import List, Tuple
from backend.app.config import settings
from backend.app.retrieval.embedder import get_embedding_provider
from backend.app.retrieval.vector_store import get_vector_store, SearchResult
from backend.app.retrieval.reranker import get_reranker
from backend.app.observability import trace_context

class RetrievalService:
    """Retrieve and rerank relevant document chunks for user queries."""

    def __init__(self):
        self.embedder = get_embedding_provider()
        self.vector_store = get_vector_store()
        self.reranker = get_reranker()

    def retrieve(
        self,
        query: str,
        initial_top_k: int = None,
        final_top_k: int = None,
        threshold: float = None
    ) -> Tuple[List[SearchResult], bool]:
        """Retrieve evidence chunks for query.
        
        Returns tuple of (evidence_chunks, is_sufficient_evidence).
        """
        top_k = initial_top_k or settings.retrieval_top_k
        top_n = final_top_k or settings.rerank_top_k
        min_score = threshold if threshold is not None else settings.relevance_threshold

        query_clean = query.strip()
        if not query_clean:
            return [], False

        with trace_context(
            name="retrieve-context",
            as_type="retriever",
            input={
                "query": query_clean,
                "initial_top_k": top_k,
                "final_top_k": top_n,
                "relevance_threshold": min_score
            }
        ) as ret_obs:
            # 1. Embed query
            with trace_context(
                name="embed-query",
                as_type="embedding",
                model=settings.embedding_model,
                input={"text": query_clean}
            ) as embed_obs:
                query_embedding = self.embedder.embed_query(query_clean)
                embed_obs.update(output={"embedding_dimension": len(query_embedding)})

            # 2. Vector search in ChromaDB
            with trace_context(
                name="chroma-vector-search",
                as_type="span",
                input={"top_k": top_k}
            ) as search_obs:
                candidates = self.vector_store.search(
                    query_embedding=query_embedding,
                    top_k=top_k
                )
                search_obs.update(
                    output={
                        "candidates_retrieved": len(candidates),
                        "top_candidate": candidates[0].document_name if candidates else None
                    }
                )

            if not candidates:
                ret_obs.update(
                    output=[],
                    metadata={"candidates_count": 0, "is_sufficient": False}
                )
                return [], False

            # 3. Rerank candidates
            with trace_context(
                name="cross-encoder-rerank",
                as_type="span",
                model=settings.reranker_model,
                input={"candidate_count": len(candidates), "top_n": top_n}
            ) as rerank_obs:
                reranked = self.reranker.rerank(
                    query=query_clean,
                    results=candidates,
                    top_n=top_n
                )
                rerank_obs.update(
                    output={
                        "reranked_count": len(reranked),
                        "top_score": round(reranked[0].score, 4) if reranked else None
                    }
                )

            # 4. Filter against relevance threshold
            supported_evidence = [r for r in reranked if r.score >= min_score]
            is_sufficient = len(supported_evidence) > 0

            output_summary = [
                {
                    "document": r.document_name,
                    "chunk_id": r.chunk_id,
                    "page": r.page_number,
                    "score": round(r.score, 4)
                }
                for r in supported_evidence
            ]

            ret_obs.update(
                output=output_summary,
                metadata={
                    "total_candidates": len(candidates),
                    "supported_count": len(supported_evidence),
                    "is_sufficient": is_sufficient
                }
            )

            return supported_evidence, is_sufficient


_default_retrieval_service = None

def get_retrieval_service() -> RetrievalService:
    global _default_retrieval_service
    if _default_retrieval_service is None:
        _default_retrieval_service = RetrievalService()
    return _default_retrieval_service

