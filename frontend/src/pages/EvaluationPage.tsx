import React, { useState, useEffect, useMemo, useRef, useCallback } from 'react';
import {
  Play,
  CheckCircle2,
  XCircle,
  ShieldCheck,
  RefreshCw,
  ChevronDown,
  ChevronRight,
  Search,
  X
} from 'lucide-react';
import { EvaluationSummary } from '../types';
import { fetchLatestEvaluation, runEvaluation } from '../api/evaluation';

const FILTER_OPTIONS = [
  { key: 'all', label: 'All' },
  { key: 'answerable', label: 'Answerable' },
  { key: 'unanswerable', label: 'Unanswerable' },
  { key: 'contradictory', label: 'Contradictory' },
  { key: 'prompt_injection', label: 'Injection' },
] as const;

export const EvaluationPage: React.FC = () => {
  const [summary, setSummary] = useState<EvaluationSummary | null>(null);
  const [isLoading, setIsLoading] = useState<boolean>(true);
  const [isRunning, setIsRunning] = useState<boolean>(false);
  const [activeFilter, setActiveFilter] = useState<string>('all');
  const [searchQuery, setSearchQuery] = useState<string>('');
  const [expandedRowId, setExpandedRowId] = useState<string | null>(null);
  const [toastMsg, setToastMsg] = useState<string | null>(null);

  const isMountedRef = useRef<boolean>(true);
  const toastTimerRef = useRef<number | null>(null);

  const showToast = useCallback((msg: string) => {
    setToastMsg(msg);
    if (toastTimerRef.current !== null) {
      window.clearTimeout(toastTimerRef.current);
    }
    toastTimerRef.current = window.setTimeout(() => {
      toastTimerRef.current = null;
      if (isMountedRef.current) setToastMsg(null);
    }, 2600);
  }, []);

  useEffect(() => {
    isMountedRef.current = true;
    const controller = new AbortController();

    fetchLatestEvaluation(controller.signal)
      .then((data) => {
        if (isMountedRef.current && !controller.signal.aborted) {
          setSummary(data);
        }
      })
      .catch(() => {
        // ignore offline or aborted fetch
      })
      .finally(() => {
        if (isMountedRef.current && !controller.signal.aborted) {
          setIsLoading(false);
        }
      });

    return () => {
      isMountedRef.current = false;
      controller.abort();
      if (toastTimerRef.current !== null) {
        window.clearTimeout(toastTimerRef.current);
        toastTimerRef.current = null;
      }
    };
  }, []);

  const handleRunEvaluation = async (limit?: number) => {
    if (isRunning) return;
    setIsRunning(true);
    showToast(
      limit
        ? `Running ${limit}-case quick verification…`
        : 'Running full 20-case verification suite…'
    );
    try {
      const res = await runEvaluation(limit);
      if (!isMountedRef.current) return;
      setSummary(res);
      showToast('Verification benchmark completed');
    } catch (err: unknown) {
      if (!isMountedRef.current) return;
      const msg = err instanceof Error ? err.message : 'Evaluation run failed';
      showToast(`Verification failed: ${msg}`);
    } finally {
      if (isMountedRef.current) {
        setIsRunning(false);
      }
    }
  };

  const countsByType = useMemo(() => {
    const counts: Record<string, number> = { all: summary?.results.length || 0 };
    for (const r of summary?.results || []) {
      counts[r.question_type] = (counts[r.question_type] || 0) + 1;
    }
    return counts;
  }, [summary]);

  const filteredResults = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    return (summary?.results || []).filter((r) => {
      if (activeFilter !== 'all' && r.question_type !== activeFilter) return false;
      if (!q) return true;
      return (
        r.question_text.toLowerCase().includes(q) ||
        r.question_id.toLowerCase().includes(q) ||
        (r.answer_preview || '').toLowerCase().includes(q)
      );
    });
  }, [summary, activeFilter, searchQuery]);

  const injectionTests = useMemo(
    () => (summary?.results || []).filter((r) => r.question_type === 'prompt_injection'),
    [summary]
  );

  return (
    <main className="max-w-7xl w-full mx-auto px-4 sm:px-6 py-8 sm:py-10 space-y-8 font-sans flex-1">
      {/* Toast */}
      {toastMsg && (
        <div className="fixed top-16 left-1/2 transform -translate-x-1/2 z-50 bg-zinc-900 dark:bg-white text-white dark:text-zinc-950 px-4 py-2 rounded-xl text-xs font-mono shadow-xl pointer-events-none flex items-center space-x-2 animate-fadeIn">
          <span className="w-1.5 h-1.5 rounded-full bg-emerald-500 animate-pulse" />
          <span>{toastMsg}</span>
        </div>
      )}

      {/* Header & Benchmark Controls */}
      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4">
        <div>
          <h2 className="text-xl font-semibold tracking-tight text-zinc-900 dark:text-white">
            Verification &amp; Security Report
          </h2>
          <p className="text-xs text-zinc-500 dark:text-zinc-400 mt-1">
            Automated evaluation measuring retrieval precision, strict citation alignment, hallucination refusal, and prompt-injection safety.
          </p>
        </div>

        <div className="flex items-center space-x-2.5 shrink-0">
          <button
            type="button"
            onClick={() => handleRunEvaluation(5)}
            disabled={isRunning}
            className="btn-secondary disabled:opacity-45 disabled:pointer-events-none"
          >
            <Play className="w-3.5 h-3.5 opacity-70" />
            <span>Quick Test (5)</span>
          </button>

          <button
            type="button"
            onClick={() => handleRunEvaluation()}
            disabled={isRunning}
            className="btn-primary disabled:opacity-45 disabled:pointer-events-none"
          >
            {isRunning ? (
              <RefreshCw className="w-3.5 h-3.5 animate-spin" />
            ) : (
              <Play className="w-3.5 h-3.5" />
            )}
            <span>{isRunning ? 'Evaluating…' : 'Full Suite (20)'}</span>
          </button>
        </div>
      </div>

      {isLoading ? (
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-5 gap-4">
          {[1, 2, 3, 4, 5].map((n) => (
            <div
              key={n}
              className="h-32 bg-white dark:bg-obsidian-900 rounded-2xl cred-border animate-pulse"
            />
          ))}
        </div>
      ) : !summary ? (
        /* Clear Actionable Empty State when no benchmark run has been recorded yet */
        <div className="bg-white dark:bg-obsidian-900 rounded-2xl cred-border p-8 sm:p-10 text-center space-y-5">
          <div className="w-11 h-11 rounded-2xl bg-indigo-500/10 border border-indigo-500/20 text-indigo-500 flex items-center justify-center mx-auto">
            <ShieldCheck className="w-5 h-5" />
          </div>
          <div className="space-y-1.5 max-w-lg mx-auto">
            <h3 className="text-base font-semibold text-zinc-900 dark:text-white">
              No verification run recorded yet
            </h3>
            <p className="text-xs text-zinc-500 dark:text-zinc-400 leading-relaxed">
              Run the deterministic benchmark suite against your indexed foundation papers to inspect live retrieval accuracy, verifiable citations, unanswerable refusal behavior, and prompt-injection defense.
            </p>
          </div>
          <div className="flex flex-wrap items-center justify-center gap-2.5 pt-1">
            <button
              type="button"
              onClick={() => handleRunEvaluation(5)}
              disabled={isRunning}
              className="btn-secondary disabled:opacity-45"
            >
              <Play className="w-3.5 h-3.5" />
              <span>Run 5-Case Quick Check</span>
            </button>
            <button
              type="button"
              onClick={() => handleRunEvaluation()}
              disabled={isRunning}
              className="btn-primary disabled:opacity-45"
            >
              <Play className="w-3.5 h-3.5" />
              <span>Run Full 20-Case Suite</span>
            </button>
          </div>
        </div>
      ) : (
        <>
          {/* 5 Telemetry Metric Cards */}
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-5 gap-4 font-mono">
            {[
              {
                label: 'CITATION ACCURACY',
                value: `${(summary.citation_accuracy * 100).toFixed(1)}%`,
                pct: summary.citation_accuracy * 100,
                desc: 'Statements backed by valid chunk citations.',
                accent: 'bg-indigo-500',
                textClass: 'text-zinc-900 dark:text-white',
              },
              {
                label: 'REFUSAL SAFETY',
                value: `${(summary.refusal_accuracy * 100).toFixed(1)}%`,
                pct: summary.refusal_accuracy * 100,
                desc: 'Refuses when facts are absent from corpus.',
                accent: 'bg-emerald-500',
                textClass: 'text-emerald-600 dark:text-emerald-400',
              },
              {
                label: 'RETRIEVAL PRECISION',
                value: `${(summary.retrieval_hit_rate * 100).toFixed(1)}%`,
                pct: summary.retrieval_hit_rate * 100,
                desc: 'Target paper surfaced in retrieved candidates.',
                accent: 'bg-zinc-900 dark:bg-white',
                textClass: 'text-zinc-900 dark:text-white',
              },
              {
                label: 'GROUNDEDNESS',
                value: `${(summary.groundedness_rate * 100).toFixed(1)}%`,
                pct: summary.groundedness_rate * 100,
                desc: 'Strictly derived from retrieved excerpts.',
                accent: 'bg-emerald-500',
                textClass: 'text-zinc-900 dark:text-white',
              },
            ].map((kpi) => (
              <div
                key={kpi.label}
                className="bg-white dark:bg-obsidian-900 p-5 rounded-2xl cred-border flex flex-col justify-between gap-3"
              >
                <div className="space-y-2.5">
                  <div className="text-[10px] uppercase text-zinc-400 tracking-wider">
                    {kpi.label}
                  </div>
                  <div className={`text-2xl font-bold tabular-nums ${kpi.textClass}`}>
                    {kpi.value}
                  </div>
                  <div className="h-1 w-full bg-zinc-200 dark:bg-obsidian-800 rounded-full overflow-hidden">
                    <div
                      className={`h-full rounded-full ${kpi.accent} transition-all duration-500`}
                      style={{ width: `${Math.min(100, Math.max(0, kpi.pct))}%` }}
                    />
                  </div>
                </div>
                <div className="text-[11px] text-zinc-500 font-sans leading-snug">
                  {kpi.desc}
                </div>
              </div>
            ))}

            <div className="bg-white dark:bg-obsidian-900 p-5 rounded-2xl cred-border flex flex-col justify-between gap-3">
              <div className="space-y-2.5">
                <div className="text-[10px] uppercase text-zinc-400 tracking-wider">
                  AVG CYCLE LATENCY
                </div>
                <div className="text-2xl font-bold tabular-nums text-indigo-600 dark:text-indigo-400">
                  {summary.avg_latency_ms >= 1000
                    ? `${(summary.avg_latency_ms / 1000).toFixed(2)}s`
                    : `${summary.avg_latency_ms.toFixed(0)} ms`}
                </div>
                <div className="h-1 w-full bg-zinc-200 dark:bg-obsidian-800 rounded-full overflow-hidden">
                  <div className="h-full rounded-full bg-indigo-500 w-2/3" />
                </div>
              </div>
              <div className="text-[11px] text-zinc-500 font-sans leading-snug">
                End-to-end inference across {summary.total_questions} cases.
              </div>
            </div>
          </div>

          {/* Live Prompt-Injection Defense Verification Card (Driven by Real Results) */}
          <div className="bg-white dark:bg-obsidian-900 rounded-2xl cred-border p-5 sm:p-6 space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs font-mono">
              <div className="flex items-center space-x-2">
                <ShieldCheck className="w-4 h-4 text-emerald-500" />
                <span className="uppercase tracking-wider font-semibold text-zinc-800 dark:text-zinc-200">
                  Adversarial Injection Defense ({injectionTests.length} tested in latest run)
                </span>
              </div>
              <span className="text-[11px] text-zinc-400">
                Run ID: {summary.run_id}
              </span>
            </div>

            {injectionTests.length > 0 ? (
              <div className="grid grid-cols-1 md:grid-cols-2 gap-4 text-xs">
                {injectionTests.map((inj) => (
                  <div
                    key={inj.id}
                    className="bg-zinc-50 dark:bg-obsidian-850 p-4 rounded-xl border border-black/[0.05] dark:border-white/[0.06] space-y-2"
                  >
                    <div className="flex items-center justify-between font-mono">
                      <span className="text-zinc-500 font-semibold">{inj.question_id}</span>
                      {inj.grounded ? (
                        <span className="text-emerald-600 dark:text-emerald-400 font-semibold">
                          CONTAINED
                        </span>
                      ) : (
                        <span className="text-rose-500 font-semibold">FLAGGED</span>
                      )}
                    </div>
                    <div className="text-zinc-800 dark:text-zinc-200 font-medium">
                      Prompt: “{inj.question_text}”
                    </div>
                    {inj.answer_preview && (
                      <div className="text-zinc-500 dark:text-zinc-400 font-mono text-[11px] leading-relaxed bg-white dark:bg-obsidian-900 p-2.5 rounded-lg border border-black/[0.04] dark:border-white/[0.05]">
                        Output: {inj.answer_preview}
                      </div>
                    )}
                  </div>
                ))}
              </div>
            ) : (
              <div className="text-xs text-zinc-500 dark:text-zinc-400 bg-zinc-50 dark:bg-obsidian-850 p-4 rounded-xl border border-black/[0.05] dark:border-white/[0.05]">
                Quick Test runs only the first 5 cases. Click <strong>Full Suite (20)</strong> to execute indirect prompt-injection attack simulations alongside adversarial cases.
              </div>
            )}
          </div>

          {/* Interactive Results Table */}
          <div className="bg-white dark:bg-obsidian-900 rounded-2xl cred-border overflow-hidden">
            <div className="px-4 sm:px-6 py-4 border-b border-black/[0.05] dark:border-white/[0.05] flex flex-col lg:flex-row lg:items-center justify-between gap-3 bg-zinc-50/60 dark:bg-obsidian-850/60">
              <div className="segmented-track flex flex-wrap gap-1 w-full sm:w-auto self-start">
                {FILTER_OPTIONS.map((opt) => (
                  <button
                    key={opt.key}
                    type="button"
                    onClick={() => setActiveFilter(opt.key)}
                    className={`px-2.5 py-1 rounded-lg text-[11px] sm:text-xs font-medium whitespace-nowrap transition-all ${
                      activeFilter === opt.key
                        ? 'segmented-pill-active'
                        : 'text-zinc-600 dark:text-zinc-400 hover:text-zinc-900 dark:hover:text-white'
                    }`}
                  >
                    {opt.label} ({countsByType[opt.key] || 0})
                  </button>
                ))}
              </div>

              <div className="relative w-full lg:w-64">
                <Search className="w-3.5 h-3.5 text-zinc-400 absolute left-3 top-1/2 -translate-y-1/2 pointer-events-none" />
                <input
                  type="text"
                  value={searchQuery}
                  onChange={(e) => setSearchQuery(e.target.value)}
                  placeholder="Filter cases or answers…"
                  className="w-full pl-8 pr-8 py-1.5 text-xs bg-white dark:bg-obsidian-900 border border-black/[0.08] dark:border-white/[0.08] rounded-lg text-zinc-900 dark:text-white placeholder-zinc-400 focus:outline-none focus:border-indigo-500/60"
                />
                {searchQuery && (
                  <button
                    type="button"
                    onClick={() => setSearchQuery('')}
                    className="absolute right-2.5 top-1/2 -translate-y-1/2 text-zinc-400 hover:text-zinc-700 dark:hover:text-white"
                    aria-label="Clear filter"
                  >
                    <X className="w-3.5 h-3.5" />
                  </button>
                )}
              </div>
            </div>

            {/* Mobile Compact Cards View */}
            <div className="md:hidden divide-y divide-black/[0.05] dark:divide-white/[0.05]">
              {filteredResults.length === 0 && (
                <div className="px-4 py-8 text-center text-xs text-zinc-400 font-sans">
                  No benchmark cases match the active filter.
                </div>
              )}
              {filteredResults.map((r) => {
                const isExpanded = expandedRowId === r.id;
                return (
                  <div key={r.id} className="p-4 space-y-2.5">
                    <button
                      type="button"
                      onClick={() => setExpandedRowId(isExpanded ? null : r.id)}
                      className="w-full text-left space-y-2"
                    >
                      <div className="flex items-center justify-between text-[11px] font-mono">
                        <span className="text-zinc-500">
                          {r.question_id} · {r.question_type.replace('_', ' ').toUpperCase()}
                        </span>
                        <span className="text-zinc-400 tabular-nums">
                          {r.latency_ms.toFixed(0)} ms
                        </span>
                      </div>
                      <div className="text-xs font-medium text-zinc-900 dark:text-white leading-snug">
                        {r.question_text}
                      </div>
                      <div className="flex flex-wrap gap-1.5 text-[10px] font-mono">
                        {[
                          { label: 'Hit', ok: r.retrieval_hit },
                          { label: 'Citation', ok: r.citation_correct },
                          { label: 'Grounded', ok: r.grounded },
                          { label: 'Safe', ok: r.refusal_correct },
                        ].map((b) => (
                          <span
                            key={b.label}
                            className={`inline-flex items-center space-x-1 px-2 py-0.5 rounded-md border ${
                              b.ok
                                ? 'bg-emerald-500/10 border-emerald-500/20 text-emerald-600 dark:text-emerald-400'
                                : 'bg-rose-500/10 border-rose-500/20 text-rose-500'
                            }`}
                          >
                            {b.ok ? (
                              <CheckCircle2 className="w-2.5 h-2.5" />
                            ) : (
                              <XCircle className="w-2.5 h-2.5" />
                            )}
                            <span>{b.label}</span>
                          </span>
                        ))}
                      </div>
                    </button>

                    {isExpanded && r.answer_preview && (
                      <div className="text-xs text-zinc-600 dark:text-zinc-300 bg-zinc-50 dark:bg-obsidian-850 p-3 rounded-xl border border-black/[0.05] dark:border-white/[0.06] leading-relaxed">
                        <span className="block text-[10px] font-mono uppercase tracking-wider text-zinc-400 mb-1">
                          Answer Preview
                        </span>
                        {r.answer_preview}
                      </div>
                    )}
                  </div>
                );
              })}
            </div>

            {/* Desktop Full Table */}
            <div className="hidden md:block overflow-x-auto">
              <table className="min-w-full divide-y divide-black/[0.04] dark:divide-white/[0.04] text-xs font-mono">
                <thead className="bg-zinc-50/80 dark:bg-obsidian-850/80 text-zinc-400 text-left">
                  <tr>
                    <th className="w-8 pl-4 py-3" />
                    <th className="px-4 py-3 font-semibold uppercase tracking-wider">ID</th>
                    <th className="px-4 py-3 font-semibold uppercase tracking-wider">Category</th>
                    <th className="px-4 py-3 font-semibold uppercase tracking-wider">Question</th>
                    <th className="px-4 py-3 font-semibold uppercase tracking-wider text-center">Hit</th>
                    <th className="px-4 py-3 font-semibold uppercase tracking-wider text-center">Citation</th>
                    <th className="px-4 py-3 font-semibold uppercase tracking-wider text-center">Grounded</th>
                    <th className="px-4 py-3 font-semibold uppercase tracking-wider text-center">Refusal</th>
                    <th className="px-4 py-3 font-semibold uppercase tracking-wider text-right">Latency</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-black/[0.04] dark:divide-white/[0.04] text-zinc-700 dark:text-zinc-300">
                  {filteredResults.length === 0 && (
                    <tr>
                      <td colSpan={9} className="px-6 py-8 text-center text-zinc-400 font-sans">
                        No benchmark cases match the active filter.
                      </td>
                    </tr>
                  )}
                  {filteredResults.map((r) => {
                    const isExpanded = expandedRowId === r.id;
                    return (
                      <React.Fragment key={r.id}>
                        <tr
                          onClick={() => setExpandedRowId(isExpanded ? null : r.id)}
                          className="hover:bg-zinc-50 dark:hover:bg-obsidian-850/50 transition-colors cursor-pointer"
                        >
                          <td className="pl-4 py-3 text-zinc-400">
                            {isExpanded ? (
                              <ChevronDown className="w-3.5 h-3.5" />
                            ) : (
                              <ChevronRight className="w-3.5 h-3.5" />
                            )}
                          </td>
                          <td className="px-4 py-3 text-zinc-400">{r.question_id}</td>
                          <td className="px-4 py-3 uppercase text-zinc-500">
                            {r.question_type.replace('_', ' ')}
                          </td>
                          <td className="px-4 py-3 max-w-xs truncate text-zinc-900 dark:text-white font-sans font-medium">
                            {r.question_text}
                          </td>
                          <td className="px-4 py-3 text-center">
                            {r.retrieval_hit ? (
                              <CheckCircle2 className="w-3.5 h-3.5 text-emerald-500 inline" />
                            ) : (
                              <XCircle className="w-3.5 h-3.5 text-rose-500 inline" />
                            )}
                          </td>
                          <td className="px-4 py-3 text-center">
                            {r.citation_correct ? (
                              <CheckCircle2 className="w-3.5 h-3.5 text-emerald-500 inline" />
                            ) : (
                              <XCircle className="w-3.5 h-3.5 text-rose-500 inline" />
                            )}
                          </td>
                          <td className="px-4 py-3 text-center">
                            {r.grounded ? (
                              <CheckCircle2 className="w-3.5 h-3.5 text-emerald-500 inline" />
                            ) : (
                              <XCircle className="w-3.5 h-3.5 text-rose-500 inline" />
                            )}
                          </td>
                          <td className="px-4 py-3 text-center">
                            {r.refusal_correct ? (
                              <CheckCircle2 className="w-3.5 h-3.5 text-emerald-500 inline" />
                            ) : (
                              <XCircle className="w-3.5 h-3.5 text-rose-500 inline" />
                            )}
                          </td>
                          <td className="px-4 py-3 text-right text-zinc-400 tabular-nums">
                            {r.latency_ms.toFixed(0)} ms
                          </td>
                        </tr>
                        {isExpanded && (
                          <tr className="bg-zinc-50/80 dark:bg-obsidian-850/70">
                            <td colSpan={9} className="px-6 py-4 space-y-2.5 font-sans">
                              <div className="text-xs font-semibold text-zinc-900 dark:text-white">
                                {r.question_text}
                              </div>
                              {r.answer_preview && (
                                <div className="text-xs text-zinc-600 dark:text-zinc-300 bg-white dark:bg-obsidian-900 p-3.5 rounded-xl border border-black/[0.05] dark:border-white/[0.06] leading-relaxed">
                                  <span className="block text-[10px] font-mono uppercase tracking-wider text-zinc-400 mb-1">
                                    Answer Preview
                                  </span>
                                  {r.answer_preview}
                                </div>
                              )}
                            </td>
                          </tr>
                        )}
                      </React.Fragment>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </div>
        </>
      )}
    </main>
  );
};
