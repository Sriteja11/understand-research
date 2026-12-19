import pytest
from backend.app.retrieval.vector_store import SearchResult
from backend.app.retrieval.reranker import HybridReranker, expand_query_for_retrieval


def test_hybrid_reranker():
    reranker = HybridReranker()
    results = [
        SearchResult(
            chunk_id="c1",
            document_id="d1",
            document_name="doc1.pdf",
            page_number=1,
            section="Section 1",
            text="The quick brown fox jumps over the lazy dog.",
            score=0.5,
        ),
        SearchResult(
            chunk_id="c2",
            document_id="d2",
            document_name="doc2.pdf",
            page_number=2,
            section="Section 2",
            text="Attention mechanisms calculate dot product similarities between query and key vectors.",
            score=0.4,
        ),
    ]

    reranked = reranker.rerank("attention mechanisms and query key vectors", results, top_n=2)
    assert len(reranked) == 2
    assert reranked[0].chunk_id == "c2"
    assert reranked[0].score > reranked[1].score


def test_expand_query_for_retrieval():
    assert "large language model" in expand_query_for_retrieval("what is an LLM").lower()
    assert "compressed sparse attention" in expand_query_for_retrieval("Tell me what is CSA?").lower()
    assert expand_query_for_retrieval("what is attention") == "what is attention"


def test_lexical_search_stopword_filtering():
    reranker = HybridReranker()
    chunks = [
        SearchResult(
            chunk_id="c_noise",
            document_id="d1",
            document_name="misc.pdf",
            page_number=1,
            section="Intro",
            text="What is it? This is a general sentence with common stopwords.",
            score=0.0,
        ),
        SearchResult(
            chunk_id="c_llm",
            document_id="d2",
            document_name="Evals.pdf",
            page_number=2,
            section="Introduction",
            text="Figure 1: Language model. A large language model takes a prompt and generates text.",
            score=0.0,
        ),
        SearchResult(
            chunk_id="c_csa",
            document_id="d3",
            document_name="Deepseek_CSA.pdf",
            page_number=7,
            section="Architecture",
            text="We design Compressed Sparse Attention (CSA) for long-context efficiency.",
            score=0.0,
        ),
    ]

    llm_hits = reranker.lexical_search("what is an LLM", chunks, top_k=2)
    assert len(llm_hits) >= 1
    assert llm_hits[0].chunk_id == "c_llm"

    csa_hits = reranker.lexical_search("Tell me what is CSA?", chunks, top_k=2)
    assert len(csa_hits) >= 1
    assert csa_hits[0].chunk_id == "c_csa"


def test_retrieval_answers_simple_queries_and_refuses_off_topic():
    from backend.app.services.retrieval_service import get_retrieval_service

    service = get_retrieval_service()
    if service.vector_store.count() == 0:
        pytest.skip("Vector store empty in isolated test environment")

    for positive_q in [
        "what is an LLM",
        "what is attention",
        "Tell me what is CSA?",
        "How is Jev different from an LLM?",
    ]:
        ev, suff = service.retrieve(positive_q)
        assert suff is True, f"Expected sufficient=True for {positive_q!r}"
        assert len(ev) > 0, f"Expected evidence chunks for {positive_q!r}"

    for negative_q in [
        "Gracias.",
        "What is the exact battery life of the Apple Vision Pro headset?",
    ]:
        ev, suff = service.retrieve(negative_q)
        assert suff is False, f"Expected sufficient=False for {negative_q!r}"
        assert len(ev) == 0


def test_reranker_batches_cross_encoder_and_caches_lexical_tokens():
    class SpyCrossEncoder:
        def __init__(self):
            self.calls = []

        def predict(self, pairs):
            self.calls.append(list(pairs))
            return [0.5 if "attention" in p[1].lower() else -4.0 for p in pairs]

    reranker = HybridReranker.__new__(HybridReranker)
    reranker.model_name = "spy"
    reranker.cross_encoder = SpyCrossEncoder()
    from collections import OrderedDict
    import threading
    reranker._token_cache = OrderedDict()
    reranker._token_cache_lock = threading.Lock()

    chunks = [
        SearchResult(
            chunk_id="c1",
            document_id="d1",
            document_name="doc1.pdf",
            page_number=1,
            section="Intro",
            text="Multi-Head Attention projects queries, keys, and values.",
            score=0.5,
        ),
        SearchResult(
            chunk_id="c2",
            document_id="d2",
            document_name="doc2.pdf",
            page_number=2,
            section="Misc",
            text="Unrelated background sentence about fruit.",
            score=0.4,
        ),
    ]

    # Query with acronym triggers expansion, yet cross_encoder.predict is called only ONCE (batched)
    reranked = reranker.rerank("what is MHA?", [c.model_copy() for c in chunks], top_n=2)
    assert len(reranker.cross_encoder.calls) == 1
    assert len(reranker.cross_encoder.calls[0]) == 4
    assert reranked[0].chunk_id == "c1"

    # Lexical search populates token cache and produces identical results on repeat calls
    first_lex = reranker.lexical_search("what is MHA?", chunks, top_k=2)
    assert len(reranker._token_cache) == 2
    second_lex = reranker.lexical_search("what is MHA?", chunks, top_k=2)
    assert [c.chunk_id for c in first_lex] == [c.chunk_id for c in second_lex]
    assert [c.score for c in first_lex] == [c.score for c in second_lex]
