// Test helpers for the console: a fake API answering by method and path, and a rendered console at a given URL.
import { render } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router';
import { vi } from 'vitest';
import AdminConsole from './AdminConsole';
import { createKeyStore, type KeyStore } from './keyStore';

export const SECRET = 'dsk_secretvalue_for_tests_only_abc123';

export type Reply = { status?: number; body?: unknown; headers?: Record<string, string> };
export type Handler = Reply | ((body: unknown, url: URL) => Reply);

/** A fetch stub. ``routes`` maps "METHOD /path" (no /api/discovery prefix, no query) to a reply. */
export function fakeApi(routes: Record<string, Handler>) {
  const fetchFn = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), 'http://console.test');
    const method = (init?.method ?? 'GET').toUpperCase();
    const path = url.pathname.replace(/^\/api\/discovery/, '');
    const handler = routes[`${method} ${path}`];
    const body = typeof init?.body === 'string' ? JSON.parse(init.body) : undefined;
    const reply: Reply = handler === undefined ? { status: 404, body: { detail: 'Not Found' } } : typeof handler === 'function' ? handler(body, url) : handler;
    const status = reply.status ?? 200;
    return new Response(status === 204 ? null : JSON.stringify(reply.body ?? {}), {
      status, headers: { 'content-type': 'application/json', ...(reply.headers ?? {}) },
    });
  });
  return fetchFn;
}

export const ACCOUNT = {
  account_id: 'acct_1', name: 'Acme shop', created_at: '2026-12-01T10:00:00Z', product_count: 12, vector_profile: 'balanced',
  search: 'lexical', index_vector_profile: null, reindex_needed: false, rebuild_in_progress: false, plan: 'free',
};

/** A key store backed by a fresh in-memory Storage, optionally already holding the test key. */
export function memoryKeyStore(signedIn = true): { keyStore: KeyStore; storage: Storage } {
  const data = new Map<string, string>();
  const storage = {
    getItem: (name: string) => data.get(name) ?? null,
    setItem: (name: string, value: string) => { data.set(name, value); },
    removeItem: (name: string) => { data.delete(name); },
    clear: () => data.clear(),
    key: (index: number) => Array.from(data.keys())[index] ?? null,
    get length() { return data.size; },
  } as Storage;
  const keyStore = createKeyStore(storage);
  if (signedIn) keyStore.save(SECRET);
  return { keyStore, storage };
}

export function renderConsole(path: string, routes: Record<string, Handler>, options: { signedIn?: boolean } = {}) {
  const fetchFn = fakeApi({ 'GET /v1/account': { body: ACCOUNT }, ...routes });
  const { keyStore, storage } = memoryKeyStore(options.signedIn ?? true);
  const view = render(<MemoryRouter initialEntries={[path]}>
    <Routes><Route path="/admin/*" element={<AdminConsole keyStore={keyStore} fetchFn={fetchFn} />} /></Routes>
  </MemoryRouter>);
  return { ...view, fetchFn, keyStore, storage };
}

/** The parsed JSON bodies sent to "METHOD /path". */
export function sentBodies(fetchFn: ReturnType<typeof fakeApi>, method: string, path: string): unknown[] {
  return fetchFn.mock.calls
    .filter(([input, init]) => (init?.method ?? 'GET').toUpperCase() === method && new URL(String(input), 'http://console.test').pathname === `/api/discovery${path}`)
    .map(([, init]) => (typeof init?.body === 'string' ? JSON.parse(init.body) : undefined));
}
