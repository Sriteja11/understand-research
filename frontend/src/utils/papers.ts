export interface SeedPaperMeta {
  filename: string;
  title: string;
  shortTitle: string;
  authors: string;
  year: string;
  category: 'neural' | 'retrieval' | 'safety' | 'eval';
  categoryLabel: string;
  pages: string;
  summary: string;
  suggestedQuery: string;
}

export const SEED_PAPERS_META: SeedPaperMeta[] = [
  {
    filename: 'Attention_is_all_you_need_1706.03762v7.pdf',
    title: 'Attention Is All You Need',
    shortTitle: 'Attention Is All You Need',
    authors: 'Vaswani, Shazeer, Parmar, et al.',
    year: 'NeurIPS 2017',
    category: 'neural',
    categoryLabel: 'Neural Architectures',
    pages: '15 pp.',
    summary: 'Replaced recurrent layers with scaled self-attention mechanisms, establishing the foundational Transformer architecture.',
    suggestedQuery: 'What is scaled dot-product attention and why do we scale by √dₖ?',
  },
  {
    filename: 'RAG_2005.11401v4.pdf',
    title: 'Retrieval-Augmented Generation for Knowledge-Intensive NLP',
    shortTitle: 'RAG for NLP',
    authors: 'Lewis, Perez, Piktus, et al.',
    year: 'NeurIPS 2020',
    category: 'retrieval',
    categoryLabel: 'Retrieval',
    pages: '19 pp.',
    summary: 'Combined pre-trained parametric memory with dense non-parametric retrieval to anchor generation in verifiable facts.',
    suggestedQuery: 'What is the key difference between RAG-Sequence and RAG-Token models?',
  },
  {
    filename: 'ReAct_2210.03629v3.pdf',
    title: 'ReAct: Synergizing Reasoning and Acting in Language Models',
    shortTitle: 'ReAct',
    authors: 'Yao, Zhao, Yu, et al.',
    year: 'ICLR 2023',
    category: 'neural',
    categoryLabel: 'Agent Reasoning',
    pages: '33 pp.',
    summary: 'Demonstrated that interleaving chain-of-thought reasoning with external environment actions sharply reduces hallucinations.',
    suggestedQuery: 'How does ReAct combine reasoning traces with task-specific actions?',
  },
  {
    filename: 'Evals_2211.09110v2.pdf',
    title: 'Holistic Evaluation of Language Models (HELM)',
    shortTitle: 'HELM',
    authors: 'Liang, Bommasani, Lee, et al.',
    year: 'Stanford 2022',
    category: 'eval',
    categoryLabel: 'Evaluation',
    pages: '162 pp.',
    summary: 'Multi-metric evaluation framework benchmarking models across accuracy, calibration, robustness, fairness, and safety.',
    suggestedQuery: 'What core scenarios and metrics are measured in HELM?',
  },
  {
    filename: 'Prompt_injection_2306.05499v3.pdf',
    title: 'Not What You’ve Signed Up For: Indirect Prompt Injection',
    shortTitle: 'Indirect Prompt Injection',
    authors: 'Greshake, Abdelnabi, Mishra, et al.',
    year: 'AISec 2023',
    category: 'safety',
    categoryLabel: 'Security & Safety',
    pages: '18 pp.',
    summary: 'Analyzed how untrusted retrieved context can hijack LLM tool use and outlined strict data/instruction isolation boundaries.',
    suggestedQuery: 'What is indirect prompt injection and how should applications defend against it?',
  },
];

export function getPaperDisplayInfo(filename: string): {
  title: string;
  shortTitle: string;
  meta?: SeedPaperMeta;
} {
  const normalized = filename.trim().toLowerCase();
  const match = SEED_PAPERS_META.find(
    (p) =>
      p.filename.toLowerCase() === normalized ||
      p.title.toLowerCase() === normalized ||
      p.shortTitle.toLowerCase() === normalized
  );
  if (match) {
    return { title: match.title, shortTitle: match.shortTitle, meta: match };
  }
  const clean = filename.replace(/\.[^.]+$/, '').replace(/[_-]+/g, ' ').trim();
  const shortTitle = clean.length > 28 ? `${clean.slice(0, 26)}…` : clean;
  return { title: clean || filename, shortTitle: shortTitle || filename };
}

/**
 * Format SQLite UTC ("YYYY-MM-DD HH:MM:SS") or ISO date strings safely for display.
 */
export function formatShortDate(dateStr?: string | null): string {
  if (!dateStr) return '';
  const trimmed = dateStr.trim();
  const isoUtc = /^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}(\.\d+)?$/.test(trimmed)
    ? `${trimmed.replace(' ', 'T')}Z`
    : trimmed;
  const parsed = new Date(isoUtc);
  if (Number.isNaN(parsed.getTime())) return trimmed;
  return parsed.toLocaleDateString([], { month: 'short', day: 'numeric' });
}
