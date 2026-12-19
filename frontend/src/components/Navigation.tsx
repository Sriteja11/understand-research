import React, { useEffect, useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { BookOpen, MessageSquare, Library, ShieldCheck, Sun, Moon } from 'lucide-react';
import { fetchDocuments } from '../api/documents';
import { DocumentItem } from '../types';

interface NavigationProps {
  isDark?: boolean;
  onToggleTheme?: () => void;
}

const NAV_ITEMS = [
  { key: 'chat', path: '/chat', label: 'Inquiry', icon: MessageSquare },
  { key: 'documents', path: '/documents', label: 'Library', icon: Library },
  { key: 'evaluation', path: '/evaluation', label: 'Verification', icon: ShieldCheck },
] as const;

export const Navigation: React.FC<NavigationProps> = ({ isDark, onToggleTheme }) => {
  const location = useLocation();
  const navigate = useNavigate();
  const [indexedCount, setIndexedCount] = useState<number | null>(null);

  const activeIndex = location.pathname.startsWith('/documents')
    ? 1
    : location.pathname.startsWith('/evaluation')
    ? 2
    : 0;

  useEffect(() => {
    let mounted = true;
    const controller = new AbortController();

    const syncCount = async (force = false) => {
      try {
        const docs = await fetchDocuments({ force, signal: controller.signal });
        if (!mounted) return;
        const ready = docs.filter((d) => d.status === 'COMPLETED').length;
        setIndexedCount(ready);
      } catch {
        // leave null on offline/aborted error
      }
    };

    void syncCount(false);

    const handleUpdate = (e: Event) => {
      const detail = (e as CustomEvent<DocumentItem[]>).detail;
      if (Array.isArray(detail)) {
        setIndexedCount(detail.filter((d) => d.status === 'COMPLETED').length);
      } else {
        void syncCount(true);
      }
    };

    window.addEventListener('ur-corpus-updated', handleUpdate);
    return () => {
      mounted = false;
      controller.abort();
      window.removeEventListener('ur-corpus-updated', handleUpdate);
    };
  }, []);

  return (
    <header className="bg-white/85 dark:bg-obsidian-900/85 backdrop-blur-xl border-b border-black/[0.06] dark:border-white/[0.06] sticky top-0 z-40 shrink-0">
      <div className="max-w-7xl mx-auto px-3 sm:px-6 h-14 flex items-center justify-between gap-2">
        {/* Brand & Identity */}
        <button
          type="button"
          onClick={() => navigate('/chat')}
          className="flex items-center space-x-2.5 text-left rounded-lg focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500/40 shrink-0 group"
          aria-label="Understand Research home"
        >
          <div className="w-8 h-8 rounded-xl bg-zinc-900 dark:bg-white text-white dark:text-zinc-950 flex items-center justify-center shadow-sm border border-black/10 dark:border-white/20 transition-transform duration-150 group-hover:scale-[1.03] group-active:scale-95">
            <BookOpen className="w-4 h-4" strokeWidth={2.1} />
          </div>
          <div className="hidden sm:block">
            <div className="text-xs font-semibold tracking-tight text-zinc-900 dark:text-zinc-100 leading-tight">
              Understand Research
            </div>
            <p className="text-[11px] text-zinc-500 dark:text-zinc-400 font-normal tracking-tight hidden md:block leading-tight">
              Evidence-grounded academic intelligence
            </p>
          </div>
        </button>

        {/* Center Segmented Tab Switcher with Smooth Sliding Pill */}
        <nav
          aria-label="Primary workspace navigation"
          className="relative grid grid-cols-3 p-1 rounded-xl bg-zinc-200/75 dark:bg-obsidian-950 border border-black/[0.06] dark:border-white/[0.08] shadow-inner min-w-[232px] sm:min-w-[330px]"
        >
          {/* Animated Active Pill Indicator */}
          <div
            aria-hidden="true"
            className="nav-active-pill absolute inset-y-1 left-1 w-[calc((100%-0.5rem)/3)] rounded-lg transition-transform duration-200 ease-out pointer-events-none"
            style={{
              transform: `translateX(${activeIndex * 100}%)`,
            }}
          />

          {NAV_ITEMS.map((item, idx) => {
            const Icon = item.icon;
            const isActive = activeIndex === idx;
            return (
              <button
                key={item.key}
                type="button"
                aria-current={isActive ? 'page' : undefined}
                onClick={() => navigate(item.path)}
                className={`relative z-10 flex items-center justify-center space-x-1.5 px-2.5 sm:px-3.5 py-1.5 rounded-lg text-[11px] sm:text-xs font-medium whitespace-nowrap select-none transition-colors duration-150 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500/40 ${
                  isActive
                    ? 'text-zinc-950 dark:text-white'
                    : 'text-zinc-600 dark:text-zinc-400 hover:text-zinc-900 dark:hover:text-zinc-100'
                }`}
              >
                <Icon
                  className={`w-3.5 h-3.5 shrink-0 transition-opacity ${
                    isActive ? 'opacity-100' : 'opacity-70'
                  }`}
                />
                <span>{item.label}</span>
              </button>
            );
          })}
        </nav>

        {/* Right Live Library Status & Theme Switcher */}
        <div className="flex items-center space-x-2 shrink-0">
          {indexedCount !== null && (
            <button
              type="button"
              onClick={() => navigate('/documents')}
              className="hidden lg:inline-flex items-center space-x-2 text-[11px] font-mono text-zinc-600 dark:text-zinc-300 hover:text-zinc-950 dark:hover:text-white px-2.5 py-1.5 rounded-lg bg-zinc-100/90 dark:bg-obsidian-850 hover:bg-zinc-200/70 dark:hover:bg-obsidian-800 border border-black/[0.06] dark:border-white/[0.07] transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500/40"
              title="Open Paper Library"
            >
              <span className="w-1.5 h-1.5 rounded-full bg-emerald-500" />
              <span>
                {indexedCount} {indexedCount === 1 ? 'Paper' : 'Papers'} Ready
              </span>
            </button>
          )}

          {onToggleTheme && (
            <button
              type="button"
              onClick={onToggleTheme}
              className="btn-secondary p-2 rounded-lg"
              aria-label={isDark ? 'Switch to light mode' : 'Switch to dark mode'}
              title={isDark ? 'Switch to light mode' : 'Switch to dark mode'}
            >
              {isDark ? (
                <Sun className="w-4 h-4 text-zinc-200" />
              ) : (
                <Moon className="w-4 h-4 text-zinc-700" />
              )}
            </button>
          )}
        </div>
      </div>
    </header>
  );
};
