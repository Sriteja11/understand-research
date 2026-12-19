from pathlib import Path
import pymupdf
import pytest

from backend.app.ingestion import (
    Chunk,
    DocumentPage,
    DocumentParser,
    MarkdownParser,
    PDFParser,
    TextParser,
    clean_pages,
    clean_text,
    get_parser_for_file,
)
from backend.app.ingestion.base import read_text_file, validate_file
from backend.app.ingestion.cleaner import strip_repeated_headers_footers


def _build_pdf(path: Path, build_fn) -> Path:
    doc = pymupdf.open()
    try:
        build_fn(doc)
        doc.save(str(path))
    finally:
        doc.close()
    return path


# ---------------------------------------------------------------------------
# PDFParser tests
# ---------------------------------------------------------------------------


def test_pdf_parser_metadata_and_lifecycle_cleanup(tmp_path, monkeypatch):
    pdf_path = _build_pdf(
        tmp_path / "meta.pdf",
        lambda doc: (
            doc.set_metadata({"title": "  Attention   Survey  ", "author": "Alice & Bob"}),
            doc.new_page(width=612, height=792).insert_text((72, 100), "Page one body text."),
            doc.new_page(width=612, height=792).insert_text((72, 100), "Page two body text."),
        ),
    )

    close_calls = 0
    real_open = pymupdf.open

    def tracked_open(*args, **kwargs):
        doc = real_open(*args, **kwargs)
        orig_close = doc.close

        def wrapped_close():
            nonlocal close_calls
            close_calls += 1
            return orig_close()

        monkeypatch.setattr(doc, "close", wrapped_close)
        return doc

    monkeypatch.setattr(pymupdf, "open", tracked_open)

    parser = PDFParser()
    pages = parser.parse(str(pdf_path))

    assert close_calls == 1
    assert len(pages) == 2
    assert pages[0].page_number == 1
    assert pages[1].page_number == 2
    for page in pages:
        assert page.metadata["title"] == "Attention Survey"
        assert page.metadata["author"] == "Alice & Bob"
        assert page.metadata["total_pages"] == 2


def test_pdf_parser_closes_doc_on_error(tmp_path, monkeypatch):
    # Blank page PDF raises ValueError ("no extractable text") after opening doc
    blank_pdf = _build_pdf(
        tmp_path / "blank.pdf",
        lambda doc: doc.new_page(width=612, height=792),
    )

    close_calls = 0
    real_open = pymupdf.open

    def tracked_open(*args, **kwargs):
        doc = real_open(*args, **kwargs)
        orig_close = doc.close

        def wrapped_close():
            nonlocal close_calls
            close_calls += 1
            return orig_close()

        monkeypatch.setattr(doc, "close", wrapped_close)
        return doc

    monkeypatch.setattr(pymupdf, "open", tracked_open)

    with pytest.raises(ValueError, match="PDF contains no extractable text"):
        PDFParser().parse(str(blank_pdf))

    assert close_calls == 1
    # Verify handle is released and file can be deleted cleanly (important on Windows)
    blank_pdf.unlink()
    assert not blank_pdf.exists()


def test_pdf_parser_two_column_reading_order(tmp_path):
    def build_two_col(doc: pymupdf.Document):
        page = doc.new_page(width=612, height=792)
        # Full-width title & author spanning across center
        page.insert_textbox(
            pymupdf.Rect(72, 60, 540, 100),
            "Unified Survey of Two-Column Academic Layout Parsing",
            fontsize=14,
        )
        # Left column blocks
        page.insert_textbox(
            pymupdf.Rect(54, 130, 290, 260),
            "1. Introduction\nLeft column paragraph one explains the motivation in detail.",
            fontsize=10,
        )
        page.insert_textbox(
            pymupdf.Rect(54, 280, 290, 410),
            "Left column paragraph two continues the left column discussion.",
            fontsize=10,
        )
        # Right column blocks at the exact same y coordinates as left column
        page.insert_textbox(
            pymupdf.Rect(322, 130, 558, 260),
            "2. Methodology\nRight column paragraph one describes our model architecture.",
            fontsize=10,
        )
        page.insert_textbox(
            pymupdf.Rect(322, 280, 558, 410),
            "Right column paragraph two presents experimental details.",
            fontsize=10,
        )

    pdf_path = _build_pdf(tmp_path / "two_col.pdf", build_two_col)
    pages = PDFParser().parse(str(pdf_path))
    assert len(pages) == 1
    text = clean_text(pages[0].text)

    positions = [
        text.index("Unified Survey"),
        text.index("1. Introduction"),
        text.index("Left column paragraph one"),
        text.index("Left column paragraph two"),
        text.index("2. Methodology"),
        text.index("Right column paragraph one"),
        text.index("Right column paragraph two"),
    ]
    assert positions == sorted(positions), f"Reading order scrambled: {text}"


def test_pdf_parser_mixed_spanning_and_two_column_bands(tmp_path):
    def build_mixed(doc: pymupdf.Document):
        page = doc.new_page(width=612, height=792)
        # Top 2-column region
        page.insert_textbox(
            pymupdf.Rect(54, 60, 290, 160),
            "Top-left column text comes first before top-right.",
            fontsize=10,
        )
        page.insert_textbox(
            pymupdf.Rect(54, 170, 290, 240),
            "Top-left second block stays in left column.",
            fontsize=10,
        )
        page.insert_textbox(
            pymupdf.Rect(322, 60, 558, 160),
            "Top-right column text comes after top-left.",
            fontsize=10,
        )
        page.insert_textbox(
            pymupdf.Rect(322, 170, 558, 240),
            "Top-right second block follows top-right first.",
            fontsize=10,
        )
        # Full-width table banner in the middle
        page.insert_textbox(
            pymupdf.Rect(54, 270, 558, 330),
            "Table 1: Full-width summary table spanning both columns across the middle.",
            fontsize=10,
        )
        # Bottom 2-column region
        page.insert_textbox(
            pymupdf.Rect(54, 360, 290, 480),
            "Bottom-left paragraph follows Table 1.",
            fontsize=10,
        )
        page.insert_textbox(
            pymupdf.Rect(322, 360, 558, 480),
            "Bottom-right paragraph follows bottom-left.",
            fontsize=10,
        )

    pdf_path = _build_pdf(tmp_path / "mixed.pdf", build_mixed)
    text = clean_text(PDFParser().parse(str(pdf_path))[0].text)

    markers = [
        "Top-left column text",
        "Top-left second block",
        "Top-right column text",
        "Top-right second block",
        "Table 1: Full-width summary",
        "Bottom-left paragraph",
        "Bottom-right paragraph",
    ]
    indices = [text.index(m) for m in markers]
    assert indices == sorted(indices), f"Unexpected mixed-layout order: {text}"


def test_pdf_parser_strips_repeated_headers_footers_preserves_headings_captions(tmp_path):
    def build_multipage(doc: pymupdf.Document):
        for page_num in range(1, 5):
            page = doc.new_page(width=612, height=792)
            # Repeated top header
            page.insert_text((72, 32), "Published at Conference on Testing 2025", fontsize=9)
            # Genuine section heading & caption in upper area on distinct pages
            if page_num == 1:
                page.insert_text((72, 80), "1", fontsize=12)
                page.insert_text((92, 80), "Introduction", fontsize=12)
            elif page_num == 2:
                page.insert_text((72, 80), "Table 1: Accuracy comparison", fontsize=10)
            elif page_num == 3:
                page.insert_text((72, 80), "Table 2: Latency comparison", fontsize=10)
            else:
                page.insert_text((72, 80), "2", fontsize=12)
                page.insert_text((92, 80), "Conclusion", fontsize=12)

            # Body text with legitimate numbers
            page.insert_textbox(
                pymupdf.Rect(72, 140, 540, 300),
                f"Body paragraph for section on page {page_num} reporting value 512 and 2048.",
                fontsize=10,
            )
            # Repeated bottom footer + standalone page number
            page.insert_text((72, 745), f"ACME Research Technical Report | Page {page_num} of 4", fontsize=8)
            page.insert_text((302, 765), str(page_num), fontsize=9)

    pdf_path = _build_pdf(tmp_path / "headers_footers.pdf", build_multipage)
    pages = PDFParser().parse(str(pdf_path))
    assert len(pages) == 4

    for idx, page in enumerate(pages, start=1):
        assert "Published at Conference on Testing 2025" not in page.text
        assert "ACME Research Technical Report" not in page.text
        assert f"reporting value 512 and 2048." in page.text
        # Standalone bottom page number should be stripped
        lines = [line.strip() for line in page.text.splitlines()]
        assert str(idx) not in lines

    assert "1 Introduction" in pages[0].text
    assert "Table 1: Accuracy comparison" in pages[1].text
    assert "Table 2: Latency comparison" in pages[2].text
    assert "2 Conclusion" in pages[3].text


def test_pdf_parser_drops_vertical_arxiv_margin_stamp(tmp_path):
    def build_arxiv(doc: pymupdf.Document):
        page = doc.new_page(width=612, height=792)
        # Vertical margin watermark rotated 90 degrees on the far left edge
        page.insert_text((20, 500), "arXiv:2401.12345v1 [cs.CL] 1 Jan 2024", rotate=90, fontsize=9)
        page.insert_text((108, 120), "Main paper content starts cleanly here.", fontsize=11)

    pdf_path = _build_pdf(tmp_path / "arxiv.pdf", build_arxiv)
    pages = PDFParser().parse(str(pdf_path))
    assert "arXiv:2401.12345v1" not in pages[0].text
    assert "Main paper content starts cleanly here." in pages[0].text


def test_pdf_parser_error_cases(tmp_path):
    parser = PDFParser()

    with pytest.raises(FileNotFoundError):
        parser.parse(str(tmp_path / "missing.pdf"))

    empty_pdf = tmp_path / "empty.pdf"
    empty_pdf.write_bytes(b"")
    with pytest.raises(ValueError, match="Empty PDF file"):
        parser.parse(str(empty_pdf))

    corrupt_pdf = tmp_path / "corrupt.pdf"
    corrupt_pdf.write_bytes(b"%PDF-1.4\nnot valid pdf objects %%EOF")
    with pytest.raises(ValueError, match="Corrupt or invalid PDF file"):
        parser.parse(str(corrupt_pdf))

    # Encrypted PDF
    encrypted_pdf = tmp_path / "encrypted.pdf"
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 100), "Secret text")
    doc.save(
        str(encrypted_pdf),
        encryption=pymupdf.PDF_ENCRYPT_AES_256,
        owner_pw="owner-secret",
        user_pw="user-secret",
    )
    doc.close()

    with pytest.raises(ValueError, match="PDF is encrypted"):
        parser.parse(str(encrypted_pdf))


# ---------------------------------------------------------------------------
# Cleaner tests
# ---------------------------------------------------------------------------


def test_clean_text_hyphenation_crlf_soft_hyphen_and_zero_width():
    raw = (
        "Trans-\r\n  former archi-\ntectures use self\u00ad\r\nattention and "
        "in\u200b-\r\n  context learning with co\u00adoperation.\n"
        "Ligatures like \ufb01ndings and \ufb02ow normalize cleanly, while 2-\n3 stays intact."
    )
    cleaned = clean_text(raw)
    assert "Transformer" in cleaned
    assert "architectures" in cleaned
    assert "selfattention" in cleaned
    assert "incontext" in cleaned
    assert "cooperation." in cleaned
    assert "findings and flow" in cleaned
    assert "\u00ad" not in cleaned
    assert "\u200b" not in cleaned
    assert "23" not in cleaned


def test_clean_text_preserves_structure_and_unwraps_soft_wraps():
    raw = (
        "## 1. Introduction\r\n"
        "This first paragraph wraps\r\n"
        "across multiple lines smoothly.\r\n"
        "\r\n"
        "A.1 Experimental Setup\n"
        "Second paragraph mentions 2024 Results show\n"
        "steady gains with 100 Attention heads\n"
        "on all benchmarks.\n"
        "\n"
        "- First bullet point wraps\n"
        "  onto a continuation line.\n"
        "- Second bullet point.\n"
        "1. First numbered step\n"
        "with continuation text.\n"
        "2. Install Dependencies\n"
        "for clean builds.\n"
        "3. Final step.\n"
        "\n"
        "```python\n"
        "def f():\n"
        "    return 1\n"
        "```"
    )
    cleaned = clean_text(raw)

    assert "## 1. Introduction\nThis first paragraph wraps across multiple lines smoothly." in cleaned
    assert "A.1 Experimental Setup\nSecond paragraph mentions 2024 Results show steady gains with 100 Attention heads on all benchmarks." in cleaned
    assert "- First bullet point wraps onto a continuation line.\n- Second bullet point." in cleaned
    assert "1. First numbered step with continuation text.\n2. Install Dependencies for clean builds.\n3. Final step." in cleaned
    assert "```python\ndef f():\n    return 1\n```" in cleaned


def test_clean_text_split_section_prefix_and_nested_code_fences():
    raw = (
        "Opening paragraph under initial header.\n"
        "2. Methodology\n"
        "Method paragraph separated by single newline.\n"
        "3.2.1\n"
        "Scaled Dot-Product Attention\n"
        "Attention formula description here.\n"
        "1\n"
        "INTRODUCTION\n"
        "Intro prose continues.\n"
        "Inline ```code``` span wraps\n"
        "across lines normally.\n"
        "~~~markdown\n"
        "```bash\n"
        "echo   preserved\n"
        "```\n"
        "~~~\n"
        "Final paragraph wraps\n"
        "after nested fence."
    )
    cleaned = clean_text(raw)
    assert "Method paragraph separated by single newline.\n3.2.1 Scaled Dot-Product Attention\nAttention formula description here." in cleaned
    assert "1 INTRODUCTION\nIntro prose continues." in cleaned
    assert "Inline ```code``` span wraps across lines normally." in cleaned
    assert "~~~markdown\n```bash\necho   preserved\n```\n~~~" in cleaned
    assert "Final paragraph wraps after nested fence." in cleaned


def test_clean_text_safe_page_marker_cleanup_preserves_table_numbers():
    raw = (
        "Table 3 values:\n"
        "512\n"
        "2048\n"
        "6\n"
        "See page 3 of the appendix for details.\n"
        "Page 3\n"
        "[Page 4]\n"
        "- 5 -\n"
        "Footer Page 2 of 12"
    )
    cleaned = clean_text(raw)
    assert "512" in cleaned
    assert "2048" in cleaned
    assert "6" in cleaned
    assert "See page 3 of the appendix for details." in cleaned
    assert "Page 2 of 12" not in cleaned
    assert "[Page 4]" not in cleaned
    assert "- 5 -" not in cleaned
    assert "\nPage 3\n" not in f"\n{cleaned}\n"


def test_clean_pages_and_strip_repeated_headers_footers():
    pages = [
        DocumentPage(
            page_number=1,
            text="Running Header - Vol 1\n1. Introduction\nFirst page body.\nPage 1",
            metadata={"total_pages": 3},
        ),
        DocumentPage(
            page_number=2,
            text="Running Header - Vol 2\nTable 1: Scores\nSecond page body 512.\nPage 2",
            metadata={"total_pages": 3},
        ),
        DocumentPage(
            page_number=3,
            text="Running Header - Vol 3\nTable 2: Latency\nThird page body.\nPage 3",
            metadata={"total_pages": 3},
        ),
    ]
    cleaned = clean_pages(pages)
    assert len(cleaned) == 3
    for page in cleaned:
        assert "Running Header" not in page.text
        assert f"Page {page.page_number}" not in page.text
        assert page.metadata == {"total_pages": 3}

    assert "1. Introduction" in cleaned[0].text
    assert "Table 1: Scores" in cleaned[1].text
    assert "512" in cleaned[1].text
    assert "Table 2: Latency" in cleaned[2].text

    raw_stripped = strip_repeated_headers_footers([p.text for p in pages])
    assert all("Running Header" not in t for t in raw_stripped)


# ---------------------------------------------------------------------------
# Base helpers, TextParser, MarkdownParser, __init__ tests
# ---------------------------------------------------------------------------


def test_text_parser_encoding_fallbacks(tmp_path):
    parser = TextParser()

    # UTF-8 with BOM should not leave \ufeff in extracted text
    bom_file = tmp_path / "bom.txt"
    bom_file.write_bytes("\ufeffClean UTF-8 BOM text.".encode("utf-8"))
    bom_pages = parser.parse(str(bom_file))
    assert not bom_pages[0].text.startswith("\ufeff")
    assert bom_pages[0].text == "Clean UTF-8 BOM text."

    # cp1252 smart quotes / em-dash / euro must be decoded via cp1252 BEFORE latin-1
    cp1252_file = tmp_path / "win1252.txt"
    cp1252_file.write_bytes("“Smart” – €100".encode("cp1252"))
    cp_pages = parser.parse(str(cp1252_file))
    assert "“Smart” – €100" == cp_pages[0].text

    # Bytes invalid in UTF-8 and undefined in cp1252 (0x81) must fall back to latin-1
    latin1_file = tmp_path / "latin1_only.txt"
    latin1_file.write_bytes(b"Caf\xe9 \x81 fallback")
    latin_pages = parser.parse(str(latin1_file))
    assert "Café" in latin_pages[0].text


def test_markdown_parser_yaml_frontmatter_and_thematic_break(tmp_path):
    parser = MarkdownParser()

    md_with_fm = tmp_path / "paper_notes.md"
    md_with_fm.write_text(
        "---\r\n"
        "title: Retrieval Augmented Generation\r\n"
        "author: Lewis et al.\r\n"
        "year: 2020\r\n"
        "date: 2020-05-22\r\n"
        "tags:\r\n"
        "  - rag\r\n"
        "  - nlp\r\n"
        "---\r\n"
        "\r\n"
        "# Overview\r\n"
        "Body content stays intact.\r\n",
        encoding="utf-8",
    )
    pages = parser.parse(str(md_with_fm))
    assert len(pages) == 1
    assert pages[0].metadata == {
        "title": "Retrieval Augmented Generation",
        "author": "Lewis et al.",
        "year": 2020,
        "date": "2020-05-22",
        "tags": ["rag", "nlp"],
    }
    assert pages[0].text.startswith("# Overview")
    assert "Retrieval Augmented Generation" not in pages[0].text
    assert "Body content stays intact." in pages[0].text

    # Non-YAML content between thematic rules should NOT be stripped
    md_hr = tmp_path / "hr.md"
    md_hr.write_text("---\nJust a thematic heading\n---\n\n# Body\nKeep everything.", encoding="utf-8")
    hr_pages = parser.parse(str(md_hr))
    assert hr_pages[0].metadata == {}
    assert "Just a thematic heading" in hr_pages[0].text
    assert "# Body" in hr_pages[0].text

    # Empty frontmatter
    md_empty_fm = tmp_path / "empty_fm.md"
    md_empty_fm.write_text("---\n---\n# Section\nText here.", encoding="utf-8")
    empty_fm_pages = parser.parse(str(md_empty_fm))
    assert empty_fm_pages[0].metadata == {}
    assert empty_fm_pages[0].text.startswith("# Section")


def test_shared_validation_and_registry_exports(tmp_path):
    assert issubclass(PDFParser, DocumentParser)
    assert issubclass(TextParser, DocumentParser)
    assert issubclass(MarkdownParser, DocumentParser)
    assert Chunk is not None

    with pytest.raises(FileNotFoundError):
        validate_file(str(tmp_path / "nope.txt"), file_label="text")

    ws_txt = tmp_path / "ws.txt"
    ws_txt.write_bytes(b"\xef\xbb\xbf   \n\t ")
    with pytest.raises(ValueError, match="Text file contains only whitespace"):
        read_text_file(str(ws_txt), file_label="text")

    empty_md = tmp_path / "empty.md"
    empty_md.write_text("", encoding="utf-8")
    with pytest.raises(ValueError, match="Empty markdown file"):
        MarkdownParser().parse(str(empty_md))

    ws_md = tmp_path / "ws.md"
    ws_md.write_text("   \n ", encoding="utf-8")
    with pytest.raises(ValueError, match="Markdown file contains only whitespace"):
        MarkdownParser().parse(str(ws_md))

    assert isinstance(get_parser_for_file("PAPER.PDF"), PDFParser)
    assert isinstance(get_parser_for_file("notes.TXT"), TextParser)
    assert isinstance(get_parser_for_file("readme.Md"), MarkdownParser)
    with pytest.raises(ValueError, match="Unsupported file format"):
        get_parser_for_file("slides.pptx")
