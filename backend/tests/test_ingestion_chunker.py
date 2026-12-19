import pytest
from backend.app.ingestion import section_detector
from backend.app.ingestion.section_detector import detect_section_header
from backend.app.ingestion.chunker import chunk_document
from backend.app.ingestion.base import DocumentPage


class TestSectionDetector:
    def test_dead_pattern_removed(self):
        assert not hasattr(section_detector, "ACADEMIC_SECTION_PATTERN")

    @pytest.mark.parametrize(
        "line,expected",
        [
            ("1. Introduction", "1 Introduction"),
            ("3.2 Multi-Head Attention", "3.2 Multi-Head Attention"),
            ("3.2.1 Scaled Dot-Product Attention", "3.2.1 Scaled Dot-Product Attention"),
            ("## Methodology", "Methodology"),
            ("### 3.2 Multi-Head Attention (MHA)", "3.2 Multi-Head Attention (MHA)"),
            ("## Methodology ##", "Methodology"),
            ("I. Introduction", "I Introduction"),
            ("II. Related Work", "II Related Work"),
            ("IV. Experiments and Analysis", "IV Experiments and Analysis"),
            ("IV.A Dataset", "IV.A Dataset"),
            ("A. Setup", "A Setup"),
            ("A.1 Details", "A.1 Details"),
            ("B.1.1 BoolQ", "B.1.1 BoolQ"),
            ("Appendix A: Proofs", "Appendix A: Proofs"),
            ("Appendix B.2 Hyperparameters", "Appendix B.2 Hyperparameters"),
            ("B EXPERIMENT DETAILS", "B EXPERIMENT DETAILS"),
            ("ABSTRACT", "ABSTRACT"),
            ("INTRODUCTION", "INTRODUCTION"),
            ("CONCLUSION", "CONCLUSION"),
            ("REFERENCES", "REFERENCES"),
            ("RELATED WORK", "RELATED WORK"),
            ("ACKNOWLEDGMENTS", "ACKNOWLEDGMENTS"),
        ],
    )
    def test_valid_headers_detected(self, line, expected):
        assert detect_section_header(line) == expected

    @pytest.mark.parametrize(
        "line",
        [
            "",
            "   ",
            "This is regular sentence text that should not be a section.",
            "2024 Results show significant gains on reasoning benchmarks.",
            "2024 Results show",
            "100 Attention heads were pruned during ablation.",
            "100 Attention heads",
            "50. Experiments across tasks.",
            "0.5 Dropout rate",
            "1.0 Version Release",
            "3.5 Million parameters",
            "1. Broad coverage and recognition of incompleteness.",
            "1. Framework Component: This component resembles a",
            "2. We evaluate the model on three benchmarks",
            "1 S ←/0;",
            "1. A+A-B",
            "H. Wallach,",
            "1. What (genre):",
            "Figure 1: The Transformer - model architecture.",
            "Table 2: Evaluation summary across benchmarks.",
            "BLEU",
            "HELM",
            "IMDB",
            "PROMPT LEAKING",
            "5HIHUHQFHV",
            "A New Perspective on Attention",
            "I think this baseline performs well",
            "Appendix A provides full proofs for Theorem 1.",
            "# ----------",
        ],
    )
    def test_false_positives_rejected(self, line):
        assert detect_section_header(line) is None


class TestChunker:
    def test_initial_neutral_section_and_metadata_scalars(self):
        pages = [
            DocumentPage(
                page_number=1,
                text=(
                    "Title of the paper before any formal section header.\n\n"
                    "1. Introduction\n\n"
                    "Transformers rely entirely on self-attention mechanisms."
                ),
            )
        ]
        chunks = chunk_document("doc_1", "paper.pdf", pages, chunk_size_words=50, chunk_overlap_words=10)
        assert len(chunks) == 2
        assert chunks[0].section == "General"
        assert chunks[1].section == "1 Introduction"

        for idx, chunk in enumerate(chunks):
            assert chunk.chunk_index == idx
            assert chunk.page_number == chunk.metadata["page_start"]
            assert chunk.metadata["word_count"] == len(chunk.text.split())
            assert chunk.metadata["char_count"] == len(chunk.text)
            for key in (
                "document_id", "document_name", "page_number",
                "page_start", "page_end", "section",
                "chunk_id", "chunk_index", "word_count", "char_count",
            ):
                assert key in chunk.metadata
            for val in chunk.metadata.values():
                assert isinstance(val, (str, int, float, bool))

    def test_zero_cross_section_overlap_leakage(self):
        sec1_sentences = [f"Intro sentence number {i} discusses unique_tail_token_{i}." for i in range(12)]
        sec2_sentences = [f"Method sentence number {i} explains new architecture." for i in range(10)]
        pages = [
            DocumentPage(
                page_number=1,
                text="1. Introduction\n\n" + " ".join(sec1_sentences) + "\n\n2. Methods\n\n" + " ".join(sec2_sentences),
            )
        ]
        chunks = chunk_document("doc_2", "sec.pdf", pages, chunk_size_words=30, chunk_overlap_words=10)
        sec1_chunks = [c for c in chunks if c.section == "1 Introduction"]
        sec2_chunks = [c for c in chunks if c.section == "2 Methods"]

        assert len(sec1_chunks) >= 2
        assert len(sec2_chunks) >= 2
        for c in sec2_chunks:
            assert "unique_tail_token" not in c.text
            assert "Intro sentence" not in c.text

    def test_cross_page_continuity_and_page_span_metadata(self):
        pages = [
            DocumentPage(
                page_number=1,
                text="1. Introduction\n\nThe encoder processes input tokens using self-attention and",
            ),
            DocumentPage(
                page_number=2,
                text="produces contextual embeddings across layers. Second sentence finishes on page two.",
            ),
            DocumentPage(
                page_number=3,
                text="Third paragraph continues the same section on page three.",
            ),
        ]
        chunks = chunk_document("doc_3", "multi.pdf", pages, chunk_size_words=100, chunk_overlap_words=15)
        assert len(chunks) == 1
        chunk = chunks[0]
        assert chunk.section == "1 Introduction"
        assert chunk.page_number == 1
        assert chunk.metadata["page_start"] == 1
        assert chunk.metadata["page_end"] == 3
        assert "self-attention and produces contextual embeddings across layers." in chunk.text

    def test_cross_page_multi_chunk_page_ranges(self):
        p1_text = "1. Background\n\n" + " ".join(f"Page one sentence {i} has seven words." for i in range(5))
        p2_text = " ".join(f"Page two sentence {i} has seven words." for i in range(5))
        pages = [DocumentPage(page_number=1, text=p1_text), DocumentPage(page_number=2, text=p2_text)]

        chunks = chunk_document("doc_4", "span.pdf", pages, chunk_size_words=45, chunk_overlap_words=10)
        assert len(chunks) >= 2
        assert chunks[0].page_number == 1
        assert chunks[0].metadata["page_start"] == 1
        assert chunks[-1].metadata["page_end"] == 2
        assert any(c.metadata["page_end"] > c.metadata["page_start"] for c in chunks)

    def test_sentence_boundary_splitting_and_sentence_aligned_overlap(self):
        sentences = [
            "First sentence describes e.g. Adam optimization in Fig. 1 cleanly.",
            "Second sentence cites Vaswani et al. in the context of scaling.",
            "Third sentence introduces multi-head attention across subspaces.",
            "Fourth sentence evaluates BLEU scores on translation benchmarks.",
            "Fifth sentence summarizes empirical findings across layers.",
        ]
        pages = [DocumentPage(page_number=1, text="1. Methods\n\n" + " ".join(sentences))]

        chunks = chunk_document("doc_5", "sent.pdf", pages, chunk_size_words=24, chunk_overlap_words=10)
        assert len(chunks) >= 2

        for c in chunks:
            assert c.metadata["word_count"] <= 24
            assert c.text.endswith(".")
            # Must not split inside abbreviations like "e.g.", "Fig.", or "et al."
            assert not c.text.endswith("e.g.")
            assert not c.text.endswith("Fig.")
            assert not c.text.endswith("et al.")

        # Overlap between consecutive chunks should consist of complete sentences
        assert sentences[1] in chunks[0].text and sentences[1] in chunks[1].text

    def test_oversized_single_sentence_falls_back_to_word_splitting(self):
        long_sentence = " ".join(f"token{i}" for i in range(35)) + "."
        pages = [DocumentPage(page_number=1, text="1. Details\n\n" + long_sentence)]

        chunks = chunk_document("doc_6", "long.pdf", pages, chunk_size_words=12, chunk_overlap_words=3)
        assert len(chunks) >= 3
        for c in chunks[:-1]:
            assert c.metadata["word_count"] == 12
        # Verify overlap between adjacent word-split chunks
        words0 = chunks[0].text.split()
        words1 = chunks[1].text.split()
        assert words0[-3:] == words1[:3]
        assert "token34." in chunks[-1].text

    def test_single_newline_headers_and_split_prefix_headers(self):
        pages = [
            DocumentPage(
                page_number=1,
                text=(
                    "Opening paragraph under initial header.\n"
                    "2. Methodology\n"
                    "Method paragraph separated by single newline.\n"
                    "3.2.1\n"
                    "Scaled Dot-Product Attention\n"
                    "Attention formula description here."
                ),
            )
        ]
        chunks = chunk_document("doc_7", "lines.md", pages, chunk_size_words=100, chunk_overlap_words=10)
        assert [c.section for c in chunks] == [
            "General",
            "2 Methodology",
            "3.2.1 Scaled Dot-Product Attention",
        ]

    def test_code_fences_ignore_hash_comments_and_fake_headers(self):
        md_text = (
            "## Implementation\n\n"
            "Here is the code snippet:\n\n"
            "```python\n"
            "# This is a python comment\n"
            "# 1. Fake Numbered Heading\n"
            "ABSTRACT\n"
            "for i in range(3):\n"
            "    pass\n"
            "```\n\n"
            "Inline ```code``` should not start a fence.\n\n"
            "~~~markdown\n"
            "```bash\n"
            "# Nested fence comment\n"
            "```\n"
            "~~~\n\n"
            "Closing explanation in Implementation."
        )
        pages = [DocumentPage(page_number=1, text=md_text)]
        chunks = chunk_document("doc_8", "code.md", pages, chunk_size_words=200, chunk_overlap_words=20)
        assert len(chunks) == 1
        assert chunks[0].section == "Implementation"
        assert "# This is a python comment" in chunks[0].text
        assert "# Nested fence comment" in chunks[0].text

    def test_tiny_trailing_fragment_merged_within_same_section_and_not_dropped(self):
        # Case A: trailing fragment <= 30 chars after a full chunk in the same section merges into predecessor
        body_sentences = [f"Sentence {i} explains model design clearly." for i in range(6)]
        pages_a = [
            DocumentPage(page_number=1, text="1. Intro\n\n" + " ".join(body_sentences)),
            DocumentPage(page_number=2, text="See Fig. 1."),  # 11 chars <= 30
        ]
        chunks_a = chunk_document("doc_9a", "merge.pdf", pages_a, chunk_size_words=20, chunk_overlap_words=5)
        assert len(chunks_a) >= 1
        assert "See Fig. 1." in chunks_a[-1].text
        assert chunks_a[-1].metadata["page_end"] == 2
        assert chunks_a[-1].metadata["word_count"] == len(chunks_a[-1].text.split())
        assert chunks_a[-1].metadata["char_count"] == len(chunks_a[-1].text)
        assert all(len(c.text) > 30 for c in chunks_a)

        # Case B: tiny standalone section (<= 30 chars) with no same-section predecessor is preserved, not dropped
        pages_b = [
            DocumentPage(
                page_number=1,
                text="1. Intro\n\n" + " ".join(body_sentences) + "\n\n2. Notes\n\nShort note.",
            )
        ]
        chunks_b = chunk_document("doc_9b", "short_sec.pdf", pages_b, chunk_size_words=25, chunk_overlap_words=5)
        notes_chunks = [c for c in chunks_b if c.section == "2 Notes"]
        assert len(notes_chunks) == 1
        assert notes_chunks[0].text == "Short note."
        # Never merged back into previous section
        assert "Short note." not in chunks_b[-2].text

    def test_empty_and_whitespace_pages_return_empty_list(self):
        pages = [
            DocumentPage(page_number=1, text="   \n\n  "),
            DocumentPage(page_number=2, text="Page 2 of 5"),
        ]
        assert chunk_document("doc_empty", "empty.pdf", pages) == []
