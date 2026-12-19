import { EvaluationSummary } from '../types';
import { extractApiError } from './errors';

export async function fetchLatestEvaluation(
  signal?: AbortSignal
): Promise<EvaluationSummary | null> {
  const res = await fetch('/evaluation', {
    headers: { Accept: 'application/json' },
    signal,
  });
  if (!res.ok) {
    const msg = await extractApiError(res, 'Failed to fetch evaluation results');
    throw new Error(msg);
  }
  return res.json();
}

export async function runEvaluation(
  limit?: number,
  signal?: AbortSignal
): Promise<EvaluationSummary> {
  const url = limit ? `/evaluation/run?limit=${encodeURIComponent(String(limit))}` : '/evaluation/run';
  const res = await fetch(url, { method: 'POST', signal });
  if (!res.ok) {
    const msg = await extractApiError(res, 'Evaluation run failed');
    throw new Error(msg);
  }
  return res.json();
}

