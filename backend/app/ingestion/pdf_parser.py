from collections import defaultdict
from dataclasses import dataclass
import math
import os
import re
from typing import Any, Dict, List, Optional, Set, Tuple
import pymupdf
from backend.app.ingestion.base import DocumentPage, DocumentParser, validate_file

_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_CAPTION_RE = re.compile(
    r"^(?:table|figure|fig\.?|algorithm|listing|equation|theorem|lemma|proposition|corollary)\s+\d+[:.\s]",
    re.IGNORECASE,
)
_SECTION_HEADING_RE = re.compile(
    r"^(?:\d{1,2}(?:\.\d+)*\.?|[A-Z]\.(?:\d+)*\.?|[IVXLC]+\.)\s+[A-Z]"
)


@dataclass
class _TextBlock:
    x0: float
    y0: float
    x1: float
    y1: float
    text: str


def _reconstruct_block_text(block: Dict[str, Any], page_width: float) -> str:
    """Extract readable text lines from a PyMuPDF dict block.

    Ignores rotated outer-margin stamps (e.g., vertical arXiv watermarks) and
    rejoins spans/lines sitting on the same visual horizontal baseline (such as
    split section numbers '1' + 'Introduction').
    """
    raw_lines: List[Tuple[float, float, float, float, str]] = []
    for line in block.get("lines", []):
        dx, _dy = line.get("dir", (1.0, 0.0))
        x0, y0, x1, y1 = line["bbox"]
        text = "".join(span.get("text", "") for span in line.get("spans", []))
        text = _CONTROL_CHARS_RE.sub("", text)
        if not text.strip():
            continue
        if abs(dx) < 0.5 and (x1 < page_width * 0.08 or x0 > page_width * 0.92):
            continue
        raw_lines.append((x0, y0, x1, y1, text))

    if not raw_lines:
        return ""

    raw_lines.sort(key=lambda item: ((item[1] + item[3]) / 2.0, item[0]))
    rows: List[List[Tuple[float, float, float, float, str]]] = []
    for item in raw_lines:
        item_cy = (item[1] + item[3]) / 2.0
        item_h = max(1.0, item[3] - item[1])
        placed = False
        for row in reversed(rows):
            ref = row[0]
            ref_cy = (ref[1] + ref[3]) / 2.0
            ref_h = max(1.0, ref[3] - ref[1])
            if abs(item_cy - ref_cy) <= 0.45 * min(item_h, ref_h):
                row.append(item)
                placed = True
                break
        if not placed:
            rows.append([item])

    rows.sort(key=lambda row: min(item[1] for item in row))
    lines_out: List[str] = []
    for row in rows:
        row.sort(key=lambda item: item[0])
        parts = [row[0][4].strip()]
        for prev, nxt in zip(row, row[1:]):
            nxt_raw = nxt[4]
            nxt_clean = nxt_raw.strip()
            if not nxt_clean:
                continue
            gap = nxt[0] - prev[2]
            has_internal_space = prev[4].endswith(" ") or nxt_raw.startswith(" ")
            sep = " " if (has_internal_space or gap >= 1.0) else ""
            parts.append(sep + nxt_clean)
        line_str = "".join(parts).strip()
        if line_str:
            lines_out.append(line_str)

    return "\n".join(lines_out)


def _classify_edge_block(
    block: _TextBlock,
    page_height: float,
    total_pages: int,
) -> Optional[Tuple[str, str]]:
    """Classify a block in the top or bottom margin zone as a header/footer candidate."""
    text = block.text.strip()
    if not text or len(text) > 160 or len(text.splitlines()) > 2:
        return None
    if _CAPTION_RE.match(text) or _SECTION_HEADING_RE.match(text):
        return None

    cy = (block.y0 + block.y1) / 2.0
    if text.isdigit():
        if not (cy <= page_height * 0.10 or cy >= page_height * 0.90):
            return None
        if not (1 <= int(text) <= total_pages + 20):
            return None

    if block.y1 <= page_height * 0.14 or cy <= page_height * 0.12:
        zone = "top"
    elif block.y0 >= page_height * 0.86 or cy >= page_height * 0.88:
        zone = "bottom"
    else:
        return None

    norm = re.sub(r"\s+", " ", text.lower())
    norm = re.sub(r"\d+", "#", norm)
    return zone, norm


def _strip_repeated_headers_footers(
    pages_blocks: List[Tuple[float, float, List[_TextBlock]]],
) -> List[Tuple[float, float, List[_TextBlock]]]:
    """Remove repeated cross-page running headers and footers across a multi-page PDF."""
    total_pages = len(pages_blocks)
    if total_pages < 2:
        return pages_blocks

    occurrences: Dict[Tuple[str, str], Set[int]] = defaultdict(set)
    block_keys: List[List[Optional[Tuple[str, str]]]] = []

    for page_idx, (_width, height, blocks) in enumerate(pages_blocks):
        keys_for_page: List[Optional[Tuple[str, str]]] = []
        for block in blocks:
            key = _classify_edge_block(block, height, total_pages)
            keys_for_page.append(key)
            if key is not None:
                occurrences[key].add(page_idx)
        block_keys.append(keys_for_page)

    min_pages = 2 if total_pages == 2 else max(2, math.ceil(total_pages * 0.35))
    repeated = {key for key, pages_set in occurrences.items() if len(pages_set) >= min_pages}

    if not repeated:
        return pages_blocks

    cleaned: List[Tuple[float, float, List[_TextBlock]]] = []
    for (width, height, blocks), keys_for_page in zip(pages_blocks, block_keys):
        filtered = [
            block
            for block, key in zip(blocks, keys_for_page)
            if key is None or key not in repeated
        ]
        cleaned.append((width, height, filtered))

    return cleaned


def _sort_band_natural(blocks: List[_TextBlock]) -> List[_TextBlock]:
    """Sort blocks top-to-bottom, grouping visually aligned horizontal rows left-to-right."""
    if len(blocks) <= 1:
        return list(blocks)

    ordered = sorted(blocks, key=lambda b: ((b.y0 + b.y1) / 2.0, b.x0))
    rows: List[List[_TextBlock]] = []
    for block in ordered:
        b_cy = (block.y0 + block.y1) / 2.0
        b_h = max(1.0, block.y1 - block.y0)
        placed = False
        for row in reversed(rows):
            ref = row[0]
            ref_cy = (ref.y0 + ref.y1) / 2.0
            ref_h = max(1.0, ref.y1 - ref.y0)
            if abs(b_cy - ref_cy) <= 0.45 * min(b_h, ref_h):
                row.append(block)
                placed = True
                break
        if not placed:
            rows.append([block])

    rows.sort(key=lambda row: min(b.y0 for b in row))
    result: List[_TextBlock] = []
    for row in rows:
        row.sort(key=lambda b: b.x0)
        result.extend(row)
    return result


def _find_column_split(blocks: List[_TextBlock], page_width: float) -> Optional[List[_TextBlock]]:
    """Detect a clean 2-column gutter in a band and return left-then-right ordered blocks."""
    if len(blocks) < 2:
        return None

    mid_x = page_width / 2.0
    candidates = [mid_x]
    right_edges = sorted({b.x1 for b in blocks if 0.25 * page_width <= b.x1 <= 0.70 * page_width})
    for edge in right_edges:
        right_starts = [b.x0 for b in blocks if b.x0 >= edge - 1.0]
        if right_starts:
            gutter = (edge + min(right_starts)) / 2.0
            if 0.35 * page_width <= gutter <= 0.65 * page_width:
                candidates.append(gutter)

    candidates.sort(key=lambda g: abs(g - mid_x))

    for gutter in candidates:
        left = [b for b in blocks if b.x1 <= gutter + 2.0]
        right = [b for b in blocks if b.x0 >= gutter - 2.0]
        if not left or not right or len(left) + len(right) != len(blocks):
            continue
        if {id(b) for b in left} & {id(b) for b in right}:
            continue
        if max(b.x1 for b in left) > min(b.x0 for b in right) + 2.0:
            continue

        band_height = max(b.y1 for b in blocks) - min(b.y0 for b in blocks)
        if not (len(left) >= 2 or len(right) >= 2 or band_height >= 24.0):
            continue
        if sum(len(b.text.strip()) for b in left) < 10 or sum(len(b.text.strip()) for b in right) < 10:
            continue

        return sorted(left, key=lambda b: (b.y0, b.x0)) + sorted(right, key=lambda b: (b.y0, b.x0))

    return None


def _sort_page_blocks(blocks: List[_TextBlock], page_width: float) -> List[_TextBlock]:
    """Order page blocks in layout-aware reading order, handling mixed 1-col and 2-col bands."""
    if len(blocks) <= 1:
        return list(blocks)

    mid_x = page_width / 2.0
    is_spanning: List[bool] = []

    for idx, block in enumerate(blocks):
        block_width = block.x1 - block.x0
        if block_width > 0.50 * page_width:
            is_spanning.append(True)
            continue

        if (
            block.x0 < mid_x - 2.0
            and block.x1 > mid_x + 2.0
            and (block.x0 > 0.20 * page_width or block.x1 > mid_x + 0.04 * page_width)
        ):
            has_beside = False
            b_h = max(1.0, block.y1 - block.y0)
            for jdx, other in enumerate(blocks):
                if idx == jdx:
                    continue
                o_h = max(1.0, other.y1 - other.y0)
                overlap_y = min(block.y1, other.y1) - max(block.y0, other.y0)
                if overlap_y > 0.3 * min(b_h, o_h) and (
                    other.x1 <= block.x0 + 2.0 or other.x0 >= block.x1 - 2.0
                ):
                    has_beside = True
                    break
            is_spanning.append(not has_beside)
        else:
            is_spanning.append(False)

    spanning_blocks = [b for b, sp in zip(blocks, is_spanning) if sp]
    if not spanning_blocks:
        split = _find_column_split(blocks, page_width)
        return split if split is not None else _sort_band_natural(blocks)

    intervals = sorted((b.y0, b.y1) for b in spanning_blocks)
    merged_intervals: List[List[float]] = [[intervals[0][0], intervals[0][1]]]
    for y0, y1 in intervals[1:]:
        if y0 <= merged_intervals[-1][1] + 1.0:
            merged_intervals[-1][1] = max(merged_intervals[-1][1], y1)
        else:
            merged_intervals.append([y0, y1])

    span_groups: List[List[_TextBlock]] = [[] for _ in merged_intervals]
    gap_groups: List[List[_TextBlock]] = [[] for _ in range(len(merged_intervals) + 1)]

    for block in blocks:
        b_cy = (block.y0 + block.y1) / 2.0
        b_h = max(1.0, block.y1 - block.y0)
        assigned = False
        for idx, (sy0, sy1) in enumerate(merged_intervals):
            overlap_y = min(block.y1, sy1) - max(block.y0, sy0)
            if (sy0 - 1.0 <= b_cy <= sy1 + 1.0) or overlap_y > 0.45 * b_h:
                span_groups[idx].append(block)
                assigned = True
                break
        if not assigned:
            g_idx = len(merged_intervals)
            for idx, (sy0, _sy1) in enumerate(merged_intervals):
                if b_cy < sy0:
                    g_idx = idx
                    break
            gap_groups[g_idx].append(block)

    ordered: List[_TextBlock] = []
    for idx in range(len(merged_intervals)):
        if gap_groups[idx]:
            split = _find_column_split(gap_groups[idx], page_width)
            ordered.extend(split if split is not None else _sort_band_natural(gap_groups[idx]))
        if span_groups[idx]:
            ordered.extend(_sort_band_natural(span_groups[idx]))

    if gap_groups[len(merged_intervals)]:
        tail = gap_groups[len(merged_intervals)]
        split = _find_column_split(tail, page_width)
        ordered.extend(split if split is not None else _sort_band_natural(tail))

    return ordered


def _clean_meta_field(value: Optional[str]) -> str:
    return re.sub(r"\s+", " ", _CONTROL_CHARS_RE.sub("", value or "")).strip()


def _extract_pdf_metadata(doc: pymupdf.Document) -> Dict[str, Any]:
    """Extract normalized title, author, and total_pages metadata from a PyMuPDF document."""
    raw_meta = doc.metadata or {}
    return {
        "title": _clean_meta_field(raw_meta.get("title")),
        "author": _clean_meta_field(raw_meta.get("author")),
        "total_pages": len(doc),
    }


class PDFParser(DocumentParser):
    """Extract layout-aware page-level text and metadata from PDF files."""

    def parse(self, file_path: str) -> List[DocumentPage]:
        validate_file(file_path, file_label="PDF")
        filename = os.path.basename(file_path)

        doc: Optional[pymupdf.Document] = None
        try:
            doc = pymupdf.open(file_path)
            if doc.is_encrypted:
                raise ValueError(f"PDF is encrypted: {filename}")

            if len(doc) == 0:
                raise ValueError(f"PDF contains no pages: {filename}")

            base_metadata = _extract_pdf_metadata(doc)
            raw_pages: List[Tuple[float, float, List[_TextBlock]]] = []

            for page_idx in range(len(doc)):
                page = doc[page_idx]
                page_width = float(page.rect.width)
                page_height = float(page.rect.height)
                page_dict = page.get_text("dict", flags=pymupdf.TEXTFLAGS_TEXT)

                blocks: List[_TextBlock] = []
                for blk in page_dict.get("blocks", []):
                    if blk.get("type") != 0:
                        continue
                    text = _reconstruct_block_text(blk, page_width)
                    if text:
                        x0, y0, x1, y1 = blk["bbox"]
                        blocks.append(_TextBlock(x0=x0, y0=y0, x1=x1, y1=y1, text=text))

                raw_pages.append((page_width, page_height, blocks))

            stripped_pages = _strip_repeated_headers_footers(raw_pages)

            pages: List[DocumentPage] = []
            has_extracted_text = False
            for page_idx, (page_width, _page_height, blocks) in enumerate(stripped_pages):
                sorted_blocks = _sort_page_blocks(blocks, page_width)
                page_text = "\n\n".join(b.text for b in sorted_blocks if b.text.strip())
                if page_text.strip():
                    has_extracted_text = True
                pages.append(
                    DocumentPage(
                        page_number=page_idx + 1,
                        text=page_text,
                        metadata=dict(base_metadata),
                    )
                )

            if not has_extracted_text:
                raise ValueError(f"PDF contains no extractable text: {filename}")

            return pages
        except pymupdf.FileDataError as err:
            raise ValueError(f"Corrupt or invalid PDF file: {err}") from err
        except ValueError:
            raise
        except Exception as err:
            raise ValueError(f"Failed to parse PDF {filename}: {err}") from err
        finally:
            if doc is not None:
                doc.close()
