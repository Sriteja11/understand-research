import React, { useState, useEffect, useRef, useMemo, useCallback } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  Upload,
  FileText,
  CheckCircle2,
  AlertCircle,
  Loader2,
  Trash2,
  Search,
  X,
  ArrowRight,
  LayoutGrid,
  List,
  RotateCw
} from 'lucide-react';
import { DocumentItem } from '../types';
import {
  fetchDocuments,
  uploadDocument,
  reindexDocument,
  deleteDocument,
  subscribeToDocumentEvents,
} from '../api/documents';
import { getPaperDisplayInfo } from '../utils/papers';

type FilterType = 'all' | 'seed' | 'uploaded';
type ViewLayout = 'cards' | 'table';

const TERMINAL_STATUSES = new Set(['COMPLETED', 'FAILED']);

export const DocumentsPage: React.FC = () => {
  const [documents, setDocuments] = useState<DocumentItem[]>([]);
  const [isLoading, setIsLoading] = useState<boolean>(true);
  const [isUploading, setIsUploading] = useState<boolean>(false);
  const [isDragging, setIsDragging] = useState<boolean>(false);
  const [uploadError, setUploadError] = useState<string | null>(null);
  const [toastMsg, setToastMsg] = useState<string | null>(null);
  const [filterType, setFilterType] = useState<FilterType>('all');
  const [viewLayout, setViewLayout] = useState<ViewLayout>('cards');
  const [searchQuery, setSearchQuery] = useState<string>('');
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);

  const fileInputRef = useRef<HTMLInputElement>(null);
  const activeSubsRef = useRef<Map<string, () => void>>(new Map());
  const toastTimerRef = useRef<number | null>(null);
  const dragDepthRef = useRef<number>(0);
  const isMountedRef = useRef<boolean>(true);
  const navigate = useNavigate();

  const notifyCorpusUpdated = useCallback((docs: DocumentItem[]) => {
    window.dispatchEvent(new CustomEvent('ur-corpus-updated', { detail: docs }));
  }, []);

  const showToast = useCallback((msg: string) => {
    setToastMsg(msg);
    if (toastTimerRef.current !== null) {
      window.clearTimeout(toastTimerRef.current);
    }
    toastTimerRef.current = window.setTimeout(() => {
      toastTimerRef.current = null;
      if (isMountedRef.current) setToastMsg(null);
    }, 2400);
  }, []);

  const unsubscribeDoc = useCallback((documentId: string) => {
    const unsub = activeSubsRef.current.get(documentId);
    if (unsub) {
      unsub();
      activeSubsRef.current.delete(documentId);
    }
  }, []);

  const watchDocumentProgress = useCallback(
    (documentId: string, displayFilename: string) => {
      if (activeSubsRef.current.has(documentId)) return;

      const unsub = subscribeToDocumentEvents(
        documentId,
        (status, progress) => {
          if (!isMountedRef.current) return;
          setDocuments((prev) =>
            prev.map((d) => (d.id === documentId ? { ...d, status, progress } : d))
          );
        },
        () => {
          activeSubsRef.current.delete(documentId);
          if (!isMountedRef.current) return;
          setDocuments((prev) => {
            const next = prev.map((d) =>
              d.id === documentId
                ? { ...d, status: 'COMPLETED', progress: 100, error: null }
                : d
            );
            notifyCorpusUpdated(next);
            return next;
          });
          showToast(`Indexed ${displayFilename}`);
        },
        (err) => {
          activeSubsRef.current.delete(documentId);
          if (!isMountedRef.current) return;
          setDocuments((prev) => {
            const next = prev.map((d) =>
              d.id === documentId ? { ...d, status: 'FAILED', error: err } : d
            );
            notifyCorpusUpdated(next);
            return next;
          });
          setUploadError(err);
        }
      );

      activeSubsRef.current.set(documentId, unsub);
    },
    [notifyCorpusUpdated, showToast]
  );

  const loadDocuments = useCallback(
    async (options?: { force?: boolean; signal?: AbortSignal }) => {
      try {
        const list = await fetchDocuments({
          force: options?.force ?? true,
          signal: options?.signal,
        });
        if (!isMountedRef.current || options?.signal?.aborted) return;

        setDocuments(list);
        notifyCorpusUpdated(list);

        // Resume SSE tracking for any documents currently indexing
        for (const doc of list) {
          if (!TERMINAL_STATUSES.has(doc.status)) {
            watchDocumentProgress(doc.id, doc.filename);
          }
        }
      } catch {
        // ignore offline or aborted fetch
      } finally {
        if (isMountedRef.current && !options?.signal?.aborted) {
          setIsLoading(false);
        }
      }
    },
    [notifyCorpusUpdated, watchDocumentProgress]
  );

  useEffect(() => {
    isMountedRef.current = true;
    const controller = new AbortController();
    void loadDocuments({ force: false, signal: controller.signal });

    return () => {
      isMountedRef.current = false;
      controller.abort();
      if (toastTimerRef.current !== null) {
        window.clearTimeout(toastTimerRef.current);
        toastTimerRef.current = null;
      }
      for (const unsub of activeSubsRef.current.values()) {
        unsub();
      }
      activeSubsRef.current.clear();
    };
  }, [loadDocuments]);

  const handleFileUpload = async (files: FileList | null) => {
    if (!files || files.length === 0 || isUploading) return;
    const file = files[0];
    setUploadError(null);
    setIsUploading(true);
    showToast(`Uploading ${file.name}…`);

    try {
      const res = await uploadDocument(file);
      if (!isMountedRef.current) return;

      await loadDocuments({ force: true });
      if (!isMountedRef.current) return;

      if (res.duplicate && res.status === 'COMPLETED') {
        showToast(res.message || `${res.filename} is already indexed`);
      } else if (res.status === 'FAILED') {
        setUploadError(res.message || 'Document indexing failed');
      } else {
        watchDocumentProgress(res.document_id, res.filename || file.name);
        if (res.duplicate) {
          showToast(res.message || `Tracking existing job for ${res.filename}`);
        }
      }
    } catch (err: unknown) {
      if (isMountedRef.current) {
        const msg = err instanceof Error ? err.message : 'File upload failed';
        setUploadError(msg || 'File upload failed');
      }
    } finally {
      if (isMountedRef.current) {
        setIsUploading(false);
        if (fileInputRef.current) fileInputRef.current.value = '';
      }
    }
  };

  const handleReindex = async (doc: DocumentItem) => {
    setUploadError(null);
    unsubscribeDoc(doc.id);
    try {
      setDocuments((prev) =>
        prev.map((d) =>
          d.id === doc.id ? { ...d, status: 'QUEUED', progress: 0, error: null } : d
        )
      );
      await reindexDocument(doc.id);
      if (!isMountedRef.current) return;
      showToast(`Re-indexing ${doc.filename}…`);
      watchDocumentProgress(doc.id, doc.filename);
    } catch (err: unknown) {
      if (!isMountedRef.current) return;
      const msg = err instanceof Error ? err.message : 'Could not re-index document';
      setUploadError(msg);
      await loadDocuments({ force: true });
    }
  };

  const handleDelete = async (id: string) => {
    unsubscribeDoc(id);
    try {
      await deleteDocument(id);
      if (!isMountedRef.current) return;
      setDocuments((prev) => {
        const next = prev.filter((d) => d.id !== id);
        notifyCorpusUpdated(next);
        return next;
      });
      setConfirmDeleteId(null);
      showToast('Document removed');
    } catch {
      if (isMountedRef.current) {
        showToast('Could not remove document');
      }
    }
  };

  const handleQueryPaper = (doc: DocumentItem) => {
    const info = getPaperDisplayInfo(doc.filename);
    const query =
      info.meta?.suggestedQuery ||
      `Summarize the key findings and methodology of "${info.title}".`;
    navigate('/chat', { state: { prefillQuery: query } });
  };

  const formatBytes = (bytes: number) => {
    if (bytes === 0) return '0 B';
    const k = 1024;
    const sizes = ['B', 'KB', 'MB', 'GB'];
    const i = Math.floor(Math.log(bytes) / Math.log(k));
    return `${parseFloat((bytes / Math.pow(k, i)).toFixed(1))} ${sizes[i]}`;
  };

  const seedCount = useMemo(() => documents.filter((d) => d.is_seed).length, [documents]);
  const uploadedCount = useMemo(() => documents.filter((d) => !d.is_seed).length, [documents]);

  const filteredDocuments = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    return documents.filter((doc) => {
      if (filterType === 'seed' && !doc.is_seed) return false;
      if (filterType === 'uploaded' && doc.is_seed) return false;
      if (!q) return true;
      const info = getPaperDisplayInfo(doc.filename);
      return (
        doc.filename.toLowerCase().includes(q) ||
        info.title.toLowerCase().includes(q) ||
        (info.meta?.authors || '').toLowerCase().includes(q) ||
        (info.meta?.categoryLabel || '').toLowerCase().includes(q)
      );
    });
  }, [documents, filterType, searchQuery]);

  return (
    <main
      className="max-w-7xl w-full mx-auto px-4 sm:px-6 py-8 sm:py-10 space-y-6 font-sans relative flex-1"
      onDragEnter={(e) => {
        if (e.dataTransfer.types.includes('Files')) {
          e.preventDefault();
          dragDepthRef.current += 1;
          setIsDragging(true);
        }
      }}
      onDragOver={(e) => {
        if (e.dataTransfer.types.includes('Files')) {
          e.preventDefault();
        }
      }}
      onDragLeave={(e) => {
        if (e.dataTransfer.types.includes('Files')) {
          dragDepthRef.current = Math.max(0, dragDepthRef.current - 1);
          if (dragDepthRef.current === 0) {
            setIsDragging(false);
          }
        }
      }}
      onDrop={(e) => {
        e.preventDefault();
        dragDepthRef.current = 0;
        setIsDragging(false);
        void handleFileUpload(e.dataTransfer.files);
      }}
    >
      {/* Full-View Drag Overlay */}
      {isDragging && (
        <div className="fixed inset-0 top-14 bg-indigo-500/10 dark:bg-indigo-500/15 backdrop-blur-sm z-40 flex items-center justify-center p-6 pointer-events-none">
          <div className="bg-white dark:bg-obsidian-900 border-2 border-dashed border-indigo-500 rounded-2xl px-8 py-10 text-center space-y-2 shadow-2xl">
            <Upload className="w-8 h-8 text-indigo-500 mx-auto" />
            <div className="text-sm font-semibold text-zinc-900 dark:text-white">
              Drop PDF, Markdown, or Text file to index
            </div>
            <div className="text-xs text-zinc-500">
              Automatically parsed into searchable page-anchored sections
            </div>
          </div>
        </div>
      )}

      {/* Toast */}
      {toastMsg && (
        <div className="fixed top-16 left-1/2 transform -translate-x-1/2 z-50 bg-zinc-900 dark:bg-white text-white dark:text-zinc-950 px-4 py-2 rounded-xl text-xs font-mono shadow-xl pointer-events-none flex items-center space-x-2 animate-fadeIn">
          <span className="w-1.5 h-1.5 rounded-full bg-emerald-500" />
          <span>{toastMsg}</span>
        </div>
      )}

      {/* Header & Ingestion CTA */}
      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4">
        <div>
          <h2 className="text-xl font-semibold tracking-tight text-zinc-900 dark:text-white">
            Paper Library
          </h2>
          <p className="text-xs text-zinc-500 dark:text-zinc-400 mt-1">
            All indexed research documents available for citation-grounded interrogation. Drop any PDF, MD, or TXT file here to add it.
          </p>
        </div>

        <button
          type="button"
          onClick={() => fileInputRef.current?.click()}
          disabled={isUploading}
          className="btn-primary shrink-0 disabled:opacity-50"
        >
          {isUploading ? (
            <Loader2 className="w-3.5 h-3.5 animate-spin" />
          ) : (
            <Upload className="w-3.5 h-3.5" />
          )}
          <span>{isUploading ? 'Uploading…' : 'Upload Document'}</span>
        </button>

        <input
          type="file"
          ref={fileInputRef}
          onChange={(e) => handleFileUpload(e.target.files)}
          accept=".pdf,.txt,.md"
          className="hidden"
        />
      </div>

      {uploadError && (
        <div className="bg-rose-500/10 border border-rose-500/30 text-rose-700 dark:text-rose-300 px-4 py-3 rounded-xl text-xs font-mono flex items-center justify-between gap-2 animate-fadeIn">
          <div className="flex items-center space-x-2">
            <AlertCircle className="w-4 h-4 shrink-0" />
            <span>{uploadError}</span>
          </div>
          <button
            type="button"
            onClick={() => setUploadError(null)}
            className="p-1 hover:opacity-75"
            aria-label="Dismiss error"
          >
            <X className="w-3.5 h-3.5" />
          </button>
        </div>
      )}

      {/* Unified Filter, Search & Layout Controls */}
      <div className="flex flex-col md:flex-row md:items-center justify-between gap-3">
        <div className="segmented-track overflow-x-auto no-scrollbar self-start">
          <button
            type="button"
            onClick={() => setFilterType('all')}
            className={`px-3 py-1.5 rounded-lg text-xs font-medium whitespace-nowrap transition-all ${
              filterType === 'all'
                ? 'segmented-pill-active'
                : 'text-zinc-600 dark:text-zinc-400 hover:text-zinc-900 dark:hover:text-white'
            }`}
          >
            All ({documents.length})
          </button>
          <button
            type="button"
            onClick={() => setFilterType('seed')}
            className={`px-3 py-1.5 rounded-lg text-xs font-medium whitespace-nowrap transition-all ${
              filterType === 'seed'
                ? 'segmented-pill-active'
                : 'text-zinc-600 dark:text-zinc-400 hover:text-zinc-900 dark:hover:text-white'
            }`}
          >
            Foundation ({seedCount})
          </button>
          <button
            type="button"
            onClick={() => setFilterType('uploaded')}
            className={`px-3 py-1.5 rounded-lg text-xs font-medium whitespace-nowrap transition-all ${
              filterType === 'uploaded'
                ? 'segmented-pill-active'
                : 'text-zinc-600 dark:text-zinc-400 hover:text-zinc-900 dark:hover:text-white'
            }`}
          >
            Uploaded ({uploadedCount})
          </button>
        </div>

        <div className="flex items-center gap-2.5">
          <div className="relative flex-1 sm:w-64">
            <Search className="w-3.5 h-3.5 text-zinc-400 absolute left-3 top-1/2 -translate-y-1/2 pointer-events-none" />
            <input
              type="text"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder="Search title, author, filename…"
              className="w-full pl-8 pr-8 py-2 text-xs bg-white dark:bg-obsidian-900 border border-black/[0.08] dark:border-white/[0.08] rounded-xl text-zinc-900 dark:text-white placeholder-zinc-400 focus:outline-none focus:border-indigo-500/60"
            />
            {searchQuery && (
              <button
                type="button"
                onClick={() => setSearchQuery('')}
                className="absolute right-2.5 top-1/2 -translate-y-1/2 text-zinc-400 hover:text-zinc-700 dark:hover:text-white"
                aria-label="Clear search"
              >
                <X className="w-3.5 h-3.5" />
              </button>
            )}
          </div>

          <div className="segmented-track shrink-0" role="group" aria-label="View layout">
            <button
              type="button"
              onClick={() => setViewLayout('cards')}
              className={`p-1.5 rounded-lg transition-all ${
                viewLayout === 'cards'
                  ? 'segmented-pill-active'
                  : 'text-zinc-500 dark:text-zinc-400 hover:text-zinc-900 dark:hover:text-white'
              }`}
              aria-label="Card grid view"
              title="Card view"
            >
              <LayoutGrid className="w-3.5 h-3.5" />
            </button>
            <button
              type="button"
              onClick={() => setViewLayout('table')}
              className={`p-1.5 rounded-lg transition-all ${
                viewLayout === 'table'
                  ? 'segmented-pill-active'
                  : 'text-zinc-500 dark:text-zinc-400 hover:text-zinc-900 dark:hover:text-white'
              }`}
              aria-label="Table view"
              title="Table view"
            >
              <List className="w-3.5 h-3.5" />
            </button>
          </div>
        </div>
      </div>

      {/* Loading Skeleton */}
      {isLoading ? (
        <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-5">
          {[1, 2, 3].map((n) => (
            <div
              key={n}
              className="h-52 bg-white dark:bg-obsidian-900 rounded-2xl p-6 cred-border animate-pulse"
            />
          ))}
        </div>
      ) : filteredDocuments.length === 0 ? (
        <div className="bg-white dark:bg-obsidian-900 rounded-2xl cred-border p-12 text-center space-y-3">
          <FileText className="w-8 h-8 text-zinc-400 mx-auto" />
          <div className="text-sm font-medium text-zinc-900 dark:text-white">
            {documents.length === 0 ? 'Your library is empty' : 'No matching documents'}
          </div>
          <p className="text-xs text-zinc-500 max-w-sm mx-auto">
            {documents.length === 0
              ? 'Upload a PDF, Markdown, or plain-text research paper to start asking citation-grounded questions.'
              : 'Try adjusting your filter or search query.'}
          </p>
        </div>
      ) : viewLayout === 'cards' ? (
        /* Unified Document Cards Grid */
        <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-5">
          {filteredDocuments.map((doc) => {
            const info = getPaperDisplayInfo(doc.filename);
            const isConfirming = confirmDeleteId === doc.id;
            const isReady = doc.status === 'COMPLETED';
            const isFailed = doc.status === 'FAILED';

            return (
              <div
                key={doc.id}
                className="bg-white dark:bg-obsidian-900 rounded-2xl p-6 cred-border flex flex-col justify-between space-y-5 hover:border-black/20 dark:hover:border-white/20 transition-all"
              >
                <div className="space-y-3">
                  <div className="flex items-center justify-between text-[11px] font-mono text-zinc-400">
                    <span className="px-2 py-0.5 rounded bg-zinc-100 dark:bg-obsidian-800 border border-black/[0.04] dark:border-white/[0.05] text-zinc-600 dark:text-zinc-300">
                      {info.meta ? info.meta.year : doc.file_type.replace('.', '').toUpperCase()}
                    </span>
                    <span>
                      {info.meta ? info.meta.pages : formatBytes(doc.file_size)}
                    </span>
                  </div>

                  <div>
                    <h3 className="text-sm font-semibold text-zinc-900 dark:text-white tracking-tight leading-snug">
                      {info.title}
                    </h3>
                    <p className="text-xs text-zinc-500 mt-1">
                      {info.meta ? info.meta.authors : doc.filename}
                    </p>
                  </div>

                  <p className="text-xs text-zinc-600 dark:text-zinc-400 leading-relaxed font-sans">
                    {info.meta
                      ? info.meta.summary
                      : `Uploaded document (${formatBytes(doc.file_size)}). Indexed with page-level vector retrieval anchors.`}
                  </p>

                  {!isReady && !isFailed && (
                    <div className="space-y-1 pt-1">
                      <div className="flex items-center justify-between text-[11px] font-mono text-indigo-500">
                        <span>{doc.status === 'QUEUED' ? 'Queued…' : 'Indexing…'}</span>
                        <span>{doc.progress ?? 0}%</span>
                      </div>
                      <div className="h-1.5 w-full bg-zinc-200 dark:bg-obsidian-800 rounded-full overflow-hidden">
                        <div
                          className="h-full bg-indigo-500 rounded-full transition-all duration-300"
                          style={{ width: `${Math.max(8, doc.progress ?? 10)}%` }}
                        />
                      </div>
                    </div>
                  )}
                </div>

                <div className="pt-3.5 border-t border-black/[0.05] dark:border-white/[0.05] flex items-center justify-between gap-2 text-xs">
                  <div className="flex items-center space-x-2">
                    {isReady && (
                      <span className="inline-flex items-center space-x-1 text-emerald-600 dark:text-emerald-400 font-mono text-[11px] font-medium">
                        <CheckCircle2 className="w-3.5 h-3.5" />
                        <span>Indexed</span>
                      </span>
                    )}
                    {isFailed && (
                      <span
                        className="inline-flex items-center space-x-1 text-rose-500 font-mono text-[11px] font-medium"
                        title={doc.error || 'Indexing error'}
                      >
                        <AlertCircle className="w-3.5 h-3.5" />
                        <span>Failed</span>
                      </span>
                    )}
                    {!isReady && !isFailed && (
                      <span className="inline-flex items-center space-x-1 text-zinc-400 font-mono text-[11px]">
                        <Loader2 className="w-3 h-3 animate-spin" />
                        <span>Processing</span>
                      </span>
                    )}
                  </div>

                  <div className="flex items-center space-x-1.5">
                    {isConfirming ? (
                      <>
                        <button
                          type="button"
                          onClick={() => handleDelete(doc.id)}
                          className="px-2 py-1 rounded-md bg-rose-600 hover:bg-rose-700 text-white text-[11px] font-medium transition-colors"
                        >
                          Remove
                        </button>
                        <button
                          type="button"
                          onClick={() => setConfirmDeleteId(null)}
                          className="btn-ghost py-1 px-2 text-[11px]"
                        >
                          Cancel
                        </button>
                      </>
                    ) : (
                      <>
                        <button
                          type="button"
                          onClick={() => setConfirmDeleteId(doc.id)}
                          className="btn-ghost p-1.5 text-zinc-400 hover:text-rose-500"
                          aria-label={`Remove ${info.title}`}
                          title="Remove from library"
                        >
                          <Trash2 className="w-3.5 h-3.5" />
                        </button>

                        {isFailed && (
                          <button
                            type="button"
                            onClick={() => void handleReindex(doc)}
                            className="btn-secondary py-1.5 px-2.5 text-xs"
                            title="Retry indexing"
                          >
                            <RotateCw className="w-3 h-3" />
                            <span>Retry</span>
                          </button>
                        )}

                        {isReady && (
                          <button
                            type="button"
                            onClick={() => handleQueryPaper(doc)}
                            className="btn-secondary py-1.5 px-2.5 text-xs"
                          >
                            <span>Ask</span>
                            <ArrowRight className="w-3 h-3" />
                          </button>
                        )}
                      </>
                    )}
                  </div>
                </div>
              </div>
            );
          })}
        </div>
      ) : (
        /* Compact Registry Table View */
        <div className="bg-white dark:bg-obsidian-900 rounded-2xl cred-border overflow-hidden">
          <div className="overflow-x-auto">
            <table className="min-w-full divide-y divide-black/[0.05] dark:divide-white/[0.05] text-xs font-mono">
              <thead className="bg-zinc-50/80 dark:bg-obsidian-850/80 text-zinc-400 text-left">
                <tr>
                  <th className="px-4 sm:px-5 py-3 font-semibold uppercase tracking-wider">Document</th>
                  <th className="hidden md:table-cell px-5 py-3 font-semibold uppercase tracking-wider">Type</th>
                  <th className="hidden sm:table-cell px-5 py-3 font-semibold uppercase tracking-wider">Size</th>
                  <th className="hidden lg:table-cell px-5 py-3 font-semibold uppercase tracking-wider">Source</th>
                  <th className="px-4 sm:px-5 py-3 font-semibold uppercase tracking-wider">Status</th>
                  <th className="px-4 sm:px-5 py-3 font-semibold uppercase tracking-wider text-right">Actions</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-black/[0.04] dark:divide-white/[0.04] text-zinc-700 dark:text-zinc-300">
                {filteredDocuments.map((doc) => {
                  const info = getPaperDisplayInfo(doc.filename);
                  const isConfirming = confirmDeleteId === doc.id;
                  return (
                    <tr
                      key={doc.id}
                      className="hover:bg-zinc-50 dark:hover:bg-obsidian-850/50 transition-colors"
                    >
                      <td className="px-4 sm:px-5 py-3.5 font-sans max-w-[170px] sm:max-w-sm">
                        <div className="font-semibold text-zinc-900 dark:text-white truncate">
                          {info.title}
                        </div>
                        <div className="text-[11px] font-mono text-zinc-400 truncate">
                          {doc.filename}
                        </div>
                      </td>
                      <td className="hidden md:table-cell px-5 py-3.5 text-zinc-500 uppercase">
                        {doc.file_type.replace('.', '')}
                      </td>
                      <td className="hidden sm:table-cell px-5 py-3.5 text-zinc-500 tabular-nums">
                        {formatBytes(doc.file_size)}
                      </td>
                      <td className="hidden lg:table-cell px-5 py-3.5">
                        {doc.is_seed ? (
                          <span className="text-indigo-500 font-medium">Foundation</span>
                        ) : (
                          <span className="text-zinc-400">Uploaded</span>
                        )}
                      </td>
                      <td className="px-4 sm:px-5 py-3.5">
                        {doc.status === 'COMPLETED' && (
                          <span className="inline-flex items-center space-x-1 text-emerald-500 font-medium">
                            <CheckCircle2 className="w-3.5 h-3.5" />
                            <span className="hidden sm:inline">Indexed</span>
                          </span>
                        )}
                        {doc.status === 'FAILED' && (
                          <span
                            className="inline-flex items-center space-x-1 text-rose-500 font-medium"
                            title={doc.error || 'Parsing error'}
                          >
                            <AlertCircle className="w-3.5 h-3.5" />
                            <span className="hidden sm:inline">Failed</span>
                          </span>
                        )}
                        {doc.status !== 'COMPLETED' && doc.status !== 'FAILED' && (
                          <div className="flex items-center space-x-1.5 text-zinc-400">
                            <Loader2 className="w-3.5 h-3.5 animate-spin" />
                            <span>{doc.progress || 0}%</span>
                          </div>
                        )}
                      </td>
                      <td className="px-4 sm:px-5 py-3.5 text-right whitespace-nowrap">
                        <div className="inline-flex items-center space-x-1.5">
                          {doc.status === 'COMPLETED' && (
                            <button
                              type="button"
                              onClick={() => handleQueryPaper(doc)}
                              className="btn-secondary py-1 px-2 text-[11px] font-sans"
                            >
                              Ask
                            </button>
                          )}
                          {doc.status === 'FAILED' && (
                            <button
                              type="button"
                              onClick={() => void handleReindex(doc)}
                              className="btn-secondary py-1 px-2 text-[11px] font-sans"
                              title="Retry indexing"
                            >
                              Retry
                            </button>
                          )}
                          {isConfirming ? (
                            <>
                              <button
                                type="button"
                                onClick={() => handleDelete(doc.id)}
                                className="px-2 py-1 rounded bg-rose-600 text-white text-[11px] font-sans font-medium"
                              >
                                Confirm
                              </button>
                              <button
                                type="button"
                                onClick={() => setConfirmDeleteId(null)}
                                className="btn-ghost py-1 px-1.5 text-[11px] font-sans"
                              >
                                Cancel
                              </button>
                            </>
                          ) : (
                            <button
                              type="button"
                              onClick={() => setConfirmDeleteId(doc.id)}
                              className="btn-ghost p-1.5 text-zinc-400 hover:text-rose-500"
                              aria-label={`Remove ${info.title}`}
                              title="Remove"
                            >
                              <Trash2 className="w-3.5 h-3.5" />
                            </button>
                          )}
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </main>
  );
};
