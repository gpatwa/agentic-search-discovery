import { AlertCircle } from 'lucide-react';
import { useEffect, useId, useRef, type ReactNode } from 'react';

// The native <dialog> is used for every modal. Radix Dialog was not used: its scroll lock (react-remove-scroll) adds a
// <style> element at runtime, which the strict Content-Security-Policy (style-src 'self') blocks.

type DialogProps = {
  open: boolean;
  title: string;
  children?: ReactNode;
  /** Called on Cancel, Escape, or a click on the backdrop. Not called while ``busy``. */
  onClose(): void;
  /** Buttons and the like; the first element with ``data-autofocus`` gets focus when the dialog opens. */
  footer?: ReactNode;
  busy?: boolean;
  role?: 'dialog' | 'alertdialog';
  className?: string;
  /** Where focus goes on close instead of the opener, when it returns an element (the opener may be gone). */
  finalFocus?: () => HTMLElement | null;
};

/** A modal dialog: focus moves inside on open (to ``[data-autofocus]`` or the first control), the rest of the page is
 * inert, Escape closes it, and focus returns to the control that opened it. */
export function Modal({ open, title, children, onClose, footer, busy = false, role = 'dialog', className, finalFocus }: DialogProps) {
  const ref = useRef<HTMLDialogElement>(null);
  const opener = useRef<HTMLElement | null>(null);
  const titleId = useId();
  const bodyId = useId();
  const closeRef = useRef(onClose);
  closeRef.current = onClose;
  const busyRef = useRef(busy);
  busyRef.current = busy;
  const finalRef = useRef(finalFocus);
  finalRef.current = finalFocus;

  useEffect(() => {
    const dialog = ref.current;
    if (!dialog) return;
    if (open && !dialog.open) {
      opener.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
      dialog.showModal();
      const target = dialog.querySelector<HTMLElement>('[data-autofocus]')
        ?? dialog.querySelector<HTMLElement>('input, select, textarea, button:not([disabled])');
      target?.focus();
    } else if (!open && dialog.open) {
      dialog.close();
    }
    if (!open && opener.current) {
      const back = finalRef.current?.() ?? opener.current;
      opener.current = null;
      if (back.isConnected) back.focus();
    }
  }, [open]);

  useEffect(() => () => { if (ref.current?.open) ref.current.close(); }, []);

  return <dialog
    ref={ref}
    className={`admin-dialog${className ? ` ${className}` : ''}`}
    role={role === 'alertdialog' ? 'alertdialog' : undefined}
    aria-modal="true"
    aria-labelledby={titleId}
    aria-describedby={children ? bodyId : undefined}
    onCancel={(event) => { event.preventDefault(); if (!busyRef.current) closeRef.current(); }}
    onClick={(event) => { if (event.target === ref.current && !busyRef.current) closeRef.current(); }}
  >
    {open && <div className="admin-dialog-inner">
      <h2 id={titleId}>{title}</h2>
      {children && <div id={bodyId} className="admin-dialog-body">{children}</div>}
      {footer && <div className="admin-dialog-actions">{footer}</div>}
    </div>}
  </dialog>;
}

type ConfirmProps = {
  open: boolean;
  title: string;
  /** What will happen, in plain words. */
  children: ReactNode;
  confirmLabel: string;
  onConfirm(): void;
  onCancel(): void;
  busy?: boolean;
  error?: string | null;
  /** ``danger`` (the default) for things that cannot be undone; ``primary`` for approving or turning something on. */
  tone?: 'danger' | 'primary';
};

/** Asks before something that cannot be undone. Focus starts on Cancel, the safe choice. After Cancel, focus returns to
 * the button that opened it; after the action is done, to the page title, because that button's row is usually gone. */
export function ConfirmDialog({ open, title, children, confirmLabel, onConfirm, onCancel, busy = false, error = null, tone = 'danger' }: ConfirmProps) {
  const confirmed = useRef(false);
  const cancel = () => { confirmed.current = false; onCancel(); };
  const finalFocus = () => {
    const done = confirmed.current;
    confirmed.current = false;
    return done ? document.querySelector<HTMLElement>('.admin-page-title') : null;
  };
  return <Modal open={open} title={title} onClose={cancel} busy={busy} role="alertdialog" finalFocus={finalFocus}
    footer={<>
      <button type="button" className="admin-button secondary" data-autofocus onClick={cancel} disabled={busy}>Cancel</button>
      <button type="button" className={tone === 'danger' ? 'admin-button danger' : 'admin-button'} onClick={() => { confirmed.current = true; onConfirm(); }} disabled={busy}>{busy ? 'Working…' : confirmLabel}</button>
    </>}>
    {children}
    {error && <ErrorNotice message={error} />}
  </Modal>;
}

export function ErrorNotice({ message, onRetry }: { message: string; onRetry?: () => void }) {
  return <div className="admin-error" role="alert">
    <AlertCircle size={17} aria-hidden="true" />
    <span>{message}</span>
    {onRetry && <button type="button" className="admin-button secondary" onClick={onRetry}>Retry</button>}
  </div>;
}

export function Loading({ label }: { label: string }) {
  return <div className="admin-loading" role="status"><span className="loader" aria-hidden="true" /><span>{label}</span></div>;
}

export function EmptyState({ children }: { children: ReactNode }) {
  return <div className="admin-empty"><p>{children}</p></div>;
}

/** The page's title. Focused after in-console navigation (see AdminLayout), so screen readers hear the new page. */
export function PageHeader({ title, description, actions }: { title: string; description?: ReactNode; actions?: ReactNode }) {
  return <header className="admin-page-header">
    <div>
      <h1 tabIndex={-1} className="admin-page-title">{title}</h1>
      {description && <p className="admin-page-description">{description}</p>}
    </div>
    {actions && <div className="admin-page-actions">{actions}</div>}
  </header>;
}

export const formatDateTime = (iso: string | null | undefined): string => {
  if (!iso) return '—';
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? iso : date.toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' });
};

export const formatPercent = (rate: number): string => `${(rate * 100).toFixed(rate > 0 && rate < 0.1 ? 1 : 0)}%`;
