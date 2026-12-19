import React, { Suspense, lazy, useCallback, useEffect, useRef, useState } from 'react';
import { Routes, Route, Navigate, useLocation } from 'react-router-dom';
import { Navigation } from './components/Navigation';
import { ErrorBoundary } from './components/ErrorBoundary';
import { ChatPage } from './pages/ChatPage';

function lazyWithRetry<T extends React.ComponentType<Record<string, never>>>(
  importer: () => Promise<{ default: T }>
): React.LazyExoticComponent<T> {
  return lazy(() =>
    importer().catch(
      () =>
        new Promise<{ default: T }>((resolve, reject) => {
          window.setTimeout(() => {
            importer().then(resolve, reject);
          }, 150);
        })
    )
  );
}

const DocumentsPage = lazyWithRetry(() =>
  import('./pages/DocumentsPage').then((m) => ({ default: m.DocumentsPage }))
);
const EvaluationPage = lazyWithRetry(() =>
  import('./pages/EvaluationPage').then((m) => ({ default: m.EvaluationPage }))
);

function readStoredTheme(): 'dark' | 'light' | null {
  try {
    const stored = localStorage.getItem('ur-theme');
    if (stored === 'dark' || stored === 'light') return stored;
  } catch {
    // ignore storage access errors
  }
  return null;
}

function getInitialDarkTheme(): boolean {
  const stored = readStoredTheme();
  if (stored) return stored === 'dark';
  return typeof window !== 'undefined' && window.matchMedia('(prefers-color-scheme: dark)').matches;
}

const RouteLoadingFallback: React.FC = () => (
  <div className="max-w-7xl w-full mx-auto px-4 sm:px-6 py-8 sm:py-10 flex-1">
    <div className="grid grid-cols-1 md:grid-cols-3 gap-5">
      {[1, 2, 3].map((n) => (
        <div
          key={n}
          className="h-44 bg-white dark:bg-obsidian-900 rounded-2xl p-6 cred-border animate-pulse"
        />
      ))}
    </div>
  </div>
);

export const App: React.FC = () => {
  const location = useLocation();
  const isChatRoute = location.pathname.startsWith('/chat') || location.pathname === '/';

  const [isDark, setIsDark] = useState<boolean>(getInitialDarkTheme);
  const [routeRetryKey, setRouteRetryKey] = useState<number>(0);
  const hasExplicitThemeRef = useRef<boolean>(readStoredTheme() !== null);

  useEffect(() => {
    if (isDark) {
      document.documentElement.classList.add('dark');
    } else {
      document.documentElement.classList.remove('dark');
    }
  }, [isDark]);

  // Follow system theme changes unless user explicitly chose a theme, and stay synced if html.dark mutates
  useEffect(() => {
    const media = window.matchMedia('(prefers-color-scheme: dark)');
    const handleMediaChange = (e: MediaQueryListEvent) => {
      if (!hasExplicitThemeRef.current) {
        setIsDark(e.matches);
      }
    };
    media.addEventListener('change', handleMediaChange);

    const observer = new MutationObserver(() => {
      const domDark = document.documentElement.classList.contains('dark');
      setIsDark((prev) => (prev === domDark ? prev : domDark));
    });
    observer.observe(document.documentElement, {
      attributes: true,
      attributeFilter: ['class'],
    });

    return () => {
      media.removeEventListener('change', handleMediaChange);
      observer.disconnect();
    };
  }, []);

  const toggleTheme = useCallback(() => {
    setIsDark((prev) => {
      const next = !prev;
      hasExplicitThemeRef.current = true;
      try {
        localStorage.setItem('ur-theme', next ? 'dark' : 'light');
      } catch {
        // ignore storage write errors
      }
      return next;
    });
  }, []);

  const handleRouteRetry = useCallback(() => {
    setRouteRetryKey((prev) => prev + 1);
  }, []);

  return (
    <div
      className={`${
        isChatRoute ? 'h-dvh overflow-hidden' : 'min-h-screen'
      } bg-[#f8f9fa] dark:bg-obsidian-950 text-zinc-900 dark:text-zinc-100 flex flex-col selection:bg-indigo-500/20 selection:text-indigo-500 dark:selection:text-indigo-300`}
    >
      <Navigation isDark={isDark} onToggleTheme={toggleTheme} />
      <div className="flex-1 flex flex-col min-h-0">
        <ErrorBoundary
          key={`${location.pathname}-${routeRetryKey}`}
          fallbackTitle="Unable to load this workspace view"
          onRetry={handleRouteRetry}
        >
          <Suspense fallback={<RouteLoadingFallback />}>
            <Routes>
              <Route path="/" element={<Navigate to="/chat" replace />} />
              <Route path="/chat" element={<ChatPage />} />
              <Route path="/chat/:sessionId" element={<ChatPage />} />
              <Route path="/documents" element={<DocumentsPage />} />
              <Route path="/evaluation" element={<EvaluationPage />} />
              <Route path="*" element={<Navigate to="/chat" replace />} />
            </Routes>
          </Suspense>
        </ErrorBoundary>
      </div>
    </div>
  );
};

export default App;
