from typing import List
from backend.app.ingestion.base import DocumentPage, DocumentParser, read_text_file


class TextParser(DocumentParser):
    """Extract text from plain text files."""

    def parse(self, file_path: str) -> List[DocumentPage]:
        content = read_text_file(file_path, file_label="text")
        return [DocumentPage(page_number=1, text=content)]
