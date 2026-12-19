/**
 * Extract a human-readable error message from a failed FastAPI / HTTP Response.
 * Handles string `detail`, FastAPI 422 validation error arrays, and plain-text payloads.
 */
export async function extractApiError(res: Response, fallback: string): Promise<string> {
  const rawText = await res.text().catch(() => '');
  if (rawText) {
    try {
      const parsed = JSON.parse(rawText);
      const detail = parsed?.detail ?? parsed?.error ?? parsed?.message;
      if (typeof detail === 'string' && detail.trim()) {
        return detail;
      }
      if (Array.isArray(detail) && detail.length > 0) {
        const messages = detail
          .map((item: unknown) => {
            if (typeof item === 'string') return item;
            if (item && typeof item === 'object') {
              const rec = item as { msg?: unknown; loc?: unknown };
              const msg = typeof rec.msg === 'string' ? rec.msg : JSON.stringify(item);
              if (Array.isArray(rec.loc) && rec.loc.length > 0) {
                const field = String(rec.loc[rec.loc.length - 1]);
                return `${field}: ${msg}`;
              }
              return msg;
            }
            return String(item);
          })
          .filter(Boolean);
        if (messages.length > 0) {
          return messages.join('; ');
        }
      }
      if (detail && typeof detail === 'object') {
        return JSON.stringify(detail);
      }
    } catch {
      const trimmed = rawText.trim();
      if (trimmed && !trimmed.startsWith('<')) {
        return trimmed.slice(0, 240);
      }
    }
  }
  return res.statusText ? `${fallback} (${res.status} ${res.statusText})` : `${fallback} (${res.status})`;
}
