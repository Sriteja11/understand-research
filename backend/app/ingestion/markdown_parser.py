import datetime
import re
from typing import Any, Dict, List, Tuple
import yaml
from backend.app.ingestion.base import DocumentPage, DocumentParser, read_text_file

_FRONTMATTER_RE = re.compile(
    r"\A---[ \t]*\r?\n(?:(.*?)\r?\n)?(?:---|\.\.\.)[ \t]*(?:\r?\n|\Z)",
    re.DOTALL,
)


def _normalize_metadata_value(value: Any) -> Any:
    """Convert YAML-loaded values into JSON/Chroma-friendly primitives where needed."""
    if isinstance(value, (datetime.date, datetime.datetime)):
        return value.isoformat()
    if isinstance(value, list):
        return [_normalize_metadata_value(item) for item in value]
    if isinstance(value, dict):
        return {str(k): _normalize_metadata_value(v) for k, v in value.items() if v is not None}
    return value


def _extract_frontmatter(content: str) -> Tuple[Dict[str, Any], str]:
    """Parse optional YAML frontmatter at the top of a Markdown document."""
    match = _FRONTMATTER_RE.match(content)
    if not match:
        return {}, content

    raw_yaml = match.group(1) or ""
    if not raw_yaml.strip():
        return {}, content[match.end():].lstrip("\r\n")

    try:
        parsed = yaml.safe_load(raw_yaml)
    except yaml.YAMLError:
        return {}, content

    if not isinstance(parsed, dict):
        return {}, content

    metadata = {
        str(k): _normalize_metadata_value(v)
        for k, v in parsed.items()
        if v is not None
    }
    body = content[match.end():].lstrip("\r\n")
    return metadata, body


class MarkdownParser(DocumentParser):
    """Extract text and optional YAML frontmatter metadata from Markdown files."""

    def parse(self, file_path: str) -> List[DocumentPage]:
        content = read_text_file(file_path, file_label="markdown")
        metadata, body = _extract_frontmatter(content)
        return [DocumentPage(page_number=1, text=body, metadata=metadata)]
