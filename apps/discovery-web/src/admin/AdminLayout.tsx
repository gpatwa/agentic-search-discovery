import * as Toast from '@radix-ui/react-toast';
import { BarChart3, Compass, Inbox, KeyRound, ListChecks, LogOut, Replace, Shuffle, Sparkles, Upload } from 'lucide-react';
import { useEffect, useRef } from 'react';
import { NavLink, Outlet, useLocation } from 'react-router';
import { ErrorNotice } from './components';
import { useAdmin, useLoad } from './context';

type Props = { toasts: { id: number; message: string }[]; onToastClosed(id: number): void };

const SECTIONS = [
  { to: 'proposals', label: 'Proposals', icon: Inbox },
  { to: 'rules', label: 'Merchandising rules', icon: Shuffle },
  { to: 'synonyms', label: 'Synonyms and rewrites', icon: Replace },
  { to: 'suggestions', label: 'Query suggestions', icon: Sparkles },
  { to: 'analytics', label: 'Search analytics', icon: BarChart3 },
  { to: 'import', label: 'Import products', icon: Upload },
  { to: 'attributes', label: 'Searchable attributes', icon: ListChecks },
  { to: 'keys', label: 'Keys and usage', icon: KeyRound },
] as const;

export function AdminLayout({ toasts, onToastClosed }: Props) {
  const { keyHint, signOut, proposalCount } = useAdmin();
  const account = useLoad((client) => client.account());
  const location = useLocation();
  const first = useRef(true);
  const main = useRef<HTMLElement>(null);

  // After in-console navigation, move focus to the new page's title so keyboard and screen-reader users start there.
  useEffect(() => {
    if (first.current) { first.current = false; return; }
    const title = main.current?.querySelector<HTMLElement>('.admin-page-title');
    (title ?? main.current)?.focus();
  }, [location.pathname]);

  return <Toast.Provider swipeDirection="right" duration={5000} label="Notification">
    <div className="admin-shell">
      <a className="admin-skip" href="#admin-main">Skip to content</a>
      <header className="admin-topbar">
        <div className="brand"><Compass size={22} aria-hidden="true" /><span>AGENTIC SEARCH DISCOVERY / ADMIN</span></div>
        <div className="admin-account">
          {account.data && <span>{account.data.name} · {account.data.plan === 'free' ? 'Free plan' : 'Usage plan'}</span>}
          <span className="admin-key-hint">Key …{keyHint}</span>
          <button type="button" className="admin-button secondary" onClick={() => signOut()}><LogOut size={15} aria-hidden="true" />Sign out</button>
        </div>
      </header>
      {account.error && <ErrorNotice message={account.error} onRetry={account.reload} />}
      <div className="admin-body">
        <nav className="admin-nav" aria-label="Console sections">
          <ul>
            {SECTIONS.map(({ to, label, icon: Icon }) => <li key={to}>
              <NavLink to={`/admin/${to}`}><Icon size={16} aria-hidden="true" />{label}
                {to === 'proposals' && proposalCount !== null && proposalCount > 0 && <>
                  <span className="admin-nav-count" aria-hidden="true">{proposalCount}</span>
                  <span className="admin-visually-hidden">, {proposalCount} waiting</span>
                </>}
              </NavLink>
            </li>)}
          </ul>
        </nav>
        <main id="admin-main" ref={main} tabIndex={-1} className="admin-main"><Outlet /></main>
      </div>
    </div>
    {toasts.map((toast) => <Toast.Root key={toast.id} className="admin-toast" onOpenChange={(open) => { if (!open) onToastClosed(toast.id); }}>
      <Toast.Title>{toast.message}</Toast.Title>
      <Toast.Close className="admin-toast-close" aria-label="Dismiss notification">×</Toast.Close>
    </Toast.Root>)}
    <Toast.Viewport className="admin-toast-viewport" />
  </Toast.Provider>;
}
