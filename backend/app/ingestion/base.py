import os
from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional, Sequence, Tuple
from pydantic import BaseModel, Field

DEFAULT_TEXT_ENCODINGS: Tuple[str, ...] = ("utf-8-sig", "utf-8", "cp1252", "latin-1")


class DocumentPage(BaseModel):
    page_number: int
    text: str
    metadata: Dict[str, Any] = Field(default_factory=dict)


class Chunk(BaseModel):
    document_id: str
    document_name: str
    page_number: int
    section: str
    chunk_id: str
    chunk_index: int
    text: str
    metadata: Dict[str, Any] = Field(default_factory=dict)


def validate_file(file_path: str, file_label: str = "file") -> str:
    """Validate that a file exists, is not a directory, and is non-empty."""
    if not os.path.exists(file_path):
        raise FileNotFoundError(f"File not found: {file_path}")

    if os.path.isdir(file_path):
        raise ValueError(f"Path is a directory, not a {file_label} file: {file_path}")

    if os.path.getsize(file_path) == 0:
        raise ValueError(f"Empty {file_label} file: {os.path.basename(file_path)}")

    return file_path


def read_text_file(
    file_path: str,
    file_label: str = "text",
    encodings: Sequence[str] = DEFAULT_TEXT_ENCODINGS,
) -> str:
    """Read a non-empty text file using ordered encoding fallbacks."""
    validate_file(file_path, file_label=file_label)

    content = ""
    last_error: Optional[UnicodeDecodeError] = None
    for encoding in encodings:
        try:
            with open(file_path, "r", encoding=encoding) as handle:
                content = handle.read()
            break
        except UnicodeDecodeError as err:
            last_error = err
    else:
        if last_error is not None:
            raise last_error

    if not content.strip():
        raise ValueError(
            f"{file_label.capitalize()} file contains only whitespace: {os.path.basename(file_path)}"
        )

    return content


class DocumentParser(ABC):
    @abstractmethod
    def parse(self, file_path: str) -> List[DocumentPage]:
        """Parse file into document pages with extracted text and page numbers."""
        pass
