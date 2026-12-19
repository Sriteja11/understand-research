import threading
from typing import List, Tuple, Dict
from backend.app.config import settings
from backend.app.retrieval.embedder import get_embedding_provider
from backend.app.retrieval.vector_store import get_vector_store, SearchResult
from backend.app.retrieval.reranker import get_reranker, expand_query_for_retrieval
from backend.app.observability import trace_context

_RRF_K = 60
_MAX_CANDIDATES_PER_DOC = 5


class RetrievalService:
    """Retrieve and rerank relevant document chunks using hybrid dense + lexical search."""

    def __init__(self):
        self.embedder = get_embedding_provider()
        self.vector_store = get_vector_store()
        self.reranker = get_reranker()

    def _fuse_candidates(
        self,
        ranked_lists: List[List[SearchResult]],
        pool_size: int
    ) -> List[SearchResult]:
        """Combine dense and lexical candidate lists via Reciprocal Rank Fusion with doc diversity."""
        rrf_scores: Dict[str, float] = {}
        best_prior: Dict[str, float] = {}
        chunk_map: Dict[str, SearchResult] = {}

        for ranked in ranked_lists:
            for rank, item in enumerate(ranked):
                cid = item.chunk_id
                rrf_scores[cid] = rrf_scores.get(cid, 0.0) + (1.0 / (_RRF_K + rank + 1))
                best_prior[cid] = max(best_prior.get(cid, 0.0), float(item.score))
                if cid not in chunk_map:
                    chunk_map[cid] = item.model_copy()

        if not chunk_map:
            return []

        max_rrf = max(rrf_scores.values()) or 1.0
        ordered_ids = sorted(
            chunk_map.keys(),
            key=lambda cid: (rrf_scores[cid], best_prior[cid]),
            reverse=True
        )

        # Enforce soft per-document diversity cap first so long PDFs cannot crowd out shorter ones
        selected: List[SearchResult] = []
        overflow: List[SearchResult] = []
        per_doc_counts: Dict[str, int] = {}

        for cid in ordered_ids:
            item = chunk_map[cid]
            rrf_norm = rrf_scores[cid] / max_rrf
            # Keep Stage-1 prior conservative (true similarity/coverage weighted, not saturated 1.0)
            item.score = round(min(1.0, max(best_prior[cid], 0.35 * rrf_norm)), 4)
            doc_key = item.document_name or item.document_id

            if per_doc_counts.get(doc_key, 0) < _MAX_CANDIDATES_PER_DOC:
                selected.append(item)
                per_doc_counts[doc_key] = per_doc_counts.get(doc_key, 0) + 1
            else:
                overflow.append(item)

        combined = selected + overflow
        return combined[:pool_size]

    def retrieve(
        self,
        query: str,
        initial_top_k: int = None,
        final_top_k: int = None,
        threshold: float = None
    ) -> Tuple[List[SearchResult], bool]:
        """Retrieve evidence chunks for query using hybrid Stage-1 and cross-encoder Stage-2.

        Returns tuple of (evidence_chunks, is_sufficient_evidence).
        """
        top_k = initial_top_k or settings.retrieval_top_k
        top_n = final_top_k or settings.rerank_top_k
        min_score = threshold if threshold is not None else settings.relevance_threshold

        query_clean = query.strip()
        if not query_clean:
            return [], False

        expanded_query = expand_query_for_retrieval(query_clean)
        stage1_k = max(top_k * 2, 20)
        rerank_pool_size = max(top_k * 2, 24)

        with trace_context(
            name="retrieve-context",
            as_type="retriever",
            input={
                "query": query_clean,
                "expanded_query": expanded_query if expanded_query != query_clean else None,
                "initial_top_k": top_k,
                "final_top_k": top_n,
                "relevance_threshold": min_score
            }
        ) as ret_obs:
            # 1. Embed query (and expanded phrasing when acronyms appear)
            with trace_context(
                name="embed-query",
                as_type="embedding",
                model=settings.embedding_model,
                input={"text": query_clean}
            ) as embed_obs:
                if expanded_query != query_clean and hasattr(self.embedder, "embed_documents"):
                    pair_embeddings = self.embedder.embed_documents([query_clean, expanded_query])
                    if len(pair_embeddings) == 2:
                        query_embedding, expanded_embedding = pair_embeddings
                    else:
                        query_embedding = self.embedder.embed_query(query_clean)
                        expanded_embedding = self.embedder.embed_query(expanded_query)
                else:
                    query_embedding = self.embedder.embed_query(query_clean)
                    expanded_embedding = (
                        self.embedder.embed_query(expanded_query)
                        if expanded_query != query_clean
                        else None
                    )
                embed_obs.update(output={"embedding_dimension": len(query_embedding)})

            # 2. Hybrid Stage 1: Dense Vector Search + Lexical BM25 Search
            with trace_context(
                name="chroma-vector-search",
                as_type="span",
                input={"stage1_k": stage1_k}
            ) as search_obs:
                dense_candidates = self.vector_store.search(
                    query_embedding=query_embedding,
                    top_k=stage1_k
                )
                ranked_lists = [dense_candidates]

                if expanded_embedding is not None:
                    ranked_lists.append(
                        self.vector_store.search(
                            query_embedding=expanded_embedding,
                            top_k=stage1_k
                        )
                    )

                if hasattr(self.reranker, "lexical_search"):
                    corpus_chunks = self.vector_store.get_all_chunks()
                    if corpus_chunks:
                        lex_candidates = self.reranker.lexical_search(
                            expanded_query,
                            corpus_chunks,
                            top_k=stage1_k
                        )
                        if lex_candidates:
                            # Weight BM25 prior conservatively so single keyword overlap on off-topic queries cannot inflate Stage-2
                            for lc in lex_candidates:
                                lc.score = round(lc.score * 0.4, 4)
                            ranked_lists.append(lex_candidates)

                candidates = self._fuse_candidates(ranked_lists, pool_size=rerank_pool_size)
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

            # 3. Rerank fused candidates with calibrated CrossEncoder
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
_retrieval_lock = threading.Lock()


def get_retrieval_service() -> RetrievalService:
    global _default_retrieval_service
    if _default_retrieval_service is None:
        with _retrieval_lock:
            if _default_retrieval_service is None:
                _default_retrieval_service = RetrievalService()
    return _default_retrieval_service
