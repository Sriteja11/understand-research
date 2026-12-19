import re
from dataclasses import dataclass
from typing import List, Optional, Tuple
from backend.app.ingestion.base import DocumentPage, Chunk
from backend.app.ingestion.cleaner import clean_text
from backend.app.ingestion.section_detector import detect_section_header

_DEFAULT_SECTION = "General"
_MIN_STANDALONE_FRAGMENT_CHARS = 30

_CODE_FENCE_RE = re.compile(r"^(`{3,}|~{3,})(.*)$")
_LIST_ITEM_RE = re.compile(r"^(?:[-*+\u2022]|\d{1,2}[.)])\s+")

_STANDALONE_PREFIX_RE = re.compile(
    r"^(?:"
    r"\d{1,2}(?:\.\d{1,2})*\.?"
    r"|[A-Z](?:\.\d{1,2})+\.?"
    r"|[A-Z]\."
    r"|(?:XX|XIX|XVIII|XVII|XVI|XV|XIV|XIII|XII|XI|X|IX|VIII|VII|VI|V|IV|III|II|I)\."
    r"|(?:XX|XIX|XVIII|XVII|XVI|XV|XIV|XIII|XII|XI|IX|VIII|VII|VI|IV|III|II)"
    r")$"
)

_SENTENCE_BOUNDARY_RE = re.compile(r"([.!?]+[\"'”’\)\]]*)(\s+)")
_SINGLE_INITIAL_RE = re.compile(r"(?:^|[\s(\[\"'])([A-Z])\.$")

_ABBREVIATIONS = {
    "e.g.", "i.e.", "et al.", "al.", "fig.", "figs.", "eq.", "eqs.",
    "sec.", "secs.", "tab.", "ref.", "refs.", "vs.", "dr.", "prof.",
    "mr.", "mrs.", "ms.", "jr.", "sr.", "st.", "inc.", "ltd.", "corp.",
    "no.", "vol.", "pp.", "p.", "approx.", "cf.", "resp.", "est.",
}


@dataclass
class _Unit:
    text: str
    words: List[str]
    word_pages: List[int]
    para_break_before: bool = False
    join_with_newline: bool = False
    is_code: bool = False

    @property
    def word_count(self) -> int:
        return len(self.words)


def _ends_with_terminal_punct(text: str) -> bool:
    stripped = text.rstrip()
    if not stripped:
        return True
    if not re.search(r"(?:[.!?:;]|[.!?][\"'”’\)\]])$", stripped):
        return False
    if stripped.endswith("."):
        tokens = stripped.split()
        last_token = tokens[-1].lstrip("([\"'“‘").lower() if tokens else ""
        if last_token in _ABBREVIATIONS or re.search(r"\bet\s+al\.$", stripped, re.IGNORECASE):
            return False
    return True


def _split_sentences(text: str) -> List[str]:
    """Split a paragraph into sentences while respecting abbreviations and citations."""
    stripped = text.strip()
    if not stripped:
        return []

    sentences: List[str] = []
    start_idx = 0

    for match in _SENTENCE_BOUNDARY_RE.finditer(stripped):
        punct = match.group(1)
        ws_start = match.start(2)
        next_start = match.end(2)

        if next_start >= len(stripped):
            continue

        next_char = stripped[next_start]
        if next_char.islower():
            continue

        if punct == ".":
            before_punct = stripped[start_idx : match.start(1) + 1]
            tokens = before_punct.split()
            last_token = tokens[-1].lstrip("([\"'“‘") if tokens else ""
            lower_token = last_token.lower()

            if lower_token in _ABBREVIATIONS:
                continue
            if re.search(r"\bet\s+al\.$", before_punct, re.IGNORECASE):
                continue
            if _SINGLE_INITIAL_RE.search(last_token):
                continue

        segment = stripped[start_idx:ws_start].strip()
        if segment:
            sentences.append(segment)
        start_idx = next_start

    tail = stripped[start_idx:].strip()
    if tail:
        sentences.append(tail)

    return sentences


def _render_units(units: List[_Unit]) -> str:
    if not units:
        return ""
    parts = [units[0].text]
    for unit in units[1:]:
        if unit.para_break_before:
            parts.append("\n\n" + unit.text)
        elif unit.join_with_newline:
            parts.append("\n" + unit.text)
        else:
            parts.append(" " + unit.text)
    return "".join(parts)


def _flush_paragraph(
    para_pieces: List[Tuple[str, int]],
    para_break_before: bool,
    join_with_newline: bool,
    target_units: List[_Unit],
) -> None:
    """Convert accumulated paragraph lines into sentence units with per-word page numbers."""
    if not para_pieces:
        return

    word_page_pairs: List[Tuple[str, int]] = []
    for piece_text, page_num in para_pieces:
        for w in piece_text.split():
            word_page_pairs.append((w, page_num))

    if not word_page_pairs:
        para_pieces.clear()
        return

    joined_para = " ".join(w for w, _ in word_page_pairs)
    sentences = _split_sentences(joined_para)

    offset = 0
    for idx, sent in enumerate(sentences):
        sent_words = sent.split()
        count = len(sent_words)
        sent_pages = [p for _, p in word_page_pairs[offset : offset + count]]
        offset += count
        target_units.append(
            _Unit(
                text=sent,
                words=sent_words,
                word_pages=sent_pages,
                para_break_before=(idx == 0 and para_break_before),
                join_with_newline=(idx == 0 and not para_break_before and join_with_newline),
                is_code=False,
            )
        )

    para_pieces.clear()


def _flush_code_block(
    code_lines: List[Tuple[str, int]],
    chunk_size_words: int,
    target_units: List[_Unit],
) -> None:
    """Convert a fenced code block into one or more newline-preserving units."""
    if not code_lines:
        return

    # Trim leading/trailing completely empty lines inside if needed while preserving block
    lines_with_words = [(ln, pg, ln.split()) for ln, pg in code_lines]
    all_words: List[str] = []
    all_pages: List[int] = []
    for _, pg, words in lines_with_words:
        all_words.extend(words)
        all_pages.extend([pg] * len(words))

    if not all_words:
        code_lines.clear()
        return

    code_text = "\n".join(ln for ln, _ in code_lines).strip()
    if len(all_words) <= chunk_size_words:
        target_units.append(
            _Unit(
                text=code_text,
                words=all_words,
                word_pages=all_pages,
                para_break_before=True,
                is_code=True,
            )
        )
    else:
        # Split oversized code blocks along line boundaries so lines stay intact
        for idx, (ln, pg, words) in enumerate(lines_with_words):
            if not words:
                continue
            target_units.append(
                _Unit(
                    text=ln,
                    words=words,
                    word_pages=[pg] * len(words),
                    para_break_before=(idx == 0),
                    join_with_newline=(idx > 0),
                    is_code=True,
                )
            )

    code_lines.clear()


def _extract_sections(
    pages: List[DocumentPage],
    chunk_size_words: int,
) -> List[Tuple[str, List[_Unit]]]:
    """Parse cleaned pages line-by-line into ordered (section, units) groups."""
    sections: List[Tuple[str, List[_Unit]]] = []
    current_section = _DEFAULT_SECTION
    current_units: List[_Unit] = []

    para_pieces: List[Tuple[str, int]] = []
    next_para_break = False
    next_join_newline = False

    in_code_fence = False
    fence_char = ""
    fence_len = 0
    code_lines: List[Tuple[str, int]] = []

    def close_current_paragraph(para_break: bool = True, newline_join: bool = False) -> None:
        nonlocal next_para_break, next_join_newline
        if para_pieces:
            _flush_paragraph(para_pieces, next_para_break, next_join_newline, current_units)
            next_para_break = para_break
            next_join_newline = newline_join
        else:
            if para_break:
                next_para_break = True
                next_join_newline = False
            elif newline_join:
                next_join_newline = True

    def switch_section(new_section: str) -> None:
        nonlocal current_section, current_units, next_para_break, next_join_newline
        close_current_paragraph()
        if code_lines:
            _flush_code_block(code_lines, chunk_size_words, current_units)
        if current_units:
            sections.append((current_section, current_units))
            current_units = []
        current_section = new_section
        next_para_break = False
        next_join_newline = False

    for page in pages:
        cleaned_text = clean_text(page.text)
        if not cleaned_text:
            continue

        lines = cleaned_text.splitlines()
        page_num = int(page.page_number)
        first_nonempty_on_page = True

        i = 0
        while i < len(lines):
            raw_line = lines[i]
            stripped = raw_line.strip()

            if in_code_fence:
                code_lines.append((raw_line.rstrip(), page_num))
                if len(stripped) >= fence_len and set(stripped) == {fence_char}:
                    _flush_code_block(code_lines, chunk_size_words, current_units)
                    in_code_fence = False
                    fence_char = ""
                    fence_len = 0
                    next_para_break = True
                    next_join_newline = False
                i += 1
                continue

            if not stripped:
                close_current_paragraph(para_break=True)
                i += 1
                continue

            # Check fenced code block opener (ignore inline backticks like ```foo```)
            fence_match = _CODE_FENCE_RE.match(stripped)
            if fence_match:
                seq, info = fence_match.group(1), fence_match.group(2)
                if not (seq[0] == "`" and "`" in info):
                    close_current_paragraph(para_break=True)
                    in_code_fence = True
                    fence_char = seq[0]
                    fence_len = len(seq)
                    code_lines = [(raw_line.rstrip(), page_num)]
                    first_nonempty_on_page = False
                    i += 1
                    continue

            # Detect section header on current line or combined standalone prefix + next line
            detected = detect_section_header(stripped)
            if detected is not None:
                switch_section(detected)
                first_nonempty_on_page = False
                i += 1
                continue

            if _STANDALONE_PREFIX_RE.match(stripped) and i + 1 < len(lines):
                next_stripped = lines[i + 1].strip()
                if next_stripped and not _CODE_FENCE_RE.match(next_stripped):
                    combined = f"{stripped} {next_stripped}"
                    detected_combined = detect_section_header(combined)
                    if detected_combined is not None:
                        switch_section(detected_combined)
                        first_nonempty_on_page = False
                        i += 2
                        continue

            is_list_item = bool(_LIST_ITEM_RE.match(stripped))

            if first_nonempty_on_page and para_pieces:
                # Page boundary in the same section: keep mid-sentence prose continuous
                prev_text = para_pieces[-1][0]
                if is_list_item or _ends_with_terminal_punct(prev_text):
                    close_current_paragraph(para_break=True)
            elif is_list_item and para_pieces:
                close_current_paragraph(para_break=False, newline_join=True)

            first_nonempty_on_page = False
            para_pieces.append((stripped, page_num))
            i += 1

    close_current_paragraph()
    if code_lines:
        _flush_code_block(code_lines, chunk_size_words, current_units)
    if current_units:
        sections.append((current_section, current_units))

    return sections


def _make_chunk(
    document_id: str,
    document_name: str,
    section: str,
    chunk_index: int,
    text: str,
    page_start: int,
    page_end: int,
) -> Chunk:
    chunk_id = f"{document_id}_p{page_start}_c{chunk_index:03d}"
    word_count = len(text.split())
    char_count = len(text)
    return Chunk(
        document_id=document_id,
        document_name=document_name,
        page_number=page_start,
        section=section,
        chunk_id=chunk_id,
        chunk_index=chunk_index,
        text=text,
        metadata={
            "document_id": document_id,
            "document_name": document_name,
            "page_number": page_start,
            "page_start": page_start,
            "page_end": page_end,
            "section": section,
            "chunk_id": chunk_id,
            "chunk_index": chunk_index,
            "word_count": word_count,
            "char_count": char_count,
        },
    )


def _merge_into_last_chunk(
    chunks: List[Chunk],
    new_units: List[_Unit],
    join_same_sentence: bool = False,
) -> None:
    """Append trailing units into the immediately preceding chunk in the same section."""
    last = chunks[-1]
    addition = _render_units(new_units)
    if not addition:
        return

    if join_same_sentence:
        sep = " "
    elif new_units[0].para_break_before:
        sep = "\n\n"
    elif new_units[0].join_with_newline:
        sep = "\n"
    else:
        sep = " "

    merged_text = last.text + sep + addition
    new_page_end = max(int(last.metadata.get("page_end", last.page_number)), new_units[-1].word_pages[-1])

    last.text = merged_text
    last.metadata["page_end"] = new_page_end
    last.metadata["word_count"] = len(merged_text.split())
    last.metadata["char_count"] = len(merged_text)


def _extract_new_tail_units(
    buf: List[_Unit],
    overlap_prefix_count: int,
    overlap_word_skip: int,
) -> Tuple[List[_Unit], bool]:
    """Return the non-overlapping units in buf relative to the preceding emitted chunk."""
    if overlap_prefix_count > 0:
        return buf[overlap_prefix_count:], False

    if overlap_word_skip > 0 and buf:
        first = buf[0]
        rem_words = first.words[overlap_word_skip:]
        rem_pages = first.word_pages[overlap_word_skip:]
        tail_units: List[_Unit] = []
        if rem_words:
            tail_units.append(
                _Unit(
                    text=" ".join(rem_words),
                    words=rem_words,
                    word_pages=rem_pages,
                    para_break_before=False,
                    join_with_newline=False,
                    is_code=first.is_code,
                )
            )
            tail_units.extend(buf[1:])
            return tail_units, True
        return buf[1:], False

    return buf, False


def _select_overlap_units(
    buf: List[_Unit],
    next_unit_words: int,
    chunk_size_words: int,
    chunk_overlap_words: int,
) -> List[_Unit]:
    """Select trailing complete sentences from buf for clean sentence-aligned overlap."""
    if chunk_overlap_words <= 0 or len(buf) <= 1:
        return []

    selected: List[_Unit] = []
    overlap_words = 0
    max_single_sentence_overlap = max(chunk_overlap_words * 2, chunk_overlap_words + 5)

    for unit in reversed(buf[1:]):
        candidate_words = overlap_words + unit.word_count
        if candidate_words + next_unit_words > chunk_size_words:
            break
        if candidate_words <= chunk_overlap_words:
            selected.append(unit)
            overlap_words = candidate_words
        elif not selected and unit.word_count <= max_single_sentence_overlap:
            selected.append(unit)
            break
        else:
            break

    selected.reverse()
    return selected


def _emit_or_merge_buffer(
    buf: List[_Unit],
    overlap_prefix_count: int,
    overlap_word_skip: int,
    document_id: str,
    document_name: str,
    section: str,
    chunks: List[Chunk],
    allow_tiny_merge: bool,
) -> None:
    """Emit buffer as a new chunk, or merge a tiny trailing fragment into the same-section predecessor."""
    if not buf:
        return

    new_units, joined_sentence = _extract_new_tail_units(buf, overlap_prefix_count, overlap_word_skip)
    if not new_units:
        return

    new_text = _render_units(new_units)
    full_text = _render_units(buf)
    if not full_text.strip():
        return

    can_merge = (
        allow_tiny_merge
        and chunks
        and chunks[-1].section == section
        and (len(new_text) <= _MIN_STANDALONE_FRAGMENT_CHARS or len(full_text) <= _MIN_STANDALONE_FRAGMENT_CHARS)
    )
    if can_merge:
        _merge_into_last_chunk(chunks, new_units, join_same_sentence=joined_sentence)
        return

    chunks.append(
        _make_chunk(
            document_id=document_id,
            document_name=document_name,
            section=section,
            chunk_index=len(chunks),
            text=full_text,
            page_start=buf[0].word_pages[0],
            page_end=buf[-1].word_pages[-1],
        )
    )


def _chunk_section_units(
    document_id: str,
    document_name: str,
    section: str,
    units: List[_Unit],
    chunk_size_words: int,
    chunk_overlap_words: int,
    chunks: List[Chunk],
) -> None:
    """Chunk a single section's units without carrying overlap from or into other sections."""
    buf: List[_Unit] = []
    buf_words = 0
    overlap_prefix_count = 0
    overlap_word_skip = 0

    for unit in units:
        if unit.word_count > chunk_size_words:
            # Flush existing buffer first on sentence/paragraph boundary
            if buf:
                _emit_or_merge_buffer(
                    buf, overlap_prefix_count, overlap_word_skip,
                    document_id, document_name, section, chunks, allow_tiny_merge=True,
                )
                buf = []
                buf_words = 0
                overlap_prefix_count = 0
                overlap_word_skip = 0

            # Word-split fallback only when a single unit exceeds chunk_size_words
            step = max(1, chunk_size_words - chunk_overlap_words)
            pos = 0
            prev_end = 0
            words = unit.words
            pages = unit.word_pages

            while pos + chunk_size_words < len(words):
                end = pos + chunk_size_words
                slice_text = " ".join(words[pos:end])
                chunks.append(
                    _make_chunk(
                        document_id=document_id,
                        document_name=document_name,
                        section=section,
                        chunk_index=len(chunks),
                        text=slice_text,
                        page_start=pages[pos],
                        page_end=pages[end - 1],
                    )
                )
                prev_end = end
                pos += step

            rem_words = words[pos:]
            rem_pages = pages[pos:]
            if rem_words:
                buf = [
                    _Unit(
                        text=" ".join(rem_words),
                        words=rem_words,
                        word_pages=rem_pages,
                        para_break_before=False,
                        is_code=unit.is_code,
                    )
                ]
                buf_words = len(rem_words)
                overlap_prefix_count = 0
                overlap_word_skip = max(0, prev_end - pos)
            continue

        if buf and buf_words + unit.word_count > chunk_size_words:
            _emit_or_merge_buffer(
                buf, overlap_prefix_count, overlap_word_skip,
                document_id, document_name, section, chunks, allow_tiny_merge=False,
            )
            overlap_units = _select_overlap_units(buf, unit.word_count, chunk_size_words, chunk_overlap_words)
            buf = overlap_units + [unit]
            buf_words = sum(u.word_count for u in buf)
            overlap_prefix_count = len(overlap_units)
            overlap_word_skip = 0
        else:
            buf.append(unit)
            buf_words += unit.word_count

    if buf:
        _emit_or_merge_buffer(
            buf, overlap_prefix_count, overlap_word_skip,
            document_id, document_name, section, chunks, allow_tiny_merge=True,
        )


def chunk_document(
    document_id: str,
    document_name: str,
    pages: List[DocumentPage],
    chunk_size_words: int = 400,
    chunk_overlap_words: int = 50,
) -> List[Chunk]:
    """Segment document pages into section-aware, boundary-respecting chunks.

    Preserves document metadata, cross-page prose continuity within sections,
    accurate page_start/page_end spans, and zero overlap leakage across sections.
    """
    if not pages:
        return []

    safe_chunk_size = max(1, int(chunk_size_words))
    safe_overlap = max(0, min(int(chunk_overlap_words), safe_chunk_size - 1)) if safe_chunk_size > 1 else 0

    sections = _extract_sections(pages, safe_chunk_size)
    chunks: List[Chunk] = []

    for section_name, units in sections:
        _chunk_section_units(
            document_id=document_id,
            document_name=document_name,
            section=section_name,
            units=units,
            chunk_size_words=safe_chunk_size,
            chunk_overlap_words=safe_overlap,
            chunks=chunks,
        )

    return chunks
