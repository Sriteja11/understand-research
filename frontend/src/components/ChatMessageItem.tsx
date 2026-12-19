import React, { useMemo } from 'react';
import ReactMarkdown, { Components } from 'react-markdown';
import remarkGfm from 'remark-gfm';
import remarkMath from 'remark-math';
import rehypeKatex from 'rehype-katex';
import 'katex/dist/katex.min.css';
import {
  BookOpen,
  Check,
  ChevronDown,
  ChevronRight,
  Copy,
  Loader2,
  Square,
  ThumbsDown,
  ThumbsUp,
  Volume2,
} from 'lucide-react';
import { Citation, EvidenceItem, Message } from '../types';
import { getPaperDisplayInfo } from '../utils/papers';
import { formatAssistantMarkdown } from '../utils/markdown';

const REMARK_PLUGINS = [remarkGfm, remarkMath];
const REHYPE_PLUGINS: [typeof rehypeKatex, { strict: boolean }][] = [[rehypeKatex, { strict: false }]];

function safeDecode(value: string): string {
  try {
    return decodeURIComponent(value);
  } catch {
    return value;
  }
}

function parseCitationHref(href: string): { chunkId: string; docName: string; pageNum: number } {
  const raw = href.slice(7);
  const parts = raw.includes('::') ? raw.split('::') : raw.split('__');
  const chunkId = safeDecode(parts[0] || '');
  const docName = safeDecode(parts[1] || '');
  const pageNum = parseInt(parts[2] || '1', 10) || 1;
  return { chunkId, docName, pageNum };
}

function findMatchingEvidence(
  evidenceList: EvidenceItem[],
  chunkId: string,
  docName: string,
  pageNum: number
): EvidenceItem | undefined {
  if (chunkId) {
    const byChunk = evidenceList.find((ev) => ev.chunk_id === chunkId);
    if (byChunk) return byChunk;
  }
  const byExact = evidenceList.find(
    (ev) => ev.document === docName && ev.page === pageNum
  );
  if (byExact) return byExact;

  const targetLower = docName.toLowerCase();
  const targetShort = getPaperDisplayInfo(docName).shortTitle.toLowerCase();
  return evidenceList.find((ev) => {
    if (ev.page !== pageNum) return false;
    return (
      ev.document.toLowerCase() === targetLower ||
      getPaperDisplayInfo(ev.document).shortTitle.toLowerCase() === targetShort
    );
  });
}

function clampRelevancePct(score?: number): number {
  return Math.max(1, Math.min(100, Math.round((score || 0) * 100)));
}

interface ChatMessageItemProps {
  message: Message;
  readingView: 'clean' | 'sources';
  isEvidenceExpanded: boolean;
  isCopied: boolean;
  isSpeaking: boolean;
  speechSupported: boolean;
  feedbackValue?: 1 | -1;
  onInspectEvidence: (item: EvidenceItem, allEvidence: EvidenceItem[]) => void;
  onCopy: (text: string, msgId: string) => void;
  onToggleReadAloud: (msgId: string, text: string) => void;
  onToggleEvidence: (msgId: string) => void;
  onFeedback: (msg: Message, value: 1 | -1) => void;
}

export const ChatMessageItem: React.FC<ChatMessageItemProps> = React.memo(
  ({
    message: m,
    readingView,
    isEvidenceExpanded,
    isCopied,
    isSpeaking,
    speechSupported,
    feedbackValue,
    onInspectEvidence,
    onCopy,
    onToggleReadAloud,
    onToggleEvidence,
    onFeedback,
  }) => {
    const isUser = m.role === 'user';
    const evidenceList = m.evidence || [];

    const uniqueCitations = useMemo(() => {
      const seen = new Set<string>();
      const out: Citation[] = [];
      for (const c of m.citations || []) {
        const key = `${c.document}::${c.page}`;
        if (!seen.has(key)) {
          seen.add(key);
          out.push(c);
        }
      }
      return out;
    }, [m.citations]);

    const renderedMarkdown = useMemo(
      () => (isUser ? m.content : formatAssistantMarkdown(m.content)),
      [isUser, m.content]
    );

    const markdownComponents = useMemo<Components>(
      () => ({
        a: ({ href, children, ...props }) => {
          if (href && href.startsWith('#cite__')) {
            const { chunkId, docName, pageNum } = parseCitationHref(href);
            const match: EvidenceItem = findMatchingEvidence(
              evidenceList,
              chunkId,
              docName,
              pageNum
            ) || {
              document: docName,
              chunk_id: chunkId,
              page: pageNum,
              section: `Page ${pageNum}`,
              text: 'Full verified excerpt retrieved from the indexed document.',
              score: 0,
            };

            return (
              <button
                type="button"
                onClick={() => onInspectEvidence(match, evidenceList)}
                className="citation-chip mx-0.5 font-normal"
                title={`Inspect ${match.document || docName} (Page ${match.page})`}
              >
                {children}
              </button>
            );
          }

          return (
            <a
              href={href}
              target="_blank"
              rel="noopener noreferrer"
              className="text-indigo-600 dark:text-indigo-400 underline underline-offset-2"
              {...props}
            >
              {children}
            </a>
          );
        },
      }),
      [evidenceList, onInspectEvidence]
    );

    if (isUser) {
      return (
        <div className="flex flex-col items-end space-y-2">
          <div className="rounded-2xl px-4 sm:px-5 py-3 text-sm leading-relaxed bg-zinc-900 dark:bg-white text-white dark:text-zinc-950 font-normal max-w-xl shadow-xs border border-black/10 dark:border-white/20">
            <div className="whitespace-pre-wrap">{m.content}</div>
          </div>
        </div>
      );
    }

    const showPassagesDrawer =
      !m.isStreaming &&
      evidenceList.length > 0 &&
      (readingView === 'sources' || isEvidenceExpanded);

    const streamingStatusText =
      m.evidence !== undefined
        ? 'Synthesizing grounded answer…'
        : 'Searching papers and verifying citations…';

    return (
      <div className="flex flex-col items-start space-y-2">
        <div className="w-full space-y-2">
          {/* Synthesis Status Line */}
          <div className="flex items-center justify-between text-[11px] font-mono text-zinc-400 dark:text-zinc-500 px-1">
            <div className="flex items-center space-x-2">
              <span className="text-zinc-900 dark:text-zinc-100 font-semibold tracking-wider">
                SYNTHESIS
              </span>
              {!m.isStreaming && (
                <>
                  <span>·</span>
                  {m.isError ? (
                    <span className="inline-flex items-center gap-1.5 text-rose-600 dark:text-rose-400 font-medium bg-rose-500/10 px-2 py-0.5 rounded-full border border-rose-500/25">
                      <span className="w-1.5 h-1.5 rounded-full bg-rose-500" />
                      Request Error
                    </span>
                  ) : m.isStopped ? (
                    <span className="inline-flex items-center gap-1.5 text-zinc-600 dark:text-zinc-300 font-medium bg-zinc-500/10 px-2 py-0.5 rounded-full border border-zinc-500/25">
                      <span className="w-1.5 h-1.5 rounded-full bg-zinc-500" />
                      Stopped
                    </span>
                  ) : m.grounded === false ? (
                    <span className="inline-flex items-center gap-1.5 text-amber-600 dark:text-amber-400 font-medium bg-amber-500/10 px-2 py-0.5 rounded-full border border-amber-500/25">
                      <span className="w-1.5 h-1.5 rounded-full bg-amber-500" />
                      Insufficient Evidence
                    </span>
                  ) : (
                    <span className="inline-flex items-center gap-1.5 text-emerald-600 dark:text-emerald-400 font-medium bg-emerald-500/10 px-2 py-0.5 rounded-full border border-emerald-500/20">
                      <span className="w-1.5 h-1.5 rounded-full bg-emerald-500" />
                      Source Grounded
                    </span>
                  )}
                </>
              )}
            </div>

            {m.latency_ms !== undefined && !m.isStreaming && (
              <span className="tabular-nums text-[10px]">
                {m.latency_ms >= 1000
                  ? `${(m.latency_ms / 1000).toFixed(1)}s`
                  : `${m.latency_ms.toFixed(0)}ms`}
              </span>
            )}
          </div>

          {/* Editorial Reading Surface */}
          <div className="w-full rounded-2xl p-5 sm:p-7 text-sm leading-relaxed bg-white dark:bg-obsidian-900 cred-border text-zinc-800 dark:text-zinc-200 space-y-5">
            <div className="prose prose-sm prose-zinc dark:prose-invert max-w-none prose-headings:font-semibold prose-headings:tracking-tight prose-headings:text-zinc-900 dark:prose-headings:text-white prose-p:my-2.5 prose-p:leading-7 prose-li:leading-7 prose-pre:bg-zinc-950 prose-pre:text-zinc-100 prose-pre:rounded-xl prose-code:text-indigo-600 dark:prose-code:text-indigo-300 prose-code:bg-zinc-100 dark:prose-code:bg-obsidian-800 prose-code:px-1.5 prose-code:py-0.5 prose-code:rounded prose-code:before:content-none prose-code:after:content-none">
              {m.content ? (
                <ReactMarkdown
                  remarkPlugins={REMARK_PLUGINS}
                  rehypePlugins={REHYPE_PLUGINS}
                  components={markdownComponents}
                >
                  {renderedMarkdown}
                </ReactMarkdown>
              ) : m.isStreaming ? (
                <div className="flex items-center space-x-2.5 text-zinc-500 py-1 font-mono text-xs">
                  <Loader2 className="w-3.5 h-3.5 animate-spin text-indigo-500" />
                  <span>{streamingStatusText}</span>
                </div>
              ) : null}
            </div>

            {/* Verified Source Citations Strip */}
            {!m.isStreaming && uniqueCitations.length > 0 && (
              <div className="pt-4 border-t border-black/[0.05] dark:border-white/[0.06] flex flex-wrap items-center gap-2">
                <span className="text-[10px] font-mono uppercase tracking-wider text-zinc-400 mr-1">
                  Sources:
                </span>
                {uniqueCitations.map((c) => {
                  const match: EvidenceItem = findMatchingEvidence(
                    evidenceList,
                    c.chunk_id,
                    c.document,
                    c.page
                  ) || {
                    document: c.document,
                    chunk_id: c.chunk_id,
                    page: c.page,
                    section: `Page ${c.page}`,
                    text: 'Primary excerpt retrieved during synthesis.',
                    score: 0,
                  };
                  const { shortTitle } = getPaperDisplayInfo(c.document);
                  return (
                    <button
                      key={`${c.document}-${c.page}-${c.chunk_id}`}
                      type="button"
                      onClick={() => onInspectEvidence(match, evidenceList)}
                      className="citation-chip"
                      title={`${c.document} — Page ${c.page}`}
                    >
                      <BookOpen className="w-3 h-3 opacity-75 shrink-0" />
                      <span>{shortTitle}</span>
                      <span className="opacity-50">·</span>
                      <span className="opacity-80">p.{c.page}</span>
                    </button>
                  );
                })}
              </div>
            )}

            {/* Compact Action Bar */}
            {!m.isStreaming && (
              <div className="pt-3 border-t border-black/[0.04] dark:border-white/[0.05] flex flex-wrap items-center justify-between gap-2 text-xs">
                <div className="flex items-center space-x-1">
                  <button
                    type="button"
                    onClick={() => onCopy(m.content, m.id)}
                    className="btn-ghost py-1 px-2 text-[11px]"
                    title="Copy response"
                  >
                    {isCopied ? (
                      <Check className="w-3.5 h-3.5 text-emerald-500" />
                    ) : (
                      <Copy className="w-3.5 h-3.5" />
                    )}
                    <span>{isCopied ? 'Copied' : 'Copy'}</span>
                  </button>

                  {speechSupported && m.content && (
                    <button
                      type="button"
                      onClick={() => onToggleReadAloud(m.id, m.content)}
                      className={`btn-ghost py-1 px-2 text-[11px] ${
                        isSpeaking
                          ? 'text-indigo-600 dark:text-indigo-400 bg-indigo-500/10'
                          : ''
                      }`}
                      title={isSpeaking ? 'Stop reading' : 'Read aloud'}
                    >
                      {isSpeaking ? (
                        <Square className="w-3 h-3 fill-current" />
                      ) : (
                        <Volume2 className="w-3.5 h-3.5" />
                      )}
                      <span>{isSpeaking ? 'Stop' : 'Listen'}</span>
                    </button>
                  )}

                  {evidenceList.length > 0 && readingView === 'clean' && (
                    <button
                      type="button"
                      onClick={() => onToggleEvidence(m.id)}
                      className="btn-ghost py-1 px-2 text-[11px]"
                    >
                      <span>
                        {evidenceList.length}{' '}
                        {evidenceList.length === 1 ? 'Passage' : 'Passages'}
                      </span>
                      {isEvidenceExpanded ? (
                        <ChevronDown className="w-3.5 h-3.5" />
                      ) : (
                        <ChevronRight className="w-3.5 h-3.5" />
                      )}
                    </button>
                  )}
                </div>

                {/* Feedback Actions */}
                <div className="flex items-center space-x-1">
                  <button
                    type="button"
                    onClick={() => onFeedback(m, 1)}
                    className={`btn-ghost p-1.5 ${
                      feedbackValue === 1
                        ? 'text-emerald-600 dark:text-emerald-400 bg-emerald-500/10'
                        : ''
                    }`}
                    aria-label="Helpful response"
                    title="Helpful"
                  >
                    <ThumbsUp className="w-3.5 h-3.5" />
                  </button>
                  <button
                    type="button"
                    onClick={() => onFeedback(m, -1)}
                    className={`btn-ghost p-1.5 ${
                      feedbackValue === -1
                        ? 'text-rose-600 dark:text-rose-400 bg-rose-500/10'
                        : ''
                    }`}
                    aria-label="Needs improvement"
                    title="Not accurate"
                  >
                    <ThumbsDown className="w-3.5 h-3.5" />
                  </button>
                </div>
              </div>
            )}
          </div>

          {/* Expandable Supporting Passages Accordion */}
          {showPassagesDrawer && (
            <div className="w-full bg-zinc-100/80 dark:bg-obsidian-900/90 cred-border rounded-xl p-4 space-y-2.5 animate-fadeIn">
              <div className="flex items-center justify-between text-[10px] font-mono uppercase tracking-wider text-zinc-500 font-semibold">
                <span>Retrieved Source Excerpts ({evidenceList.length})</span>
                <span>Click any passage to inspect</span>
              </div>
              <div className="space-y-2">
                {evidenceList.map((ev) => {
                  const { shortTitle } = getPaperDisplayInfo(ev.document);
                  const relevancePct = clampRelevancePct(ev.score);
                  return (
                    <button
                      key={ev.chunk_id || `${ev.document}-${ev.page}-${ev.text.slice(0, 24)}`}
                      type="button"
                      onClick={() => onInspectEvidence(ev, evidenceList)}
                      className="w-full text-left bg-white dark:bg-obsidian-850 p-3.5 rounded-lg border border-black/[0.05] dark:border-white/[0.06] hover:border-indigo-500/40 transition-all space-y-1.5 group"
                    >
                      <div className="flex items-center justify-between gap-2 text-xs font-mono">
                        <span className="font-semibold text-zinc-900 dark:text-white truncate">
                          {shortTitle} · Page {ev.page}
                        </span>
                        {ev.score > 0 && (
                          <span className="text-[10px] text-emerald-600 dark:text-emerald-400 shrink-0">
                            {relevancePct}% match
                          </span>
                        )}
                      </div>
                      {ev.section && ev.section !== 'General' && (
                        <div className="text-[11px] font-mono text-zinc-400 truncate">
                          {ev.section}
                        </div>
                      )}
                      <p className="text-zinc-600 dark:text-zinc-300 font-sans text-xs leading-relaxed line-clamp-3 group-hover:text-zinc-900 dark:group-hover:text-white transition-colors">
                        {ev.text}
                      </p>
                    </button>
                  );
                })}
              </div>
            </div>
          )}
        </div>
      </div>
    );
  }
);

ChatMessageItem.displayName = 'ChatMessageItem';
