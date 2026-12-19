import re
from typing import Optional

_MAX_HEADER_LENGTH = 80
_MAX_TOP_SECTION_NUMBER = 20
_MAX_BARE_TOP_SECTION_NUMBER = 15
_MAX_SUBSECTION_NUMBER = 30

MARKDOWN_HEADING_PATTERN = re.compile(
    r"^#{1,6}[ \t]+(.+?)(?:[ \t]+#+[ \t]*)?$"
)

STANDARD_SECTIONS = {
    "abstract",
    "introduction",
    "background",
    "related work",
    "model architecture",
    "architecture",
    "methods",
    "methodology",
    "experiments",
    "experimental setup",
    "evaluation",
    "results",
    "discussion",
    "conclusion",
    "conclusions",
    "future work",
    "limitations",
    "acknowledgments",
    "acknowledgements",
    "references",
    "bibliography",
    "appendix",
    "appendices",
    "ethics statement",
    "broader impact",
    "reproducibility statement",
}

_CAPTION_PREFIX_RE = re.compile(
    r"^(?:fig(?:ure)?|table|algorithm|listing|chart|eq(?:uation)?)\.?\s+\d+\b",
    re.IGNORECASE,
)

_APPENDIX_HEADER_RE = re.compile(
    r"^(Appendix\s+(?:[A-Z]|[IVX]+|\d+)(?:\.\d+)*)(?:[ \t]*([:\-.])[ \t]*(.+)|[ \t]+(.+))?$",
    re.IGNORECASE,
)

_ROMAN_DOT_HEADER_RE = re.compile(
    r"^((?:XX|XIX|XVIII|XVII|XVI|XV|XIV|XIII|XII|XI|X|IX|VIII|VII|VI|V|IV|III|II|I)"
    r"(?:\.(?:\d+|[A-Z]))*)\.[ \t]+([A-Z].+)$"
)

_ROMAN_NO_DOT_HEADER_RE = re.compile(
    r"^((?:XX|XIX|XVIII|XVII|XVI|XV|XIV|XIII|XII|XI|IX|VIII|VII|VI|IV|III|II)"
    r"(?:\.(?:\d+|[A-Z]))*)[ \t]+([A-Z].+)$"
)

_LETTER_SUBSECTION_HEADER_RE = re.compile(
    r"^([A-Z](?:\.\d+)+)\.?[ \t]+([A-Z].+)$"
)

_LETTER_DOT_HEADER_RE = re.compile(
    r"^([A-Z])\.[ \t]+([A-Z].+)$"
)

_LETTER_ALLCAPS_HEADER_RE = re.compile(
    r"^([A-Z])[ \t]+([A-Z][A-Z0-9 \-:&/]+)$"
)

_NUMBERED_HEADER_RE = re.compile(
    r"^(\d+(?:\.\d+)*)(\.?)[ \t]+([A-Z].+)$"
)

_DISALLOWED_TITLE_CHARS_RE = re.compile(r"[;=<>{}\[\]|\\$*@←→]")
_AUTHOR_INITIALS_RE = re.compile(r",\s*[A-Z]\.")

_PROSE_VERBS = {
    "is", "are", "was", "were", "be", "been", "being",
    "have", "has", "had", "do", "does", "did",
    "will", "would", "shall", "should", "can", "could", "may", "might", "must",
    "show", "shows", "showed", "shown",
    "demonstrate", "demonstrates", "demonstrated",
    "indicate", "indicates", "indicated",
    "suggest", "suggests", "suggested",
    "resemble", "resembles", "resembled",
    "contain", "contains", "contained",
    "provide", "provides", "provided",
    "include", "includes", "included",
    "mean", "means", "meant",
    "make", "makes", "made",
    "use", "uses", "used",
    "perform", "performs", "performed",
    "achieve", "achieves", "achieved",
    "outperform", "outperforms", "outperformed",
    "evaluate", "evaluates", "evaluated",
    "train", "trains", "trained",
    "process", "processes", "processed",
    "generate", "generates", "generated",
}

_DANGLING_TAIL_WORDS = {
    "a", "an", "the", "of", "to", "in", "on", "for", "with",
    "and", "or", "by", "as", "at", "from", "that", "which",
}

_SENTENCE_START_PRONOUNS = {"we", "they", "it", "there", "these", "those", "this"}

_MEASUREMENT_UNITS = {
    "million", "billion", "thousand", "trillion", "percent", "times",
    "fold", "epochs", "steps", "layers", "heads", "tokens", "parameters",
    "samples", "minutes", "hours", "days", "years", "seconds",
}


def _looks_like_prose(title: str, has_subsection: bool = False) -> bool:
    """Return True if a candidate header title looks like prose, code, or a list sentence."""
    if not title or len(title) > _MAX_HEADER_LENGTH:
        return True

    if title.endswith((".", "!", "?", ",", ":", ";", "-")):
        return True

    if _DISALLOWED_TITLE_CHARS_RE.search(title) or re.search(r"[A-Za-z0-9]\+[A-Za-z0-9]", title):
        return True

    lower_title = title.lower()
    if "et al." in lower_title or _AUTHOR_INITIALS_RE.search(title):
        return True

    words = title.split()
    if not words or len(words) > (10 if has_subsection else 9):
        return True

    first_word_clean = words[0].strip(",:;()\"'")
    if has_subsection and first_word_clean.lower() in _MEASUREMENT_UNITS:
        return True

    last_word_clean = words[-1].strip(",:;()\"'")
    if last_word_clean.islower() and last_word_clean in _DANGLING_TAIL_WORDS:
        return True

    if len(words) >= 2 and first_word_clean.lower() in _SENTENCE_START_PRONOUNS and words[1].islower():
        return True

    # Guard against numbered list items like "1. Framework Component: This component resembles a"
    if ":" in title:
        after_colon = title.split(":", 1)[1].strip()
        if after_colon:
            after_words = after_colon.split()
            if not after_colon.isupper():
                if len(after_words) > 5:
                    return True
                first_after = after_words[0].strip(",;()\"'")
                if first_after.lower() in (_SENTENCE_START_PRONOUNS | {"the", "a", "an"}) and len(after_words) >= 2:
                    if any(w.islower() for w in after_words[1:]):
                        return True

    # Check lowercase prose verbs and runs of lowercase prose words
    consecutive_lower = 0
    max_consecutive_lower = 0
    for w in words:
        token = w.strip(",:;()\"'")
        if not token:
            continue
        if token.islower():
            if token in _PROSE_VERBS and not (has_subsection and len(words) <= 5):
                return True
            if has_subsection and token in _PROSE_VERBS and token not in {"is", "are", "was", "were"}:
                return True
            consecutive_lower += 1
            max_consecutive_lower = max(max_consecutive_lower, consecutive_lower)
        else:
            consecutive_lower = 0

    if not has_subsection and max_consecutive_lower >= 3 and len(words) >= 4:
        return True
    if has_subsection and max_consecutive_lower >= 5:
        return True

    return False


def _is_valid_allcaps_title(title: str) -> bool:
    """Validate an ALL-CAPS title after an unpunctuated appendix letter."""
    words = [w for w in re.split(r"[\s\-:&/]+", title) if w]
    if not words or len(words) > 7:
        return False
    if len(words) == 1:
        return words[0].lower() in STANDARD_SECTIONS
    return any(len(w) >= 2 and w.isalpha() for w in words)


def detect_section_header(line: str) -> Optional[str]:
    """Detect if a text line represents an academic or Markdown section title."""
    clean = line.strip()
    if not clean or len(clean) > _MAX_HEADER_LENGTH:
        return None

    # 1. Markdown headings (# Heading)
    md_match = MARKDOWN_HEADING_PATTERN.match(clean)
    if md_match:
        title = md_match.group(1).strip()
        if title and len(title) <= _MAX_HEADER_LENGTH and any(ch.isalnum() for ch in title):
            return title
        return None

    # Ignore figure/table/algorithm captions
    if _CAPTION_PREFIX_RE.match(clean):
        return None

    # 2. Known standard section names (covers Title Case and ALL-CAPS like ABSTRACT, CONCLUSION)
    lower = clean.lower().rstrip(".:")
    if lower in STANDARD_SECTIONS:
        return clean.strip(".:")

    # 3. Explicit Appendix headers (e.g. "Appendix A: Proofs", "Appendix B.2 Hyperparameters")
    app_match = _APPENDIX_HEADER_RE.match(clean)
    if app_match:
        prefix = re.sub(r"\s+", " ", app_match.group(1)).strip()
        sep = app_match.group(2)
        raw_title = app_match.group(3) if app_match.group(3) is not None else app_match.group(4)
        title = raw_title.strip() if raw_title else ""
        if not title:
            return prefix
        if not title[0].isupper() or _looks_like_prose(title, has_subsection=True):
            return None
        if sep == ":":
            return f"{prefix}: {title}"
        if sep == "-":
            return f"{prefix} - {title}"
        return f"{prefix} {title}"

    # 4. Roman numeral headers (e.g. "I. Introduction", "II. Related Work")
    roman_match = _ROMAN_DOT_HEADER_RE.match(clean) or _ROMAN_NO_DOT_HEADER_RE.match(clean)
    if roman_match:
        prefix = roman_match.group(1).rstrip(".")
        title = roman_match.group(2).strip()
        if not _looks_like_prose(title, has_subsection=("." in prefix)):
            return f"{prefix} {title}"
        return None

    # 5. Appendix lettered headers (e.g. "A. Setup", "A.1 Details", "B EXPERIMENT DETAILS")
    letter_sub_match = _LETTER_SUBSECTION_HEADER_RE.match(clean)
    if letter_sub_match:
        prefix = letter_sub_match.group(1).rstrip(".")
        title = letter_sub_match.group(2).strip()
        sub_parts = [int(p) for p in prefix.split(".")[1:]]
        if all(1 <= p <= _MAX_SUBSECTION_NUMBER for p in sub_parts):
            if not _looks_like_prose(title, has_subsection=True):
                return f"{prefix} {title}"
        return None

    letter_dot_match = _LETTER_DOT_HEADER_RE.match(clean)
    if letter_dot_match:
        prefix = letter_dot_match.group(1)
        title = letter_dot_match.group(2).strip()
        if not _looks_like_prose(title, has_subsection=False):
            return f"{prefix} {title}"
        return None

    letter_caps_match = _LETTER_ALLCAPS_HEADER_RE.match(clean)
    if letter_caps_match:
        prefix = letter_caps_match.group(1)
        title = letter_caps_match.group(2).strip()
        if _is_valid_allcaps_title(title) and not _looks_like_prose(title, has_subsection=False):
            return f"{prefix} {title}"
        return None

    # 6. Numbered academic headers (e.g. "1. Introduction", "3.2 Multi-Head Attention")
    num_match = _NUMBERED_HEADER_RE.match(clean)
    if num_match:
        num_str = num_match.group(1)
        has_dot_suffix = bool(num_match.group(2))
        title = num_match.group(3).strip()
        parts = [int(p) for p in num_str.split(".")]

        max_top = _MAX_TOP_SECTION_NUMBER if (len(parts) > 1 or has_dot_suffix) else _MAX_BARE_TOP_SECTION_NUMBER
        if not (1 <= parts[0] <= max_top):
            return None
        if any(not (1 <= p <= _MAX_SUBSECTION_NUMBER) for p in parts[1:]):
            return None

        if _looks_like_prose(title, has_subsection=(len(parts) > 1)):
            return None

        return f"{num_str} {title}"

    return None
