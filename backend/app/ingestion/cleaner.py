from collections import defaultdict
import math
import re
from typing import Dict, List, Sequence, Set, Tuple
import unicodedata
from backend.app.ingestion.base import DocumentPage

_ZERO_WIDTH_RE = re.compile(r"[\u200b\u200c\u200d\u2060\ufeff]")
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_HYPHEN_BREAK_RE = re.compile(
    r"(?<=[^\W\d_])[-\u00ad][ \t]*(?:\r?\n|\r)[ \t]*(?=[^\W\d_])"
)
_EXPLICIT_PAGE_RANGE_RE = re.compile(r"(?i)\bpage\s+\d+\s*(?:of|/)\s*\d+\b")
_STANDALONE_PAGE_MARKER_RE = re.compile(
    r"(?im)^[ \t]*(?:page[ \t]+\d+(?:[ \t]*(?:of|/)[ \t]*\d+)?|\[\s*page\s+\d+\s*\]|[-–—][ \t]*\d+[ \t]*[-–—])[ \t]*$"
)

_MARKDOWN_HEADING_RE = re.compile(r"^#{1,6}\s+\S")
_ROMAN_HEADING_RE = re.compile(r"^[IVXLC]+\.\s+[A-Z][A-Za-z0-9\s,&:'\-/+]{1,70}$")
_APPENDIX_HEADING_RE = re.compile(r"^Appendix\s+[A-Z0-9]+(?:[.:]\s+.+)?$", re.IGNORECASE)
_SUBSECTION_HEADING_RE = re.compile(
    r"^(?:\d{1,2}\.\d+(?:\.\d+)*|[A-Z]\.\d+(?:\.\d+)*)\.?\s+[A-Z][A-Za-z0-9\s,&:'\-/+]{1,75}$"
)
_TOP_SECTION_HEADING_RE = re.compile(
    r"^(?:([1-9]\d?)|([A-Z]))\.?\s+([A-Z][A-Za-z0-9\s,&:'\-/+]{1,70})$"
)
_ALL_CAPS_HEADING_RE = re.compile(
    r"^(?:(?:[0-9]{1,2}(?:\.[0-9]+)*|[A-Z](?:\.[0-9]+)*)\.?\s+)?[A-Z][A-Z0-9\s,&:'\-/+]{2,60}$"
)
_SPLIT_SECTION_NUM_RE = re.compile(
    r"^(?:"
    r"[1-9]\d?(?:\.\d+)*\.?"
    r"|[A-Z](?:\.\d+)+\.?"
    r"|[A-Z]\."
    r"|(?:XX|XIX|XVIII|XVII|XVI|XV|XIV|XIII|XII|XI|X|IX|VIII|VII|VI|V|IV|III|II|I)\.?"
    r")$"
)
_CODE_FENCE_RE = re.compile(r"^(`{3,}|~{3,})(.*)$")
_BULLET_LINE_RE = re.compile(r"^(?:[•◦▪▫‣⁃∙●○■□❖➢➤]|[-*+])\s+\S")
_NUMBERED_LIST_RE = re.compile(
    r"^(?:(?:\d{1,3}|[A-Za-z])[.)]\s+|\((?:\d{1,3}|[A-Za-z])\)\s+)\S"
)
_STRUCTURAL_LINE_RE = re.compile(
    r"^(?:>.*|\|.*\|.*|([-*_])\1{2,}|={3,})$"
)
_CAPTION_RE = re.compile(
    r"^(?:table|figure|fig\.?|algorithm|listing|equation|theorem|lemma|proposition|corollary)\s+\d+[:.\s]",
    re.IGNORECASE,
)

_STANDARD_SECTIONS = {
    "abstract",
    "introduction",
    "background",
    "related work",
    "preliminaries",
    "methodology",
    "methods",
    "method",
    "model architecture",
    "architecture",
    "approach",
    "experimental setup",
    "experiments",
    "evaluation",
    "results",
    "discussion",
    "limitations",
    "conclusion",
    "conclusions",
    "future work",
    "acknowledgments",
    "acknowledgements",
    "references",
    "bibliography",
    "appendix",
}

_LOWERCASE_TITLE_STOPWORDS = {
    "a", "an", "and", "as", "at", "by", "for", "from",
    "in", "into", "of", "on", "or", "the", "to", "via", "with",
}


def _looks_like_title_phrase(title: str) -> bool:
    """Heuristic distinguishing short section titles from wrapped prose or list items."""
    if not title or title.endswith((".", "?", "!", ",", ";")):
        return False
    words = title.split()
    if len(words) > 8:
        return False
    if title.lower().rstrip(":") in _STANDARD_SECTIONS:
        return True
    for idx, word in enumerate(words):
        clean_w = word.strip("():,\"'")
        if not clean_w:
            continue
        if idx > 0 and clean_w.lower() in _LOWERCASE_TITLE_STOPWORDS:
            continue
        if clean_w[0].islower():
            return False
    return True


def _is_heading_line(line: str) -> bool:
    """Return True if a single stripped line appears to be a section/document heading."""
    s = line.strip()
    if not s or len(s) > 90:
        return False
    if _MARKDOWN_HEADING_RE.match(s):
        return True
    if s.lower().rstrip(".:") in _STANDARD_SECTIONS:
        return True
    if _APPENDIX_HEADING_RE.match(s) and not s.endswith((".", "?", "!", ",", ";")):
        return True
    if _ROMAN_HEADING_RE.match(s) and not s.endswith((".", "?", "!", ",", ";")):
        return True
    if _SUBSECTION_HEADING_RE.match(s) and not s.endswith((".", "?", "!", ",", ";")):
        return True

    if _ALL_CAPS_HEADING_RE.match(s) and not any(ch.islower() for ch in s):
        alpha_count = sum(1 for ch in s if ch.isalpha())
        if alpha_count >= 3 and not s.endswith((".", "?", "!", ",", ";")):
            has_prefix = bool(re.match(r"^(?:[0-9]+(?:\.[0-9]+)*|[A-Z](?:\.[0-9]+)*)\.?\s+", s))
            if has_prefix or " " in s or s.lower() in _STANDARD_SECTIONS:
                return True

    top_match = _TOP_SECTION_HEADING_RE.match(s)
    if top_match:
        title = top_match.group(3).strip()
        if _looks_like_title_phrase(title):
            return True

    return False


def _is_list_item_line(line: str) -> bool:
    """Return True if a line begins a bullet or numbered list item."""
    s = line.strip()
    return bool(_BULLET_LINE_RE.match(s) or _NUMBERED_LIST_RE.match(s))


def _is_structural_line(line: str) -> bool:
    """Return True for Markdown blockquotes, tables, rules, or fence lines."""
    s = line.strip()
    return bool(_STRUCTURAL_LINE_RE.match(s))


def _looks_like_heading_continuation(prefix: str, title: str) -> bool:
    """Return True if a line following a standalone section prefix looks like a section title."""
    s = title.strip()
    if not s or len(s) > 80 or _CODE_FENCE_RE.match(s):
        return False
    if s.endswith((".", "?", "!", ",", ";")):
        return False
    is_all_caps = (
        not any(ch.islower() for ch in s)
        and sum(1 for ch in s if ch.isalpha()) >= 3
        and len(s.split()) <= 8
    )
    if prefix == "I":
        return is_all_caps or s.lower().rstrip(":") in _STANDARD_SECTIONS
    return is_all_caps or (s[0].isupper() and _looks_like_title_phrase(s))


def _unwrap_structured_lines(text: str) -> str:
    """Unwrap soft mid-paragraph line breaks while preserving structure."""
    raw_lines = text.split("\n")
    out: List[str] = []
    in_code_block = False
    fence_char = ""
    fence_len = 0

    for idx, raw_line in enumerate(raw_lines):
        stripped = raw_line.strip()
        if in_code_block:
            out.append(raw_line.rstrip())
            if len(stripped) >= fence_len and set(stripped) == {fence_char}:
                in_code_block = False
                fence_char = ""
                fence_len = 0
            continue

        fence_match = _CODE_FENCE_RE.match(stripped)
        if fence_match:
            seq, info = fence_match.group(1), fence_match.group(2)
            if not (seq[0] == "`" and "`" in info):
                in_code_block = True
                fence_char = seq[0]
                fence_len = len(seq)
                out.append(raw_line.rstrip())
                continue

        if not stripped:
            if out and out[-1] != "":
                out.append("")
            continue

        curr = re.sub(r"[ \t]+", " ", stripped)

        if not out or out[-1] == "":
            out.append(curr)
            continue

        prev = out[-1]

        # Join standalone section prefixes (e.g., "1", "3.2.1", "B.1.1", "II.") with following title
        if _SPLIT_SECTION_NUM_RE.match(prev) and _looks_like_heading_continuation(prev, curr):
            out[-1] = f"{prev} {curr}"
            continue

        # Keep a standalone section prefix on its own line when followed by a heading title
        if _SPLIT_SECTION_NUM_RE.match(curr):
            next_non_empty = ""
            for lookahead in raw_lines[idx + 1:]:
                cand = re.sub(r"[ \t]+", " ", lookahead.strip())
                if cand:
                    next_non_empty = cand
                    break
            if next_non_empty and _looks_like_heading_continuation(curr, next_non_empty):
                out.append(curr)
                continue

        if (
            _is_heading_line(curr)
            or (_is_heading_line(prev) and not (curr[0].islower() and _is_list_item_line(prev)))
            or _is_list_item_line(curr)
            or _is_structural_line(curr)
            or _is_structural_line(prev)
        ):
            out.append(curr)
        else:
            out[-1] = f"{prev} {curr}"

    while out and out[0] == "":
        out.pop(0)
    while out and out[-1] == "":
        out.pop()

    return "\n".join(out)


def clean_text(text: str) -> str:
    """Clean extracted document text.

    Normalizes Unicode (NFKC), strips null/control and zero-width characters,
    joins hyphenated words broken across lines (including CRLF and soft hyphens),
    removes explicit page markers safely, and unwraps soft mid-paragraph wraps
    while preserving paragraph boundaries, headings, and list items.
    """
    if not text:
        return ""

    # Normalize unicode to canonical composition (resolves ligatures like fi/fl, NBSP, etc.)
    text = unicodedata.normalize("NFKC", text)

    # Strip zero-width characters and non-printable control characters before hyphen joining
    text = _ZERO_WIDTH_RE.sub("", text)
    text = _CONTROL_CHARS_RE.sub("", text)

    # Join hyphenated words broken across lines BEFORE line-ending normalization
    text = _HYPHEN_BREAK_RE.sub("", text)
    text = text.replace("\u00ad", "")

    # Normalize line endings
    text = text.replace("\r\n", "\n").replace("\r", "\n")

    # Safely remove explicit page markers without touching legitimate standalone numbers
    text = _EXPLICIT_PAGE_RANGE_RE.sub("", text)
    text = _STANDALONE_PAGE_MARKER_RE.sub("", text)

    # Trim trailing spaces per line and normalize whitespace-only lines
    text = re.sub(r"[ \t]+$", "", text, flags=re.MULTILINE)
    text = re.sub(r"\n{3,}", "\n\n", text)

    return _unwrap_structured_lines(text).strip()


def _normalize_edge_candidate(line: str, total_pages: int) -> str | None:
    """Build a normalized repetition key for a short top/bottom edge line."""
    s = re.sub(r"\s+", " ", line.strip())
    if not s or len(s) > 160:
        return None
    if _CAPTION_RE.match(s) or _is_heading_line(s):
        return None
    if s.isdigit():
        if not (1 <= int(s) <= total_pages + 20):
            return None
    norm = re.sub(r"\d+", "#", s.lower())
    return norm


def strip_repeated_headers_footers(
    page_texts: Sequence[str],
    edge_lines: int = 2,
    min_ratio: float = 0.35,
) -> List[str]:
    """Strip repeated top/bottom running headers and footers across multi-page text."""
    total_pages = len(page_texts)
    if total_pages < 2:
        return list(page_texts)

    per_page_lines: List[List[str]] = [text.replace("\r\n", "\n").replace("\r", "\n").split("\n") for text in page_texts]
    occurrences: Dict[Tuple[str, str], Set[int]] = defaultdict(set)
    candidate_slots: Dict[int, List[Tuple[int, str, str]]] = defaultdict(list)

    for page_idx, lines in enumerate(per_page_lines):
        non_empty_indices = [idx for idx, line in enumerate(lines) if line.strip()]
        if not non_empty_indices:
            continue

        top_indices = non_empty_indices[:edge_lines]
        bottom_indices = [idx for idx in non_empty_indices[-edge_lines:] if idx not in top_indices]

        for line_idx in top_indices:
            norm = _normalize_edge_candidate(lines[line_idx], total_pages)
            if norm is not None:
                key = ("top", norm)
                occurrences[key].add(page_idx)
                candidate_slots[page_idx].append((line_idx, "top", norm))

        for line_idx in bottom_indices:
            norm = _normalize_edge_candidate(lines[line_idx], total_pages)
            if norm is not None:
                key = ("bottom", norm)
                occurrences[key].add(page_idx)
                candidate_slots[page_idx].append((line_idx, "bottom", norm))

    min_pages = 2 if total_pages == 2 else max(2, math.ceil(total_pages * min_ratio))
    repeated = {key for key, pages_set in occurrences.items() if len(pages_set) >= min_pages}

    if not repeated:
        return list(page_texts)

    cleaned_pages: List[str] = []
    for page_idx, lines in enumerate(per_page_lines):
        drop_indices = {
            line_idx
            for line_idx, zone, norm in candidate_slots.get(page_idx, ())
            if (zone, norm) in repeated
        }
        kept = [line for idx, line in enumerate(lines) if idx not in drop_indices]
        cleaned_pages.append("\n".join(kept))

    return cleaned_pages


def clean_pages(
    pages: Sequence[DocumentPage],
    strip_headers_footers: bool = True,
) -> List[DocumentPage]:
    """Clean a sequence of DocumentPage objects, optionally stripping repeated edge lines."""
    if not pages:
        return []

    raw_texts = [page.text for page in pages]
    if strip_headers_footers and len(raw_texts) >= 2:
        raw_texts = strip_repeated_headers_footers(raw_texts)

    return [
        DocumentPage(
            page_number=page.page_number,
            text=clean_text(text),
            metadata=dict(page.metadata),
        )
        for page, text in zip(pages, raw_texts)
    ]
