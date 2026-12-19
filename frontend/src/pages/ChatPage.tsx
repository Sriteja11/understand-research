import React, { useState, useEffect, useRef, useMemo, useCallback } from 'react';
import { useParams, useNavigate, useLocation } from 'react-router-dom';
import {
  Plus,
  Trash2,
  ChevronDown,
  Copy,
  Check,
  PanelLeftClose,
  PanelLeft,
  Search,
  Square,
  X,
  ArrowDown,
  ArrowUp,
  SlidersHorizontal,
  FileText,
  Sparkles,
} from 'lucide-react';
import { Message, Session, EvidenceItem, DocumentItem, AudioTranscriptionResponse } from '../types';
import { fetchSessions, createSession, fetchSession, deleteSession } from '../api/sessions';
import { fetchDocuments } from '../api/documents';
import { streamChat, submitChatFeedback } from '../api/chat';
import { AudioInput } from '../components/AudioInput';
import { ChatMessageItem } from '../components/ChatMessageItem';
import { INLINE_CITATION_REGEX } from '../utils/markdown';
import { SEED_PAPERS_META, getPaperDisplayInfo, formatShortDate } from '../utils/papers';

type ReadingViewMode = 'clean' | 'sources';

function getDepthLabel(k: number): string {
  if (k <= 6) return 'Focused';
  if (k <= 14) return 'Balanced';
  return 'Comprehensive';
}

async function copyTextSafely(text: string): Promise<boolean> {
  if (navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      // Fallback below
    }
  }
  try {
    const el = document.createElement('textarea');
    el.value = text;
    el.setAttribute('readonly', '');
    el.style.position = 'fixed';
    el.style.opacity = '0';
    document.body.appendChild(el);
    el.select();
    const ok = document.execCommand('copy');
    document.body.removeChild(el);
    return ok;
  } catch {
    return false;
  }
}

export const ChatPage: React.FC = () => {
  const { sessionId: routeSessionId } = useParams<{ sessionId?: string }>();
  const navigate = useNavigate();
  const location = useLocation();

  const [sessions, setSessions] = useState<Session[]>([]);
  const [threadSearch, setThreadSearch] = useState<string>('');
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
  const [currentSessionId, setCurrentSessionId] = useState<string>('');
  const [currentTitle, setCurrentTitle] = useState<string>('New Inquiry');
  const [messages, setMessages] = useState<Message[]>([]);
  const [inputQuery, setInputQuery] = useState<string>('');
  const [topK, setTopK] = useState<number>(10);
  const [isStreaming, setIsStreaming] = useState<boolean>(false);
  const [expandedEvidence, setExpandedEvidence] = useState<{ [msgId: string]: boolean }>({});
  const [readingView, setReadingView] = useState<ReadingViewMode>('clean');
  const [copiedMsgId, setCopiedMsgId] = useState<string | null>(null);
  const [copiedQuote, setCopiedQuote] = useState<boolean>(false);
  const [isSidebarOpen, setIsSidebarOpen] = useState<boolean>(() =>
    typeof window !== 'undefined' ? window.innerWidth >= 1024 : true
  );
  const [toastMsg, setToastMsg] = useState<string | null>(null);
  const [indexedDocs, setIndexedDocs] = useState<DocumentItem[]>([]);
  const [showScopePopover, setShowScopePopover] = useState<boolean>(false);
  const [showScrollBottom, setShowScrollBottom] = useState<boolean>(false);

  // Audio playback via native Web Speech API
  const [speakingMsgId, setSpeakingMsgId] = useState<string | null>(null);
  const speechSupported = typeof window !== 'undefined' && 'speechSynthesis' in window;

  // User feedback per message
  const [feedbackMap, setFeedbackMap] = useState<{ [msgId: string]: 1 | -1 }>({});

  // Slide-over Source Document Inspector state
  const [inspectorState, setInspectorState] = useState<{
    selected: EvidenceItem;
    allEvidence: EvidenceItem[];
  } | null>(null);
  const [inspectorTab, setInspectorTab] = useState<'selected' | 'all'>('selected');

  const scrollContainerRef = useRef<HTMLDivElement>(null);
  const messagesEndRef = useRef<HTMLDivElement>(null);
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const scopePopoverRef = useRef<HTMLDivElement>(null);

  const isMountedRef = useRef<boolean>(true);
  const activeSessionIdRef = useRef<string>('');
  const sessionsLoadedRef = useRef<boolean>(false);
  const bootstrappingRef = useRef<boolean>(false);
  const sessionFetchAbortRef = useRef<AbortController | null>(null);
  const streamAbortRef = useRef<AbortController | null>(null);
  const streamTokenRef = useRef<number>(0);
  const activeStreamingMsgIdRef = useRef<string | null>(null);
  const pendingTokensRef = useRef<string>('');
  const tokenFlushRafRef = useRef<number | null>(null);
  const isNearBottomRef = useRef<boolean>(true);
  const toastTimerRef = useRef<number | null>(null);
  const copiedMsgTimerRef = useRef<number | null>(null);
  const copiedQuoteTimerRef = useRef<number | null>(null);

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

  const scrollToBottom = useCallback((behavior: ScrollBehavior = 'smooth') => {
    messagesEndRef.current?.scrollIntoView({ behavior });
  }, []);

  const flushPendingTokens = useCallback(
    (options?: { markFinished?: boolean; markStopped?: boolean }) => {
      const markFinished = options?.markFinished ?? false;
      const markStopped = options?.markStopped ?? false;

      if (tokenFlushRafRef.current !== null) {
        window.cancelAnimationFrame(tokenFlushRafRef.current);
        tokenFlushRafRef.current = null;
      }

      const targetId = activeStreamingMsgIdRef.current;
      const chunk = pendingTokensRef.current;
      pendingTokensRef.current = '';

      if (!targetId || (!chunk && !markFinished)) return;

      setMessages((prev) => {
        const idx = prev.findIndex((m) => m.id === targetId);
        if (idx === -1) return prev;
        const copy = [...prev];
        const current = copy[idx];
        const nextContent = chunk ? current.content + chunk : current.content;
        copy[idx] = {
          ...current,
          content:
            markStopped && !nextContent.trim()
              ? '*Generation stopped before any response was received.*'
              : nextContent,
          isStreaming: markFinished ? false : current.isStreaming,
          isStopped: markStopped ? true : current.isStopped,
          grounded: markStopped ? false : current.grounded,
        };
        return copy;
      });

      if (chunk && isNearBottomRef.current) {
        requestAnimationFrame(() => {
          if (isNearBottomRef.current) {
            scrollToBottom('auto');
          }
        });
      }
    },
    [scrollToBottom]
  );

  const abortActiveStream = useCallback(
    (clearMessagePlaceholder = false) => {
      streamTokenRef.current += 1;
      if (streamAbortRef.current) {
        streamAbortRef.current.abort();
        streamAbortRef.current = null;
      }
      if (!clearMessagePlaceholder) {
        flushPendingTokens({ markFinished: true, markStopped: true });
      } else {
        if (tokenFlushRafRef.current !== null) {
          window.cancelAnimationFrame(tokenFlushRafRef.current);
          tokenFlushRafRef.current = null;
        }
        pendingTokensRef.current = '';
      }
      activeStreamingMsgIdRef.current = null;
      setIsStreaming(false);
    },
    [flushPendingTokens]
  );

  useEffect(() => {
    isMountedRef.current = true;
    const docsController = new AbortController();

    const syncDocs = async (force = false) => {
      try {
        const docs = await fetchDocuments({ force, signal: docsController.signal });
        if (isMountedRef.current && !docsController.signal.aborted) {
          setIndexedDocs(docs.filter((d) => d.status === 'COMPLETED'));
        }
      } catch {
        // ignore offline or aborted fetch
      }
    };

    void syncDocs(false);

    const handleCorpusUpdate = (e: Event) => {
      const detail = (e as CustomEvent<DocumentItem[]>).detail;
      if (Array.isArray(detail)) {
        setIndexedDocs(detail.filter((d) => d.status === 'COMPLETED'));
      } else {
        void syncDocs(true);
      }
    };
    window.addEventListener('ur-corpus-updated', handleCorpusUpdate);

    return () => {
      isMountedRef.current = false;
      docsController.abort();
      window.removeEventListener('ur-corpus-updated', handleCorpusUpdate);
      sessionFetchAbortRef.current?.abort();
      abortActiveStream(true);
      if (toastTimerRef.current !== null) window.clearTimeout(toastTimerRef.current);
      if (copiedMsgTimerRef.current !== null) window.clearTimeout(copiedMsgTimerRef.current);
      if (copiedQuoteTimerRef.current !== null) window.clearTimeout(copiedQuoteTimerRef.current);
      if (speechSupported) {
        window.speechSynthesis.cancel();
      }
    };
  }, [abortActiveStream, speechSupported]);

  // Prefill query when routed from Library cards
  useEffect(() => {
    const state = location.state as { prefillQuery?: string } | null;
    if (state?.prefillQuery) {
      setInputQuery(state.prefillQuery);
      navigate(location.pathname, { replace: true, state: {} });
      window.setTimeout(() => {
        if (textareaRef.current) {
          textareaRef.current.style.height = 'auto';
          textareaRef.current.style.height = `${Math.min(textareaRef.current.scrollHeight, 140)}px`;
          textareaRef.current.focus();
        }
      }, 60);
    }
  }, [location.state, location.pathname, navigate]);

  useEffect(() => {
    const handleEsc = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        setInspectorState(null);
        setShowScopePopover(false);
        setConfirmDeleteId(null);
      }
    };
    window.addEventListener('keydown', handleEsc);
    return () => window.removeEventListener('keydown', handleEsc);
  }, []);

  useEffect(() => {
    if (!showScopePopover) return;
    const handleOutside = (e: MouseEvent) => {
      if (scopePopoverRef.current && !scopePopoverRef.current.contains(e.target as Node)) {
        setShowScopePopover(false);
      }
    };
    document.addEventListener('mousedown', handleOutside);
    return () => document.removeEventListener('mousedown', handleOutside);
  }, [showScopePopover]);

  const loadSessionData = useCallback(
    async (id: string) => {
      sessionFetchAbortRef.current?.abort();
      const controller = new AbortController();
      sessionFetchAbortRef.current = controller;

      abortActiveStream(true);
      setInspectorState(null);
      setConfirmDeleteId(null);
      setShowScopePopover(false);
      setExpandedEvidence({});
      isNearBottomRef.current = true;

      if (speechSupported) {
        window.speechSynthesis.cancel();
        setSpeakingMsgId(null);
      }

      try {
        const data = await fetchSession(id, controller.signal);
        if (!isMountedRef.current || controller.signal.aborted) return;

        activeSessionIdRef.current = data.id;
        setCurrentSessionId(data.id);
        setMessages(data.messages || []);
        setCurrentTitle(
          data.title && data.title !== 'New Research Session' ? data.title : 'New Inquiry'
        );
      } catch (err: unknown) {
        if (controller.signal.aborted || !isMountedRef.current) return;
        const isAbort = err instanceof DOMException && err.name === 'AbortError';
        if (isAbort) return;

        activeSessionIdRef.current = '';
        setCurrentSessionId('');
        navigate('/chat', { replace: true });
      } finally {
        if (sessionFetchAbortRef.current === controller) {
          sessionFetchAbortRef.current = null;
        }
      }
    },
    [abortActiveStream, navigate, speechSupported]
  );

  // Coordinate session list bootstrap & URL route synchronization cleanly
  useEffect(() => {
    const controller = new AbortController();

    const syncSidebarSessions = async () => {
      try {
        const list = await fetchSessions(controller.signal);
        if (!isMountedRef.current || controller.signal.aborted) return;
        sessionsLoadedRef.current = true;
        setSessions(list);
      } catch {
        // ignore offline or aborted
      }
    };

    if (routeSessionId) {
      if (!sessionsLoadedRef.current) {
        void syncSidebarSessions();
      }
      if (routeSessionId !== activeSessionIdRef.current) {
        void loadSessionData(routeSessionId);
      }
      return () => controller.abort();
    }

    // Visiting /chat without a sessionId: pick latest or bootstrap exactly one session
    if (bootstrappingRef.current) {
      return () => controller.abort();
    }
    bootstrappingRef.current = true;

    (async () => {
      try {
        const list = await fetchSessions(controller.signal);
        if (!isMountedRef.current || controller.signal.aborted) return;
        sessionsLoadedRef.current = true;
        setSessions(list);

        if (list.length > 0) {
          navigate(`/chat/${list[0].id}`, { replace: true });
        } else {
          const newSess = await createSession('New Inquiry', controller.signal);
          if (!isMountedRef.current || controller.signal.aborted) return;
          activeSessionIdRef.current = newSess.id;
          setSessions([newSess]);
          setCurrentSessionId(newSess.id);
          setCurrentTitle('New Inquiry');
          setMessages([]);
          navigate(`/chat/${newSess.id}`, { replace: true });
        }
      } catch {
        // ignore offline or aborted
      } finally {
        bootstrappingRef.current = false;
      }
    })();

    return () => {
      controller.abort();
      bootstrappingRef.current = false;
    };
  }, [routeSessionId, loadSessionData, navigate]);

  const handleNewSession = async (forceNew = false) => {
    if (!forceNew && messages.length === 0 && activeSessionIdRef.current) {
      if (scrollContainerRef.current) scrollContainerRef.current.scrollTop = 0;
      if (typeof window !== 'undefined' && window.innerWidth < 768) {
        setIsSidebarOpen(false);
      }
      textareaRef.current?.focus();
      showToast('Ready in current thread');
      return;
    }

    abortActiveStream(true);

    try {
      const newSess = await createSession('New Inquiry');
      if (!isMountedRef.current) return;
      activeSessionIdRef.current = newSess.id;
      setSessions((prev) => [newSess, ...prev]);
      setCurrentSessionId(newSess.id);
      setCurrentTitle('New Inquiry');
      setMessages([]);
      setInspectorState(null);
      navigate(`/chat/${newSess.id}`);
      if (typeof window !== 'undefined' && window.innerWidth < 768) {
        setIsSidebarOpen(false);
      }
      textareaRef.current?.focus();
    } catch {
      if (isMountedRef.current) showToast('Could not create thread');
    }
  };

  const handleDeleteSession = async (id: string) => {
    if (activeSessionIdRef.current === id) {
      abortActiveStream(true);
    }

    try {
      await deleteSession(id);
      if (!isMountedRef.current) return;
      const remaining = sessions.filter((s) => s.id !== id);
      setSessions(remaining);
      setConfirmDeleteId(null);

      if (activeSessionIdRef.current === id) {
        activeSessionIdRef.current = '';
        setCurrentSessionId('');
        setMessages([]);
        setCurrentTitle('New Inquiry');
        setInspectorState(null);
        if (remaining.length > 0) {
          navigate(`/chat/${remaining[0].id}`);
        } else {
          await handleNewSession(true);
        }
      }
      showToast('Thread deleted');
    } catch {
      if (isMountedRef.current) showToast('Failed to delete thread');
    }
  };

  useEffect(() => {
    if (messages.length === 0) {
      if (scrollContainerRef.current) scrollContainerRef.current.scrollTop = 0;
      setShowScrollBottom(false);
      isNearBottomRef.current = true;
      return;
    }
    if (isNearBottomRef.current) {
      scrollToBottom('smooth');
    }
  }, [messages.length, scrollToBottom]);

  const handleThreadScroll = () => {
    const el = scrollContainerRef.current;
    if (!el) return;
    const distanceFromBottom = el.scrollHeight - el.scrollTop - el.clientHeight;
    const nearBottom = distanceFromBottom <= 180;
    isNearBottomRef.current = nearBottom;
    setShowScrollBottom(!nearBottom);
  };

  const handleAudioTranscription = useCallback(
    (text: string, metadata: AudioTranscriptionResponse) => {
      setInputQuery((prev) => {
        const next = prev.trim() ? `${prev.trim()} ${text.trim()}` : text.trim();
        return next.slice(0, 2000);
      });
      showToast(`Transcribed ${metadata.duration_s.toFixed(1)}s speech`);
      if (textareaRef.current) {
        textareaRef.current.style.height = 'auto';
        textareaRef.current.focus();
      }
    },
    [showToast]
  );

  const handleStopStreaming = useCallback(() => {
    abortActiveStream(false);
    showToast('Response stopped');
  }, [abortActiveStream, showToast]);

  const handleSendMessage = async (customPrompt?: string) => {
    const query = (customPrompt ?? inputQuery).trim().slice(0, 2000);
    if (!query || isStreaming) return;

    const compact = query.length > 56 ? `${query.slice(0, 53)}…` : query;
    let targetSessionId = activeSessionIdRef.current;

    if (!targetSessionId) {
      try {
        const newSess = await createSession(compact);
        if (!isMountedRef.current) return;
        targetSessionId = newSess.id;
        activeSessionIdRef.current = targetSessionId;
        setSessions((prev) => [newSess, ...prev]);
        setCurrentSessionId(targetSessionId);
        navigate(`/chat/${targetSessionId}`, { replace: true });
      } catch {
        if (isMountedRef.current) showToast('Unable to start thread. Check server connection.');
        return;
      }
    }

    setInputQuery('');
    setShowScopePopover(false);
    if (textareaRef.current) textareaRef.current.style.height = 'auto';

    if (messages.length === 0) {
      setCurrentTitle(compact);
      setSessions((prev) =>
        prev.map((s) =>
          s.id === targetSessionId && (!s.title || s.title === 'New Inquiry' || s.title === 'New Research Session')
            ? { ...s, title: compact }
            : s
        )
      );
    }

    const nowStamp = Date.now();
    const userMsg: Message = {
      id: `temp-${nowStamp}`,
      role: 'user',
      content: query,
    };

    const assistantMsgPlaceholder: Message = {
      id: `temp-asst-${nowStamp}`,
      role: 'assistant',
      content: '',
      isStreaming: true,
    };

    const myStreamToken = ++streamTokenRef.current;
    const streamController = new AbortController();
    streamAbortRef.current = streamController;
    activeStreamingMsgIdRef.current = assistantMsgPlaceholder.id;
    pendingTokensRef.current = '';
    isNearBottomRef.current = true;

    setMessages((prev) => [...prev, userMsg, assistantMsgPlaceholder]);
    setIsStreaming(true);

    const isStillCurrentStream = () =>
      isMountedRef.current &&
      streamTokenRef.current === myStreamToken &&
      activeSessionIdRef.current === targetSessionId;

    try {
      await streamChat(
        query,
        targetSessionId,
        topK,
        {
          onEvidence: (evidence) => {
            if (!isStillCurrentStream()) return;
            setMessages((prev) => {
              const idx = prev.findIndex((m) => m.id === assistantMsgPlaceholder.id);
              if (idx === -1) return prev;
              const copy = [...prev];
              copy[idx] = { ...copy[idx], evidence };
              return copy;
            });
          },
          onToken: (token) => {
            if (!isStillCurrentStream()) return;
            pendingTokensRef.current += token;
            if (tokenFlushRafRef.current === null) {
              tokenFlushRafRef.current = window.requestAnimationFrame(() => {
                if (isStillCurrentStream()) {
                  flushPendingTokens();
                }
              });
            }
          },
          onCitation: (citations) => {
            if (!isStillCurrentStream()) return;
            setMessages((prev) => {
              const idx = prev.findIndex((m) => m.id === assistantMsgPlaceholder.id);
              if (idx === -1) return prev;
              const copy = [...prev];
              copy[idx] = { ...copy[idx], citations };
              return copy;
            });
          },
          onComplete: (data) => {
            if (!isStillCurrentStream()) return;
            if (tokenFlushRafRef.current !== null) {
              window.cancelAnimationFrame(tokenFlushRafRef.current);
              tokenFlushRafRef.current = null;
            }
            const leftover = pendingTokensRef.current;
            pendingTokensRef.current = '';

            setMessages((prev) => {
              const idx = prev.findIndex((m) => m.id === assistantMsgPlaceholder.id);
              if (idx === -1) return prev;
              const copy = [...prev];
              const current = copy[idx];
              copy[idx] = {
                ...current,
                content: data.answer || `${current.content}${leftover}`,
                citations: data.citations,
                evidence: data.evidence,
                grounded: data.grounded,
                latency_ms: data.latency_ms,
                trace_id: data.trace_id || null,
                isStreaming: false,
                isError: false,
              };
              return copy;
            });

            activeStreamingMsgIdRef.current = null;
            setIsStreaming(false);
            fetchSessions()
              .then((list) => {
                if (isMountedRef.current) setSessions(list);
              })
              .catch(() => {});
          },
          onError: (err) => {
            if (!isStillCurrentStream()) return;
            flushPendingTokens({ markFinished: true, markStopped: false });

            setMessages((prev) => {
              const idx = prev.findIndex((m) => m.id === assistantMsgPlaceholder.id);
              if (idx === -1) return prev;
              const copy = [...prev];
              const current = copy[idx];
              copy[idx] = {
                ...current,
                content: current.content
                  ? `${current.content}\n\n*Error: ${err}*`
                  : `*Unable to complete response (${err}). Verify the backend server is running.*`,
                grounded: false,
                isError: true,
                isStopped: false,
                isStreaming: false,
              };
              return copy;
            });

            activeStreamingMsgIdRef.current = null;
            setIsStreaming(false);
          },
        },
        streamController.signal
      );
    } finally {
      if (streamAbortRef.current === streamController) {
        streamAbortRef.current = null;
      }
      if (isMountedRef.current && streamTokenRef.current === myStreamToken) {
        activeStreamingMsgIdRef.current = null;
        setIsStreaming(false);
      }
    }
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      void handleSendMessage();
    }
  };

  const handleTextareaInput = (e: React.ChangeEvent<HTMLTextAreaElement>) => {
    setInputQuery(e.target.value);
    if (textareaRef.current) {
      textareaRef.current.style.height = 'auto';
      textareaRef.current.style.height = `${Math.min(textareaRef.current.scrollHeight, 140)}px`;
    }
  };

  const copyToClipboard = useCallback(
    async (text: string, msgId: string) => {
      const clean = text.replace(
        INLINE_CITATION_REGEX,
        (_f, doc: string, page: string) => `[${getPaperDisplayInfo(doc).shortTitle}, p.${page}]`
      );
      const copied = await copyTextSafely(clean);
      if (!isMountedRef.current) return;
      if (!copied) {
        showToast('Clipboard copy unavailable');
        return;
      }
      setCopiedMsgId(msgId);
      showToast('Response copied');
      if (copiedMsgTimerRef.current !== null) {
        window.clearTimeout(copiedMsgTimerRef.current);
      }
      copiedMsgTimerRef.current = window.setTimeout(() => {
        copiedMsgTimerRef.current = null;
        if (isMountedRef.current) setCopiedMsgId(null);
      }, 2000);
    },
    [showToast]
  );

  const toggleReadAloud = useCallback(
    (msgId: string, text: string) => {
      if (!speechSupported) return;
      if (speakingMsgId === msgId) {
        window.speechSynthesis.cancel();
        setSpeakingMsgId(null);
        return;
      }

      window.speechSynthesis.cancel();
      const cleanText = text
        .replace(INLINE_CITATION_REGEX, '')
        .replace(/[#*_`>]/g, '')
        .replace(/\s+/g, ' ')
        .trim();

      const utterance = new SpeechSynthesisUtterance(cleanText);
      utterance.rate = 1.02;
      utterance.onend = () => {
        if (isMountedRef.current) setSpeakingMsgId(null);
      };
      utterance.onerror = () => {
        if (isMountedRef.current) setSpeakingMsgId(null);
      };
      setSpeakingMsgId(msgId);
      window.speechSynthesis.speak(utterance);
    },
    [speakingMsgId, speechSupported]
  );

  const handleFeedback = useCallback(
    async (msg: Message, value: 1 | -1) => {
      setFeedbackMap((prev) => ({ ...prev, [msg.id]: value }));
      if (msg.trace_id) {
        try {
          await submitChatFeedback(msg.trace_id, value);
        } catch {
          // non-blocking
        }
      }
      if (isMountedRef.current) {
        showToast(value === 1 ? 'Marked helpful' : 'Feedback noted');
      }
    },
    [showToast]
  );

  const openEvidenceInspector = useCallback(
    (item: EvidenceItem, allEvidence: EvidenceItem[] = []) => {
      setInspectorState({
        selected: item,
        allEvidence: allEvidence.length > 0 ? allEvidence : [item],
      });
      setInspectorTab('selected');
    },
    []
  );

  const toggleEvidenceDrawer = useCallback((msgId: string) => {
    setExpandedEvidence((prev) => ({
      ...prev,
      [msgId]: !prev[msgId],
    }));
  }, []);

  const filteredSessions = useMemo(() => {
    const q = threadSearch.trim().toLowerCase();
    if (!q) return sessions;
    return sessions.filter((s) => (s.title || 'New Inquiry').toLowerCase().includes(q));
  }, [sessions, threadSearch]);

  return (
    <div className="flex flex-1 min-h-0 w-full overflow-hidden relative font-sans antialiased bg-[#f8f9fa] dark:bg-obsidian-950 text-zinc-900 dark:text-zinc-100">
      {/* HUD Toast */}
      {toastMsg && (
        <div className="fixed top-16 left-1/2 transform -translate-x-1/2 z-50 bg-zinc-900 dark:bg-white text-white dark:text-zinc-950 px-3.5 py-2 rounded-xl text-xs font-mono shadow-xl pointer-events-none flex items-center space-x-2 animate-fadeIn">
          <span className="w-1.5 h-1.5 rounded-full bg-emerald-500" />
          <span>{toastMsg}</span>
        </div>
      )}

      {/* Mobile Sidebar Backdrop */}
      {isSidebarOpen && (
        <div
          onClick={() => setIsSidebarOpen(false)}
          className="fixed inset-0 top-14 bg-black/40 backdrop-blur-[1px] z-20 md:hidden"
        />
      )}

      {/* Collapsible Thread Sidebar */}
      {isSidebarOpen && (
        <aside className="fixed top-14 bottom-0 md:static md:inset-auto left-0 w-72 border-r border-black/[0.06] dark:border-white/[0.07] bg-[#fbfbfd] dark:bg-obsidian-900 flex flex-col shrink-0 z-30 md:z-10 shadow-2xl md:shadow-none overflow-hidden">
          <div className="p-3 border-b border-black/[0.05] dark:border-white/[0.05] flex items-center justify-between gap-2 shrink-0">
            <span className="text-[10px] font-mono uppercase tracking-[0.14em] text-zinc-500 dark:text-zinc-400 font-semibold">
              Threads ({sessions.length})
            </span>
            <div className="flex items-center space-x-1">
              <button
                type="button"
                onClick={() => void handleNewSession(false)}
                className="btn-secondary py-1.5 px-2.5 text-xs"
              >
                <Plus className="w-3.5 h-3.5" />
                <span>New</span>
              </button>
              <button
                type="button"
                onClick={() => setIsSidebarOpen(false)}
                className="btn-ghost p-1.5 md:hidden"
                aria-label="Close thread sidebar"
                title="Close sidebar"
              >
                <X className="w-4 h-4" />
              </button>
            </div>
          </div>

          {sessions.length > 3 && (
            <div className="px-2.5 py-2.5 border-b border-black/[0.05] dark:border-white/[0.05] bg-[#fbfbfd] dark:bg-obsidian-900 shrink-0 z-10">
              <div className="relative flex items-center">
                <Search className="w-3.5 h-3.5 text-zinc-400 absolute left-2.5 pointer-events-none" />
                <input
                  type="text"
                  value={threadSearch}
                  onChange={(e) => setThreadSearch(e.target.value)}
                  placeholder="Filter threads…"
                  className="w-full pl-8 pr-7 py-1.5 text-xs bg-zinc-100/80 dark:bg-obsidian-850 border border-black/[0.06] dark:border-white/[0.07] rounded-lg text-zinc-900 dark:text-zinc-100 placeholder-zinc-400 focus:outline-none focus:border-indigo-500/50"
                />
                {threadSearch && (
                  <button
                    type="button"
                    onClick={() => setThreadSearch('')}
                    className="absolute right-2 text-zinc-400 hover:text-zinc-700 dark:hover:text-zinc-200"
                    aria-label="Clear thread search"
                  >
                    <X className="w-3 h-3" />
                  </button>
                )}
              </div>
            </div>
          )}

          <div className="flex-1 overflow-y-auto p-2 space-y-1 custom-scroll text-xs">
            {filteredSessions.length === 0 && (
              <div className="px-3 py-6 text-center text-zinc-400 text-xs">
                No matching threads
              </div>
            )}

            {filteredSessions.map((s) => {
              const active = s.id === currentSessionId;
              const isConfirming = confirmDeleteId === s.id;
              const displayTitle =
                !s.title || s.title === 'New Research Session' ? 'New Inquiry' : s.title;

              return (
                <div
                  key={s.id}
                  onClick={() => {
                    navigate(`/chat/${s.id}`);
                    if (window.innerWidth < 768) setIsSidebarOpen(false);
                  }}
                  className={`group flex items-center justify-between px-3 py-2.5 rounded-lg cursor-pointer transition-all ${
                    active
                      ? 'bg-zinc-200/70 dark:bg-white/[0.08] border border-black/[0.06] dark:border-white/[0.1] text-zinc-950 dark:text-white shadow-2xs'
                      : 'text-zinc-600 dark:text-zinc-400 hover:text-zinc-900 dark:hover:text-white hover:bg-black/[0.03] dark:hover:bg-white/[0.04] border border-transparent'
                  }`}
                >
                  <div className="min-w-0 pr-2 flex-1">
                    <div className="truncate text-[13px] font-medium leading-snug">
                      {displayTitle}
                    </div>
                    <div className="text-[10px] text-zinc-400 dark:text-zinc-500 font-mono mt-0.5">
                      {formatShortDate(s.updated_at || s.created_at)}
                    </div>
                  </div>

                  {isConfirming ? (
                    <div
                      className="flex items-center space-x-1 shrink-0"
                      onClick={(e) => e.stopPropagation()}
                    >
                      <button
                        type="button"
                        onClick={() => void handleDeleteSession(s.id)}
                        className="px-2 py-0.5 rounded bg-rose-600 hover:bg-rose-700 text-white text-[10px] font-medium transition-colors"
                      >
                        Delete
                      </button>
                      <button
                        type="button"
                        onClick={() => setConfirmDeleteId(null)}
                        className="p-0.5 text-zinc-400 hover:text-zinc-700 dark:hover:text-zinc-200"
                        aria-label="Cancel delete"
                      >
                        <X className="w-3 h-3" />
                      </button>
                    </div>
                  ) : (
                    <button
                      type="button"
                      onClick={(e) => {
                        e.stopPropagation();
                        setConfirmDeleteId(s.id);
                      }}
                      className={`p-1 rounded text-zinc-400 hover:text-rose-500 transition-opacity shrink-0 ${
                        active ? 'opacity-70 hover:opacity-100' : 'opacity-0 group-hover:opacity-100 focus:opacity-100'
                      }`}
                      aria-label={`Delete ${displayTitle}`}
                      title="Delete thread"
                    >
                      <Trash2 className="w-3.5 h-3.5" />
                    </button>
                  )}
                </div>
              );
            })}
          </div>
        </aside>
      )}

      {/* Main Reading & Inquiry Workspace */}
      <main className="flex-1 flex flex-col h-full min-w-0 overflow-hidden bg-[#f8f9fa] dark:bg-obsidian-950 relative">
        {/* Clean Thread Sub-Header */}
        <div className="h-12 border-b border-black/[0.06] dark:border-white/[0.06] bg-white/75 dark:bg-obsidian-900/75 backdrop-blur-md px-3 sm:px-6 flex items-center justify-between gap-3 shrink-0">
          <div className="flex items-center space-x-2.5 min-w-0">
            <button
              type="button"
              onClick={() => setIsSidebarOpen(!isSidebarOpen)}
              className="btn-ghost p-1.5 shrink-0"
              aria-label={isSidebarOpen ? 'Hide thread sidebar' : 'Show thread sidebar'}
              title={isSidebarOpen ? 'Hide sidebar' : 'Show sidebar'}
            >
              {isSidebarOpen ? (
                <PanelLeftClose className="w-4 h-4" />
              ) : (
                <PanelLeft className="w-4 h-4" />
              )}
            </button>
            <h2 className="text-xs font-semibold text-zinc-800 dark:text-zinc-200 tracking-tight truncate">
              {currentTitle}
            </h2>
          </div>

          {/* Reading Detail Segmented Control (Clean vs Inline Sources) */}
          <div className="segmented-track shrink-0" role="group" aria-label="Reading detail mode">
            <button
              type="button"
              onClick={() => setReadingView('clean')}
              className={`px-2.5 py-1 rounded-lg text-[11px] font-medium transition-all ${
                readingView === 'clean'
                  ? 'segmented-pill-active'
                  : 'text-zinc-500 dark:text-zinc-400 hover:text-zinc-900 dark:hover:text-white'
              }`}
            >
              Synthesis
            </button>
            <button
              type="button"
              onClick={() => setReadingView('sources')}
              className={`px-2.5 py-1 rounded-lg text-[11px] font-medium transition-all ${
                readingView === 'sources'
                  ? 'segmented-pill-active'
                  : 'text-zinc-500 dark:text-zinc-400 hover:text-zinc-900 dark:hover:text-white'
              }`}
            >
              With Passages
            </button>
          </div>
        </div>

        {/* Scrollable Message Canvas */}
        <div
          ref={scrollContainerRef}
          onScroll={handleThreadScroll}
          className="flex-1 overflow-y-auto px-4 sm:px-6 lg:px-12 py-5 sm:py-8 space-y-8 custom-scroll"
        >
          <div className="max-w-3xl mx-auto space-y-8">
            {/* Empty State: Clear Onboarding Prompts */}
            {messages.length === 0 && (
              <div className="pt-2 pb-6 sm:py-10 space-y-6 sm:space-y-8 animate-fadeIn">
                <div className="space-y-2">
                  <div className="inline-flex items-center space-x-1.5 text-[10px] font-mono uppercase tracking-[0.14em] text-indigo-600 dark:text-indigo-400 font-semibold bg-indigo-500/10 px-2.5 py-1 rounded-full border border-indigo-500/20">
                    <Sparkles className="w-3 h-3" />
                    <span>Evidence-Grounded Research Assistant</span>
                  </div>
                  <h2 className="text-xl sm:text-2xl font-semibold text-zinc-900 dark:text-white tracking-tight pt-1">
                    Understand complex research papers effortlessly
                  </h2>
                  <p className="text-xs sm:text-sm text-zinc-500 dark:text-zinc-400 max-w-xl leading-relaxed">
                    Ask any question about methodology, formulas, experiments, or limitations. Every answer is anchored to exact page and section citations you can inspect side-by-side.
                  </p>
                </div>

                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 text-left">
                  {SEED_PAPERS_META.slice(0, 4).map((paper) => (
                    <button
                      key={paper.filename}
                      type="button"
                      onClick={() => void handleSendMessage(paper.suggestedQuery)}
                      className="flex flex-col items-start justify-start text-left p-4 bg-white dark:bg-obsidian-900 cred-border rounded-xl space-y-2 hover:border-black/20 dark:hover:border-white/20 hover:-translate-y-0.5 transition-all group focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500/40"
                    >
                      <div className="w-full flex items-center justify-between text-[10px] font-mono text-zinc-400 uppercase tracking-wider">
                        <span className="text-indigo-600 dark:text-indigo-400 font-semibold">
                          {paper.shortTitle}
                        </span>
                        <span className="group-hover:text-zinc-900 dark:group-hover:text-white transition-colors">
                          Ask ↵
                        </span>
                      </div>
                      <div className="text-xs font-medium text-zinc-800 dark:text-zinc-200 leading-relaxed line-clamp-2">
                        {paper.suggestedQuery}
                      </div>
                    </button>
                  ))}
                </div>
              </div>
            )}

            {/* Active Conversation Messages */}
            {messages.map((m) => (
              <ChatMessageItem
                key={m.id}
                message={m}
                readingView={readingView}
                isEvidenceExpanded={Boolean(expandedEvidence[m.id])}
                isCopied={copiedMsgId === m.id}
                isSpeaking={speakingMsgId === m.id}
                speechSupported={speechSupported}
                feedbackValue={feedbackMap[m.id]}
                onInspectEvidence={openEvidenceInspector}
                onCopy={copyToClipboard}
                onToggleReadAloud={toggleReadAloud}
                onToggleEvidence={toggleEvidenceDrawer}
                onFeedback={handleFeedback}
              />
            ))}
            <div ref={messagesEndRef} />
          </div>
        </div>

        {/* Floating Scroll to Bottom Button */}
        {showScrollBottom && (
          <div className="absolute bottom-28 left-1/2 -translate-x-1/2 z-20 animate-fadeIn">
            <button
              type="button"
              onClick={() => {
                isNearBottomRef.current = true;
                setShowScrollBottom(false);
                scrollToBottom('smooth');
              }}
              className="btn-secondary rounded-full py-1.5 px-3 text-xs shadow-lg"
              aria-label="Scroll to latest message"
            >
              <ArrowDown className="w-3.5 h-3.5" />
              <span>Latest</span>
            </button>
          </div>
        )}

        {/* Executive Command Input Dock */}
        <div className="p-3 sm:p-4 lg:px-12 bg-white/75 dark:bg-obsidian-950/80 backdrop-blur-xl border-t border-black/[0.06] dark:border-white/[0.06] shrink-0">
          <div className="max-w-3xl mx-auto space-y-2">
            <div className="relative flex items-end bg-white dark:bg-obsidian-900 border border-black/[0.1] dark:border-white/[0.12] focus-within:border-zinc-500 dark:focus-within:border-zinc-400 focus-within:ring-2 focus-within:ring-indigo-500/20 rounded-xl p-1.5 transition-all shadow-md">
              {/* Retrieval Scope & Depth Popover Control */}
              <div className="relative mb-0.5 ml-0.5 shrink-0" ref={scopePopoverRef}>
                <button
                  type="button"
                  onClick={() => setShowScopePopover((prev) => !prev)}
                  className="inline-flex items-center space-x-1 sm:space-x-1.5 px-2 sm:px-2.5 py-2 rounded-lg bg-zinc-100/90 dark:bg-obsidian-800 hover:bg-zinc-200/80 dark:hover:bg-obsidian-750 text-[11px] font-mono text-zinc-600 dark:text-zinc-300 border border-black/[0.05] dark:border-white/[0.07] transition-colors"
                  aria-label={`Retrieval depth: ${getDepthLabel(topK)}, ${topK} passages`}
                  title="Configure retrieval depth & inspect active library"
                >
                  <SlidersHorizontal className="w-3 h-3 text-indigo-500 shrink-0" />
                  <span className="hidden sm:inline">{getDepthLabel(topK)}</span>
                  <span className="hidden sm:inline text-zinc-400">·</span>
                  <span>{topK}</span>
                  <ChevronDown className="w-3 h-3 opacity-60 shrink-0" />
                </button>

                {showScopePopover && (
                  <div className="absolute bottom-full mb-2 left-0 w-72 bg-white dark:bg-obsidian-850 border border-black/[0.09] dark:border-white/[0.12] rounded-xl shadow-2xl p-3.5 space-y-3.5 z-50 animate-scaleUp">
                    <div className="space-y-2">
                      <div className="flex items-center justify-between text-[11px] font-mono">
                        <span className="uppercase tracking-wider text-zinc-400 font-semibold">
                          Retrieval Depth
                        </span>
                        <span className="text-zinc-900 dark:text-white font-semibold">
                          {topK} passages
                        </span>
                      </div>

                      <div className="grid grid-cols-3 gap-1.5 text-[11px] font-mono">
                        {[
                          { label: 'Focused', val: 5 },
                          { label: 'Balanced', val: 10 },
                          { label: 'Deep', val: 20 },
                        ].map((preset) => (
                          <button
                            key={preset.val}
                            type="button"
                            onClick={() => setTopK(preset.val)}
                            className={`py-1.5 rounded-lg border transition-all ${
                              topK === preset.val
                                ? 'bg-zinc-900 dark:bg-white text-white dark:text-zinc-950 border-transparent font-medium'
                                : 'bg-zinc-50 dark:bg-obsidian-900 text-zinc-600 dark:text-zinc-300 border-black/[0.06] dark:border-white/[0.07] hover:border-black/20 dark:hover:border-white/20'
                            }`}
                          >
                            {preset.label}
                          </button>
                        ))}
                      </div>

                      <input
                        type="range"
                        min={3}
                        max={25}
                        value={topK}
                        onChange={(e) => setTopK(Number(e.target.value))}
                        className="w-full h-1 bg-zinc-200 dark:bg-obsidian-700 rounded-lg appearance-none cursor-pointer accent-zinc-900 dark:accent-white"
                      />
                    </div>

                    <div className="pt-2.5 border-t border-black/[0.05] dark:border-white/[0.06] space-y-1.5">
                      <div className="flex items-center justify-between text-[10px] font-mono uppercase tracking-wider text-zinc-400">
                        <span>Active Papers ({indexedDocs.length})</span>
                        <button
                          type="button"
                          onClick={() => navigate('/documents')}
                          className="text-indigo-500 hover:underline normal-case"
                        >
                          Manage
                        </button>
                      </div>
                      <div className="max-h-28 overflow-y-auto space-y-1 custom-scroll pr-1">
                        {indexedDocs.slice(0, 8).map((doc) => (
                          <div
                            key={doc.id}
                            className="flex items-center space-x-1.5 text-[11px] text-zinc-600 dark:text-zinc-300 truncate"
                          >
                            <span className="w-1.5 h-1.5 rounded-full bg-emerald-500 shrink-0" />
                            <span className="truncate">{getPaperDisplayInfo(doc.filename).title}</span>
                          </div>
                        ))}
                      </div>
                    </div>
                  </div>
                )}
              </div>

              <textarea
                ref={textareaRef}
                value={inputQuery}
                onChange={handleTextareaInput}
                onKeyDown={handleKeyDown}
                placeholder="Ask about papers…"
                disabled={isStreaming}
                maxLength={2000}
                rows={1}
                className="w-full bg-transparent resize-none px-2 sm:px-3 py-2 text-sm text-zinc-900 dark:text-white placeholder-zinc-400 dark:placeholder-zinc-500 focus:outline-none max-h-36 min-h-[38px] leading-5 no-scrollbar"
              />

              <div className="flex items-center mb-0.5 mr-0.5 space-x-1 shrink-0">
                <AudioInput onTranscription={handleAudioTranscription} disabled={isStreaming} />

                {isStreaming ? (
                  <button
                    type="button"
                    onClick={handleStopStreaming}
                    className="btn-secondary py-2 px-3 text-rose-600 dark:text-rose-400"
                    aria-label="Stop generating"
                    title="Stop generating"
                  >
                    <Square className="w-3.5 h-3.5 fill-current" />
                    <span className="hidden sm:inline text-xs">Stop</span>
                  </button>
                ) : (
                  <button
                    type="button"
                    onClick={() => void handleSendMessage()}
                    disabled={!inputQuery.trim()}
                    className="btn-primary py-2 px-3"
                    aria-label="Send query"
                    title="Send (Enter)"
                  >
                    <ArrowUp className="w-3.5 h-3.5 sm:hidden" />
                    <span className="hidden sm:inline text-xs">Ask</span>
                    <span className="kbd-shortcut hidden sm:inline-flex">↵</span>
                  </button>
                )}
              </div>
            </div>

            <div className="flex items-center justify-between text-[10px] font-mono text-zinc-400 dark:text-zinc-500 px-1">
              <span>
                <kbd className="kbd-shortcut mr-1">ENTER</kbd>
                <span className="hidden sm:inline">TO ASK · </span>
                <kbd className="kbd-shortcut mx-1 hidden sm:inline-flex">SHIFT + ENTER</kbd>
                <span className="hidden sm:inline">NEW LINE</span>
              </span>
              <span className="flex items-center space-x-2">
                {inputQuery.length >= 1700 && (
                  <span
                    className={
                      inputQuery.length >= 1950 ? 'text-amber-500 font-semibold' : ''
                    }
                  >
                    {inputQuery.length}/2000
                  </span>
                )}
                <span>
                  {indexedDocs.length > 0
                    ? `${indexedDocs.length} PAPERS IN CORPUS`
                    : 'EVIDENCE-GROUNDED MODE'}
                </span>
              </span>
            </div>
          </div>
        </div>
      </main>

      {/* Slide-Over Primary Document Inspector Backdrop */}
      {inspectorState && (
        <div
          onClick={() => setInspectorState(null)}
          className="fixed inset-0 bg-black/25 backdrop-blur-[1px] z-20"
        />
      )}

      {/* Slide-Over Primary Document Inspector */}
      {inspectorState && (
        <aside
          aria-label="Primary Document Inspector"
          className="fixed top-14 bottom-0 sm:absolute sm:inset-y-0 right-0 w-full sm:w-[460px] bg-white dark:bg-obsidian-900 border-l border-black/[0.08] dark:border-white/[0.1] shadow-2xl z-30 flex flex-col animate-fadeIn"
        >
          <div className="p-4 border-b border-black/[0.06] dark:border-white/[0.06] flex items-center justify-between bg-zinc-50/80 dark:bg-obsidian-850/80">
            <div className="min-w-0 pr-3">
              <div className="text-[10px] font-mono uppercase tracking-[0.14em] text-zinc-400 font-semibold">
                Source Evidence Inspector
              </div>
              <div className="text-xs font-semibold text-zinc-900 dark:text-white truncate mt-0.5">
                {getPaperDisplayInfo(inspectorState.selected.document).title}
              </div>
            </div>
            <button
              type="button"
              onClick={() => setInspectorState(null)}
              className="btn-ghost p-1.5 shrink-0"
              aria-label="Close inspector"
              title="Close (Esc)"
            >
              <X className="w-4 h-4" />
            </button>
          </div>

          {/* Inspector Tabs */}
          <div className="px-4 py-2 border-b border-black/[0.05] dark:border-white/[0.06] bg-zinc-50/40 dark:bg-obsidian-900">
            <div className="segmented-track w-full grid grid-cols-2">
              <button
                type="button"
                onClick={() => setInspectorTab('selected')}
                className={`py-1 rounded-lg text-xs font-medium transition-all ${
                  inspectorTab === 'selected'
                    ? 'segmented-pill-active'
                    : 'text-zinc-500 dark:text-zinc-400 hover:text-zinc-900 dark:hover:text-white'
                }`}
              >
                Selected Passage
              </button>
              <button
                type="button"
                onClick={() => setInspectorTab('all')}
                className={`py-1 rounded-lg text-xs font-medium transition-all ${
                  inspectorTab === 'all'
                    ? 'segmented-pill-active'
                    : 'text-zinc-500 dark:text-zinc-400 hover:text-zinc-900 dark:hover:text-white'
                }`}
              >
                All Sources ({inspectorState.allEvidence.length})
              </button>
            </div>
          </div>

          {/* Inspector Body */}
          <div className="flex-1 overflow-y-auto p-5 space-y-5 custom-scroll">
            {inspectorTab === 'selected' ? (
              <>
                <div className="bg-zinc-50 dark:bg-obsidian-850 cred-border rounded-xl p-3.5 space-y-2 font-mono text-xs">
                  <div className="flex items-center justify-between text-zinc-500">
                    <span>Page {inspectorState.selected.page}</span>
                    {inspectorState.selected.score > 0 && (
                      <span className="text-emerald-600 dark:text-emerald-400 font-semibold">
                        {Math.max(1, Math.min(100, Math.round(inspectorState.selected.score * 100)))}% relevance
                      </span>
                    )}
                  </div>
                  <div className="text-zinc-900 dark:text-white font-medium">
                    {inspectorState.selected.section || `Page ${inspectorState.selected.page}`}
                  </div>
                  <div className="text-[11px] text-zinc-400 truncate flex items-center space-x-1.5">
                    <FileText className="w-3 h-3 shrink-0" />
                    <span className="truncate">{inspectorState.selected.document}</span>
                  </div>
                </div>

                <div className="space-y-2">
                  <div className="flex items-center justify-between">
                    <span className="text-[10px] font-mono uppercase tracking-wider text-zinc-400">
                      Verbatim Source Passage
                    </span>
                    <button
                      type="button"
                      onClick={async () => {
                        const copied = await copyTextSafely(inspectorState.selected.text);
                        if (!isMountedRef.current) return;
                        if (!copied) {
                          showToast('Clipboard copy unavailable');
                          return;
                        }
                        setCopiedQuote(true);
                        if (copiedQuoteTimerRef.current !== null) {
                          window.clearTimeout(copiedQuoteTimerRef.current);
                        }
                        copiedQuoteTimerRef.current = window.setTimeout(() => {
                          copiedQuoteTimerRef.current = null;
                          if (isMountedRef.current) setCopiedQuote(false);
                        }, 1800);
                      }}
                      className="btn-ghost py-1 px-2 text-[11px]"
                    >
                      {copiedQuote ? (
                        <Check className="w-3 h-3 text-emerald-500" />
                      ) : (
                        <Copy className="w-3 h-3" />
                      )}
                      <span>{copiedQuote ? 'Copied' : 'Copy quote'}</span>
                    </button>
                  </div>
                  <blockquote className="text-sm font-serif text-zinc-800 dark:text-zinc-200 leading-relaxed bg-zinc-50/90 dark:bg-obsidian-850/90 p-5 rounded-xl border-l-2 border-indigo-500">
                    “{inspectorState.selected.text}”
                  </blockquote>
                </div>
              </>
            ) : (
              <div className="space-y-2.5">
                {inspectorState.allEvidence.map((ev, i) => {
                  const isCurrent = ev.chunk_id === inspectorState.selected.chunk_id;
                  return (
                    <button
                      key={ev.chunk_id || i}
                      type="button"
                      onClick={() => {
                        setInspectorState((prev) => (prev ? { ...prev, selected: ev } : null));
                        setInspectorTab('selected');
                      }}
                      className={`w-full text-left p-3.5 rounded-xl border transition-all space-y-1.5 ${
                        isCurrent
                          ? 'bg-indigo-500/[0.08] border-indigo-500/40'
                          : 'bg-zinc-50/80 dark:bg-obsidian-850 border-black/[0.05] dark:border-white/[0.06] hover:border-black/20 dark:hover:border-white/20'
                      }`}
                    >
                      <div className="flex items-center justify-between text-xs font-mono">
                        <span className="font-semibold text-zinc-900 dark:text-white truncate">
                          {getPaperDisplayInfo(ev.document).shortTitle} · p.{ev.page}
                        </span>
                        {ev.score > 0 && (
                          <span className="text-[10px] text-emerald-600 dark:text-emerald-400">
                            {Math.max(1, Math.min(100, Math.round(ev.score * 100)))}%
                          </span>
                        )}
                      </div>
                      <p className="text-xs text-zinc-600 dark:text-zinc-300 line-clamp-3 leading-relaxed">
                        {ev.text}
                      </p>
                    </button>
                  );
                })}
              </div>
            )}
          </div>

          <div className="p-4 border-t border-black/[0.06] dark:border-white/[0.06] bg-zinc-50/80 dark:bg-obsidian-850/80 flex items-center justify-between">
            <button
              type="button"
              onClick={() => setInspectorState(null)}
              className="btn-ghost text-xs"
            >
              Close
            </button>
            <button
              type="button"
              onClick={() => navigate('/documents')}
              className="btn-secondary text-xs"
            >
              Open Library
            </button>
          </div>
        </aside>
      )}
    </div>
  );
};
