from collections import OrderedDict
import re
import math
import threading
from abc import ABC, abstractmethod
from typing import List, Dict, Tuple
from backend.app.retrieval.vector_store import SearchResult
from backend.app.config import settings

# Lightweight domain acronym expansion for Stage-1/reranking matching only
_ACRONYM_EXPANSIONS: Dict[str, str] = {
    "llm": "large language model",
    "llms": "large language models",
    "csa": "compressed sparse attention",
    "hca": "heavily compressed attention",
    "rag": "retrieval augmented generation",
    "moe": "mixture of experts",
    "kv": "key value",
    "ffn": "feed forward network",
    "mha": "multi head attention",
    "mqa": "multi query attention",
    "gqa": "grouped query attention",
    "cot": "chain of thought",
    "rl": "reinforcement learning",
    "nlp": "natural language processing",
}

_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "can", "did", "do",
    "does", "explain", "for", "from", "how", "i", "in", "into", "is", "it",
    "me", "of", "on", "or", "please", "tell", "that", "the", "this", "to",
    "what", "when", "where", "which", "who", "why", "with", "would", "you",
}

# MS-MARCO MiniLM cross-encoder outputs log-odds shifted negative (~ -3 to -4) on academic prose
_CROSS_ENCODER_LOGIT_BIAS = 3.0


def expand_query_for_retrieval(query: str) -> str:
    """Append canonical expansions for common technical acronyms during retrieval."""
    tokens = re.findall(r"\b[a-zA-Z0-9]+\b", query.lower())
    additions: List[str] = []
    q_lower = query.lower()
    for tok in tokens:
        exp = _ACRONYM_EXPANSIONS.get(tok)
        if exp and exp not in q_lower and exp not in additions:
            additions.append(exp)
    if not additions:
        return query
    return f"{query.strip()} ({' '.join(additions)})"


def _is_reference_list_chunk(section: str, text: str) -> bool:
    """Detect dense bibliography/reference chunks so body prose takes precedence."""
    if (section or "").strip().lower() in {"references", "bibliography"}:
        return True
    if len(re.findall(r"\[\d{1,3}\]", text)) >= 4:
        return True
    if len(re.findall(r"\(\d{4}[a-z]?\)", text)) >= 5 and ("pp." in text or "arXiv" in text or "doi:" in text.lower()):
        return True
    return False


class Reranker(ABC):
    @abstractmethod
    def rerank(self, query: str, results: List[SearchResult], top_n: int = 4) -> List[SearchResult]:
        pass


class HybridReranker(Reranker):
    """Lexical-semantic hybrid reranker with calibrated cross-encoder scoring."""

    _MAX_TOKEN_CACHE_ENTRIES = 4096

    def __init__(self, model_name: str = None):
        self.model_name = model_name or settings.reranker_model
        self.cross_encoder = None
        self._token_cache: OrderedDict[Tuple[str, int], Tuple[int, Dict[str, int]]] = OrderedDict()
        self._token_cache_lock = threading.Lock()
        self._load_cross_encoder()

    def _load_cross_encoder(self):
        try:
            from sentence_transformers import CrossEncoder
            try:
                self.cross_encoder = CrossEncoder(self.model_name, local_files_only=True)
            except (OSError, TypeError):
                self.cross_encoder = CrossEncoder(self.model_name)
        except Exception:
            self.cross_encoder = None

    def _tokenize(self, text: str) -> List[str]:
        return re.findall(r"\w+", text.lower())

    def _content_tokens(self, text: str) -> List[str]:
        tokens = [t for t in self._tokenize(text) if t not in _STOPWORDS]
        return tokens or self._tokenize(text)

    @staticmethod
    def _bm25_score_from_freqs(
        query_terms: List[str],
        doc_len: int,
        term_freqs: Dict[str, int],
        avg_len: float,
    ) -> float:
        if doc_len == 0 or not query_terms:
            return 0.0
        k1 = 1.5
        b = 0.75
        score = 0.0
        for q in set(query_terms):
            if q in term_freqs:
                tf = term_freqs[q]
                numerator = tf * (k1 + 1)
                denominator = tf + k1 * (1 - b + b * (doc_len / (avg_len or 1.0)))
                score += numerator / denominator
        return score

    def _bm25_score(self, query_terms: List[str], doc_terms: List[str], avg_len: float) -> float:
        if not doc_terms or not query_terms:
            return 0.0
        term_freqs: Dict[str, int] = {}
        for t in doc_terms:
            term_freqs[t] = term_freqs.get(t, 0) + 1
        return self._bm25_score_from_freqs(query_terms, len(doc_terms), term_freqs, avg_len)

    def _get_chunk_term_stats(self, chunk: SearchResult) -> Tuple[int, Dict[str, int]]:
        cache_key = (
            chunk.chunk_id,
            hash((chunk.document_name, chunk.section, chunk.text)),
        )
        with self._token_cache_lock:
            cached = self._token_cache.get(cache_key)
            if cached is not None:
                self._token_cache.move_to_end(cache_key)
                return cached

        doc_terms = self._tokenize(f"{chunk.document_name} {chunk.section} {chunk.text}")
        term_freqs: Dict[str, int] = {}
        for t in doc_terms:
            term_freqs[t] = term_freqs.get(t, 0) + 1
        entry = (len(doc_terms), term_freqs)

        with self._token_cache_lock:
            self._token_cache[cache_key] = entry
            self._token_cache.move_to_end(cache_key)
            while len(self._token_cache) > self._MAX_TOKEN_CACHE_ENTRIES:
                self._token_cache.popitem(last=False)

        return entry

    def lexical_search(self, query: str, chunks: List[SearchResult], top_k: int = 15) -> List[SearchResult]:
        """Rank chunks using stopword-filtered BM25 over document text and headers."""
        if not chunks or not query.strip():
            return []

        expanded = expand_query_for_retrieval(query)
        query_terms = self._content_tokens(expanded)
        if not query_terms:
            return []

        doc_stats = [self._get_chunk_term_stats(c) for c in chunks]
        avg_len = sum(doc_len for doc_len, _ in doc_stats) / (len(doc_stats) or 1)

        scored: List[SearchResult] = []
        raw_scores = [
            self._bm25_score_from_freqs(query_terms, doc_len, term_freqs, avg_len)
            for doc_len, term_freqs in doc_stats
        ]
        max_bm25 = max(raw_scores) if raw_scores else 0.0
        if max_bm25 <= 0.0:
            return []

        for chunk, raw in zip(chunks, raw_scores):
            if raw <= 0.0:
                continue
            item = chunk.model_copy()
            item.score = round(raw / max_bm25, 4)
            scored.append(item)

        scored.sort(key=lambda x: x.score, reverse=True)
        return scored[:top_k]

    def rerank(self, query: str, results: List[SearchResult], top_n: int = 6) -> List[SearchResult]:
        if not results:
            return []

        expanded_query = expand_query_for_retrieval(query)

        if self.cross_encoder is not None:
            try:
                pairs_orig = [[query, r.text] for r in results]
                if expanded_query != query:
                    pairs_exp = [[expanded_query, r.text] for r in results]
                    all_scores = [float(s) for s in self.cross_encoder.predict(pairs_orig + pairs_exp)]
                    n = len(results)
                    scores = [max(s1, s2) for s1, s2 in zip(all_scores[:n], all_scores[n:])]
                else:
                    scores = [float(s) for s in self.cross_encoder.predict(pairs_orig)]

                for i, r in enumerate(results):
                    calibrated_prob = 1.0 / (1.0 + math.exp(-(scores[i] + _CROSS_ENCODER_LOGIT_BIAS)))
                    prior = min(1.0, max(0.0, float(r.score)))
                    blended = 0.90 * calibrated_prob + 0.10 * prior
                    if _is_reference_list_chunk(r.section, r.text):
                        blended *= 0.72
                    r.score = round(blended, 4)

                sorted_results = sorted(results, key=lambda x: x.score, reverse=True)
                return sorted_results[:top_n]
            except Exception:
                pass

        # Lexical-semantic fallback when cross-encoder is unavailable
        query_terms = self._content_tokens(expanded_query)
        doc_terms_list = [self._tokenize(r.text) for r in results]
        avg_len = sum(len(dt) for dt in doc_terms_list) / (len(doc_terms_list) or 1)

        bm25_scores = [self._bm25_score(query_terms, dt, avg_len) for dt in doc_terms_list]
        max_bm25 = max(bm25_scores) if bm25_scores and max(bm25_scores) > 0 else 1.0

        for i, r in enumerate(results):
            norm_bm25 = bm25_scores[i] / max_bm25
            combined = 0.60 * r.score + 0.40 * norm_bm25
            r.score = round(combined, 4)

        sorted_results = sorted(results, key=lambda x: x.score, reverse=True)
        return sorted_results[:top_n]


_default_reranker = None
_reranker_lock = threading.Lock()


def get_reranker() -> Reranker:
    global _default_reranker
    if _default_reranker is None:
        with _reranker_lock:
            if _default_reranker is None:
                _default_reranker = HybridReranker()
    return _default_reranker
