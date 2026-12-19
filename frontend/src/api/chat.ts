import { EvidenceItem, Citation } from '../types';
import { extractApiError } from './errors';

export interface ChatStreamCallbacks {
  onRetrieval: (meta: {
    query: string;
    candidate_count: number;
    has_injection_warning: boolean;
  }) => void;
  onToken: (token: string) => void;
  onEvidence: (evidence: EvidenceItem[]) => void;
  onCitation: (citations: Citation[]) => void;
  onComplete: (data: {
    answer: string;
    evidence: EvidenceItem[];
    citations: Citation[];
    grounded: boolean;
    latency_ms: number;
    session_id: string;
    trace_id?: string | null;
  }) => void;
  onError: (error: string) => void;
}

export async function submitChatFeedback(
  traceId: string,
  value: 1 | -1,
  comment?: string
): Promise<void> {
  const res = await fetch('/chat/feedback', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      trace_id: traceId,
      name: 'user_feedback',
      value,
      comment,
    }),
  });
  if (!res.ok) {
    const msg = await extractApiError(res, 'Failed to record feedback');
    throw new Error(msg);
  }
}

function stripSingleLeadingSpace(value: string): string {
  return value.startsWith(' ') ? value.slice(1) : value;
}

export async function streamChat(
  message: string,
  sessionId?: string,
  topK: number = 10,
  callbacks?: Partial<ChatStreamCallbacks>,
  signal?: AbortSignal
): Promise<void> {
  let reader: ReadableStreamDefaultReader<Uint8Array> | null = null;
  let receivedTerminalEvent = false;

  const processBlock = (block: string) => {
    if (!block.trim()) return;

    let eventType = 'message';
    const dataLines: string[] = [];

    for (const line of block.split('\n')) {
      if (!line || line.startsWith(':')) continue;
      if (line.startsWith('event:')) {
        eventType = stripSingleLeadingSpace(line.slice(6)).trim() || 'message';
      } else if (line.startsWith('data:')) {
        dataLines.push(stripSingleLeadingSpace(line.slice(5)));
      }
    }

    if (dataLines.length === 0) return;
    const eventData = dataLines.join('\n').trim();
    if (!eventData) return;

    try {
      const parsed = JSON.parse(eventData);

      if (eventType === 'retrieval') {
        callbacks?.onRetrieval?.(parsed);
      } else if (eventType === 'token') {
        callbacks?.onToken?.(parsed.text || '');
      } else if (eventType === 'evidence') {
        callbacks?.onEvidence?.(parsed.evidence || []);
      } else if (eventType === 'citation') {
        callbacks?.onCitation?.(parsed.citations || []);
      } else if (eventType === 'complete') {
        receivedTerminalEvent = true;
        callbacks?.onComplete?.(parsed);
      } else if (eventType === 'error') {
        receivedTerminalEvent = true;
        callbacks?.onError?.(parsed.error || 'Chat processing error');
      }
    } catch {
      // Ignore malformed JSON chunks
    }
  };

  try {
    const res = await fetch('/chat', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Accept: 'text/event-stream',
      },
      body: JSON.stringify({
        message,
        session_id: sessionId,
        top_k: topK,
      }),
      signal,
    });

    if (!res.ok) {
      const msg = await extractApiError(res, 'Request failed');
      throw new Error(msg);
    }

    if (!res.body) {
      throw new Error('Response body is empty.');
    }

    reader = res.body.getReader();
    const decoder = new TextDecoder('utf-8');
    let buffer = '';
    let pendingCR = false;

    while (true) {
      const { value, done } = await reader.read();
      if (signal?.aborted) break;

      if (done) {
        const tail = (pendingCR ? '\r' : '') + decoder.decode();
        pendingCR = false;
        buffer += tail.replace(/\r\n?/g, '\n');
        if (buffer.trim()) {
          for (const block of buffer.split('\n\n')) {
            processBlock(block);
          }
          buffer = '';
        }
        break;
      }

      const decoded: string = (pendingCR ? '\r' : '') + decoder.decode(value, { stream: true });
      pendingCR = decoded.endsWith('\r');
      const normalized = (pendingCR ? decoded.slice(0, -1) : decoded).replace(/\r\n?/g, '\n');
      buffer += normalized;

      const blocks = buffer.split('\n\n');
      buffer = blocks.pop() ?? '';

      for (const block of blocks) {
        processBlock(block);
        if (signal?.aborted) break;
      }
    }

    if (!signal?.aborted && !receivedTerminalEvent) {
      callbacks?.onError?.('Stream ended unexpectedly before completion.');
    }
  } catch (err: unknown) {
    const isAbort =
      signal?.aborted ||
      (err instanceof DOMException && err.name === 'AbortError') ||
      (err instanceof Error && err.name === 'AbortError');
    if (isAbort) return;

    const msg = err instanceof Error ? err.message : 'Stream connection error';
    callbacks?.onError?.(msg || 'Stream connection error');
  } finally {
    if (reader) {
      if (signal?.aborted) {
        await reader.cancel().catch(() => {});
      }
      try {
        reader.releaseLock();
      } catch {
        // Ignore already released reader
      }
    }
  }
}

