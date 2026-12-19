import { getPaperDisplayInfo } from './papers';

export const INLINE_CITATION_REGEX =
  /\[(?:Doc|Document):\s*([^,\]]+),\s*(?:Page|p):\s*(\d+),\s*(?:Chunk):\s*([^\]]+)\]/gi;

export function formatContentWithCitationLinks(raw: string): string {
  return raw.replace(
    INLINE_CITATION_REGEX,
    (_full, docRaw: string, pageRaw: string, chunkRaw: string) => {
      const doc = docRaw.trim();
      const page = pageRaw.trim();
      const chunk = chunkRaw.trim();
      const { shortTitle } = getPaperDisplayInfo(doc);
      const payload = `${encodeURIComponent(chunk)}::${encodeURIComponent(doc)}::${page}`;
      return `[${shortTitle} · p.${page}](#cite__${payload})`;
    }
  );
}

const PROTECTED_MARKDOWN_SEGMENT_RE =
  /(```[\s\S]*?```|`[^`\n]+`|\[[^\]]*\]\([^)]+\)|https?:\/\/[^\s)]+)/g;

const DELIMITED_MATH_RE = /(\$\$[\s\S]*?\$\$|(?<!\\)\$(?!\s)(?:\\.|[^\n$\\])*?(?<!\s)\$)/g;

const CURRENCY_DOLLAR_RE =
  /(?<!\\)\$(?=\d+(?:,\d{3})*(?:\.\d+)?[kKmMbB]?(?=[\s.,;:!?)]|$))/g;

const UNICODE_LATEX_MAP: Record<string, string> = {
  'Σ': '\\Sigma ',
  '∑': '\\Sigma ',
  'Π': '\\Pi ',
  '∏': '\\Pi ',
  '·': ' \\cdot ',
  '×': ' \\times ',
  '≤': ' \\le ',
  '≥': ' \\ge ',
  '≠': ' \\neq ',
  '∈': ' \\in ',
  '∪': ' \\cup ',
  '∩': ' \\cap ',
  '→': ' \\to ',
};

function toLatexSymbols(expr: string): string {
  return expr.replace(/[Σ∑Π∏·×≤≥≠∈∪∩→]/g, (ch) => UNICODE_LATEX_MAP[ch] || ch);
}

function mapOutsideMath(text: string, transform: (plain: string) => string): string {
  return text
    .split(DELIMITED_MATH_RE)
    .map((part, idx) => {
      if (!part || idx % 2 === 1) return part;
      return transform(part);
    })
    .join('');
}

function normalizeProseMath(segment: string): string {
  // 1. Convert \[...\] display math and \(...\) inline math to $$...$$ / $...$
  let converted = segment.replace(/\\\[([\s\S]*?)\\\]/g, (_m, inner: string) => {
    const trimmed = inner.trim();
    return trimmed ? `\n\n$$\n${trimmed}\n$$\n\n` : '';
  });

  converted = converted.replace(/\\\(([\s\S]*?)\\\)/g, (_m, inner: string) => {
    const trimmed = inner.trim();
    return trimmed ? `$${trimmed}$` : '';
  });

  // 2. Escape standalone currency literals outside math
  converted = mapOutsideMath(converted, (plain) =>
    plain.replace(CURRENCY_DOLLAR_RE, '\\$')
  );

  // 3. Wrap Unicode square-root expressions (e.g. √(d_k), √d_k)
  converted = mapOutsideMath(converted, (plain) =>
    plain
      .replace(/√\(([^)\n]+)\)/g, (_m, inner: string) => `$\\sqrt{${toLatexSymbols(inner.trim())}}$`)
      .replace(
        /√([A-Za-z0-9]+(?:_\{[^}\n]+\}|_[A-Za-z0-9]{1,2})?)/g,
        (_m, inner: string) => `$\\sqrt{${toLatexSymbols(inner)}}$`
      )
  );

  // 4. Wrap braced sub/superscript math (e.g. Σ_{i=1}^{d_k}, c_{t+1})
  converted = mapOutsideMath(converted, (plain) =>
    plain.replace(
      /(?<![A-Za-z0-9_])([A-Za-z\u0391-\u03C9\u2211\u220F][A-Za-z0-9]*(?:[_^]\{[^}\n]+\})+(?:[_^](?:\{[^}\n]+\}|[A-Za-z0-9]+))*)/g,
      (_m, expr: string) => `$${toLatexSymbols(expr)}$`
    )
  );

  // 5. Wrap short single-letter subscript math variables (d_k, d_v, q_i, k_i, c_t, W_Q)
  converted = mapOutsideMath(converted, (plain) =>
    plain.replace(
      /(?<![A-Za-z0-9_.])([A-Za-z])_([A-Za-z0-9]{1,2})(?![A-Za-z0-9_.])/g,
      (_m, base: string, sub: string) => `$${base}_${sub}$`
    )
  );

  // 6. Wrap short caret superscripts (QK^T, R^d, x^2)
  converted = mapOutsideMath(converted, (plain) =>
    plain.replace(
      /(?<![A-Za-z0-9_])([A-Za-z]{1,4})\^([A-Za-z0-9T*+-]{1,3})(?![A-Za-z0-9_])/g,
      (_m, base: string, sup: string) => `$${base}^${sup}$`
    )
  );

  return converted;
}

/**
 * Format assistant Markdown by converting citation anchors into interactive links and
 * normalizing LaTeX / bare mathematical expressions into KaTeX-compatible math spans.
 */
export function formatAssistantMarkdown(raw: string): string {
  const withCitations = formatContentWithCitationLinks(raw);

  return withCitations
    .split(PROTECTED_MARKDOWN_SEGMENT_RE)
    .map((segment, idx) => {
      if (!segment || idx % 2 === 1) return segment;
      return normalizeProseMath(segment);
    })
    .join('');
}
