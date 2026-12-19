import os
from backend.app.ingestion.base import Chunk, DocumentPage, DocumentParser
from backend.app.ingestion.cleaner import clean_pages, clean_text
from backend.app.ingestion.markdown_parser import MarkdownParser
from backend.app.ingestion.pdf_parser import PDFParser
from backend.app.ingestion.text_parser import TextParser

__all__ = [
    "Chunk",
    "DocumentPage",
    "DocumentParser",
    "MarkdownParser",
    "PDFParser",
    "TextParser",
    "clean_pages",
    "clean_text",
    "get_parser_for_file",
]


def get_parser_for_file(file_path: str) -> DocumentParser:
    ext = os.path.splitext(file_path)[1].lower()
    if ext == ".pdf":
        return PDFParser()
    elif ext == ".txt":
        return TextParser()
    elif ext == ".md":
        return MarkdownParser()
    else:
        raise ValueError(f"Unsupported file format '{ext}'. Supported formats: .pdf, .txt, .md")
