import { createContext, useCallback, useContext, useEffect, useRef, useState } from 'react';
import type { AdminClient } from './api/client';
import { errorMessage } from './api/errors';

export type AdminContextValue = {
  client: AdminClient;
  /** The hint (last six characters) of the key this tab is signed in with, to warn before revoking it. */
  keyHint: string;
  signOut(reason?: string): void;
  /** A short success message, announced politely and shown as a toast. */
  notify(message: string): void;
  /** How many items wait for a person (suggested rewrites, disabled rules, disabled synonym sets); null when unknown. */
  proposalCount: number | null;
  /** Reloads ``proposalCount``; call after anything that changes a rewrite status or a rule or set being enabled. */
  refreshProposals(): void;
};

export const AdminContext = createContext<AdminContextValue | null>(null);

export function useAdmin(): AdminContextValue {
  const value = useContext(AdminContext);
  if (!value) throw new Error('useAdmin must be used inside the admin console');
  return value;
}

export type Loaded<T> = { data: T | null; error: string | null; loading: boolean; reload(): void };

/** Loads data with the console's client; ignores answers that arrive after unmount or after a newer load. */
export function useLoad<T>(load: (client: AdminClient) => Promise<T>, deps: readonly unknown[] = []): Loaded<T> {
  const { client } = useAdmin();
  const [state, setState] = useState<{ data: T | null; error: string | null; loading: boolean }>({ data: null, error: null, loading: true });
  const [tick, setTick] = useState(0);
  const latest = useRef(0);
  useEffect(() => {
    const id = ++latest.current;
    setState((previous) => ({ ...previous, loading: true, error: null }));
    load(client).then(
      (data) => { if (latest.current === id) setState({ data, error: null, loading: false }); },
      (error: unknown) => { if (latest.current === id) setState((previous) => ({ data: previous.data, error: errorMessage(error), loading: false })); },
    );
    return () => { latest.current += 1; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [client, tick, ...deps]);
  const reload = useCallback(() => setTick((value) => value + 1), []);
  return { ...state, reload };
}
