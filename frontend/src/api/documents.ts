import { DocumentItem, DocumentUploadResponse, IndexingStatusResponse } from '../types';
import { extractApiError } from './errors';

let cachedDocs: DocumentItem[] | null = null;
let cachedAt = 0;
let inflightDocsFetch: Promise<DocumentItem[]> | null = null;
const DOCS_CACHE_TTL_MS = 10_000;

export function invalidateDocumentsCache(): void {
  cachedDocs = null;
  cachedAt = 0;
}

function raceWithAbortSignal<T>(promise: Promise<T>, signal?: AbortSignal): Promise<T> {
  if (!signal) return promise;
  if (signal.aborted) {
    return Promise.reject(new DOMException('Aborted', 'AbortError'));
  }

  return new Promise<T>((resolve, reject) => {
    const onAbort = () => {
      reject(new DOMException('Aborted', 'AbortError'));
    };
    signal.addEventListener('abort', onAbort, { once: true });

    promise.then(
      (value) => {
        signal.removeEventListener('abort', onAbort);
        resolve(value);
      },
      (err) => {
        signal.removeEventListener('abort', onAbort);
        reject(err);
      }
    );
  });
}

export async function fetchDocuments(options?: {
  force?: boolean;
  signal?: AbortSignal;
}): Promise<DocumentItem[]> {
  if (options?.signal?.aborted) {
    throw new DOMException('Aborted', 'AbortError');
  }

  const force = options?.force ?? false;
  const now = Date.now();
  if (!force && cachedDocs && now - cachedAt < DOCS_CACHE_TTL_MS) {
    return cachedDocs;
  }

  if (force || !inflightDocsFetch) {
    const request = fetch('/documents', {
      headers: { Accept: 'application/json' },
    })
      .then(async (res) => {
        if (!res.ok) {
          const msg = await extractApiError(res, 'Failed to fetch documents');
          throw new Error(msg);
        }
        const data: DocumentItem[] = await res.json();
        cachedDocs = data;
        cachedAt = Date.now();
        return data;
      })
      .finally(() => {
        if (inflightDocsFetch === request) {
          inflightDocsFetch = null;
        }
      });

    inflightDocsFetch = request;
  }

  return raceWithAbortSignal(inflightDocsFetch, options?.signal);
}

export async function uploadDocument(file: File): Promise<DocumentUploadResponse> {
  const formData = new FormData();
  formData.append('file', file);

  const res = await fetch('/documents/upload', {
    method: 'POST',
    body: formData,
  });

  if (!res.ok) {
    const msg = await extractApiError(res, 'Upload failed');
    throw new Error(msg);
  }
  invalidateDocumentsCache();
  return res.json();
}

export async function reindexDocument(id: string): Promise<DocumentUploadResponse> {
  const res = await fetch(`/documents/${encodeURIComponent(id)}/reindex`, {
    method: 'POST',
  });
  if (!res.ok) {
    const msg = await extractApiError(res, 'Failed to reindex document');
    throw new Error(msg);
  }
  invalidateDocumentsCache();
  return res.json();
}

export async function getDocumentStatus(
  id: string,
  signal?: AbortSignal
): Promise<IndexingStatusResponse> {
  const res = await fetch(`/documents/${encodeURIComponent(id)}/status`, {
    headers: { Accept: 'application/json' },
    signal,
  });
  if (!res.ok) {
    const msg = await extractApiError(res, 'Failed to fetch indexing status');
    throw new Error(msg);
  }
  return res.json();
}

export async function deleteDocument(id: string): Promise<void> {
  const res = await fetch(`/documents/${encodeURIComponent(id)}`, { method: 'DELETE' });
  if (!res.ok) {
    const msg = await extractApiError(res, 'Failed to delete document');
    throw new Error(msg);
  }
  invalidateDocumentsCache();
}

export function subscribeToDocumentEvents(
  documentId: string,
  onStatus: (status: string, progress: number) => void,
  onComplete: () => void,
  onError: (err: string) => void
): () => void {
  let es: EventSource | null = new EventSource(`/documents/${encodeURIComponent(documentId)}/events`);
  let closed = false;
  let settled = false;
  let pollTimer: number | null = null;
  let transportErrors = 0;

  const cleanup = () => {
    closed = true;
    if (pollTimer !== null) {
      window.clearTimeout(pollTimer);
      pollTimer = null;
    }
    if (es) {
      es.close();
      es = null;
    }
  };

  const finishComplete = () => {
    if (closed || settled) return;
    settled = true;
    invalidateDocumentsCache();
    cleanup();
    onComplete();
  };

  const finishError = (msg: string) => {
    if (closed || settled) return;
    settled = true;
    invalidateDocumentsCache();
    cleanup();
    onError(msg);
  };

  const pollStatusFallback = async () => {
    if (closed || settled) return;
    try {
      const job = await getDocumentStatus(documentId);
      if (closed || settled) return;
      if (job.status === 'COMPLETED') {
        finishComplete();
        return;
      }
      if (job.status === 'FAILED') {
        finishError(job.error || 'Indexing failed');
        return;
      }
      onStatus(job.status, job.progress ?? 0);
      pollTimer = window.setTimeout(pollStatusFallback, 1000);
    } catch (err: unknown) {
      if (closed || settled) return;
      const msg = err instanceof Error ? err.message : 'Indexing status unavailable';
      finishError(msg);
    }
  };

  es.addEventListener('status', (e) => {
    if (closed || settled) return;
    transportErrors = 0;
    try {
      const data = JSON.parse((e as MessageEvent).data);
      onStatus(data.status, data.progress ?? 0);
    } catch {
      // ignore malformed event payload
    }
  });

  es.addEventListener('complete', () => {
    finishComplete();
  });

  es.addEventListener('error', (e: Event) => {
    if (closed || settled) return;

    // Server-emitted named SSE "error" event carries JSON data
    if (e instanceof MessageEvent && typeof e.data === 'string' && e.data.trim()) {
      try {
        const data = JSON.parse(e.data);
        finishError(data.error || 'Indexing failed');
        return;
      } catch {
        finishError('Indexing failed');
        return;
      }
    }

    // Native EventSource disconnect/network error (e.data is undefined)
    transportErrors += 1;
    if (transportErrors >= 2 || es?.readyState === EventSource.CLOSED) {
      if (es) {
        es.close();
        es = null;
      }
      void pollStatusFallback();
    }
  });

  return cleanup;
}

