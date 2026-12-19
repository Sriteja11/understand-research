import { Session, Message } from '../types';
import { extractApiError } from './errors';

export async function fetchSessions(signal?: AbortSignal): Promise<Session[]> {
  const res = await fetch('/sessions', {
    headers: { Accept: 'application/json' },
    signal,
  });
  if (!res.ok) {
    const msg = await extractApiError(res, 'Failed to fetch sessions');
    throw new Error(msg);
  }
  return res.json();
}

export async function createSession(
  title: string = 'New Research Session',
  signal?: AbortSignal
): Promise<Session> {
  const res = await fetch('/sessions', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
    body: JSON.stringify({ title }),
    signal,
  });
  if (!res.ok) {
    const msg = await extractApiError(res, 'Failed to create session');
    throw new Error(msg);
  }
  return res.json();
}

export async function fetchSession(
  id: string,
  signal?: AbortSignal
): Promise<{ id: string; title: string; messages: Message[] }> {
  const res = await fetch(`/sessions/${encodeURIComponent(id)}`, {
    headers: { Accept: 'application/json' },
    signal,
  });
  if (!res.ok) {
    const msg = await extractApiError(res, 'Failed to load session');
    throw new Error(msg);
  }
  const data = await res.json();
  const formattedMessages: Message[] = (data.messages || []).map((m: Record<string, unknown>) => {
    let meta: Record<string, unknown> = {};
    if (typeof m.metadata_json === 'string' && m.metadata_json) {
      try {
        meta = JSON.parse(m.metadata_json);
      } catch {
        // ignore invalid metadata JSON
      }
    }
    return {
      id: String(m.id ?? ''),
      role: (m.role === 'user' ? 'user' : 'assistant') as 'user' | 'assistant',
      content: String(m.content ?? ''),
      evidence: Array.isArray(meta.evidence) ? meta.evidence : [],
      citations: Array.isArray(meta.citations) ? meta.citations : [],
      grounded: meta.grounded !== undefined ? Boolean(meta.grounded) : true,
      latency_ms: typeof meta.latency_ms === 'number' ? meta.latency_ms : undefined,
      trace_id: typeof meta.trace_id === 'string' ? meta.trace_id : null,
    };
  });
  return { id: data.id, title: data.title, messages: formattedMessages };
}

export async function deleteSession(id: string): Promise<void> {
  const res = await fetch(`/sessions/${encodeURIComponent(id)}`, { method: 'DELETE' });
  if (!res.ok) {
    const msg = await extractApiError(res, 'Failed to delete session');
    throw new Error(msg);
  }
}

