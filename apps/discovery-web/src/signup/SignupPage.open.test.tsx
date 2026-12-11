import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import SignupPage from './SignupPage';
import type { SignupConfig } from './config';

const KEY = 'sk_test_SECRETKEYVALUE123456';
const config: SignupConfig = { mode: 'open', apiBaseUrl: '', quickstartUrl: 'https://docs.example/quickstart', oidc: null };
const created = () => new Response(JSON.stringify({ account_id: 'acc_1', name: 'Acme', api_key: KEY, key_hint: '3456' }), { status: 201 });

async function submitName(fetchFn: typeof fetch) {
  render(<SignupPage config={config} fetchFn={fetchFn} />);
  fireEvent.change(screen.getByLabelText('Account name'), { target: { value: 'Acme' } });
  fireEvent.click(screen.getByRole('button', { name: 'Create account' }));
}

// Node 25 ships a global localStorage that shadows jsdom's and has no methods without a backing file; use an in-memory one.
function memoryStorage(): Storage {
  const map = new Map<string, string>();
  return {
    get length() { return map.size; },
    clear: () => map.clear(),
    getItem: (k) => map.get(k) ?? null,
    key: (i) => [...map.keys()][i] ?? null,
    removeItem: (k) => { map.delete(k); },
    setItem: (k, v) => { map.set(k, String(v)); },
  };
}
const dump = (storage: Storage) => JSON.stringify(Array.from({ length: storage.length }, (_, i) => [storage.key(i), storage.getItem(storage.key(i)!)]));

describe('open sign-up', () => {
  const spies: ReturnType<typeof vi.spyOn>[] = [];
  beforeEach(() => {
    vi.stubGlobal('localStorage', memoryStorage()); sessionStorage.clear();
    for (const m of ['log', 'info', 'warn', 'error', 'debug'] as const) spies.push(vi.spyOn(console, m).mockImplementation(() => undefined));
  });
  afterEach(() => { spies.length = 0; vi.restoreAllMocks(); vi.unstubAllGlobals(); });

  it('creates an account, shows the key once and never leaks it', async () => {
    const fetchFn = vi.fn().mockResolvedValue(created());
    const writeText = vi.fn().mockResolvedValue(undefined);
    vi.stubGlobal('navigator', { ...navigator, clipboard: { writeText } });
    await submitName(fetchFn as unknown as typeof fetch);
    const input = await screen.findByLabelText('API key');
    expect(input).toHaveValue(KEY);
    const [url, init] = fetchFn.mock.calls[0];
    expect(url).toBe('/api/discovery/v1/accounts');
    expect(init.method).toBe('POST');
    expect(JSON.parse(init.body)).toEqual({ name: 'Acme' });
    expect(Object.keys(init.headers).map((h) => h.toLowerCase())).not.toContain('authorization');
    expect(screen.getByText(/Store it now\. It won't be shown again\./)).toBeInTheDocument();
    expect(screen.getByText('acc_1')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Copy key' }));
    await waitFor(() => expect(screen.getByText('Copied')).toBeInTheDocument());
    expect(writeText).toHaveBeenCalledWith(KEY);

    expect(dump(localStorage)).not.toContain(KEY);
    expect(dump(sessionStorage)).not.toContain(KEY);
    expect(window.location.href).not.toContain(KEY);
    expect(document.title).not.toContain(KEY);
    for (const spy of spies) for (const call of spy.mock.calls) expect(JSON.stringify(call)).not.toContain(KEY);

    fireEvent.click(screen.getByRole('button', { name: "I've stored my key" }));
    expect(screen.queryByLabelText('API key')).not.toBeInTheDocument();
    expect(document.body.innerHTML).not.toContain(KEY);
    expect(screen.getByText(/Done/)).toBeInTheDocument();
  });

  it('reports a copy failure', async () => {
    vi.stubGlobal('navigator', { ...navigator, clipboard: { writeText: vi.fn().mockRejectedValue(new Error('no')) } });
    await submitName(vi.fn().mockResolvedValue(created()) as unknown as typeof fetch);
    await screen.findByLabelText('API key');
    fireEvent.click(screen.getByRole('button', { name: 'Copy key' }));
    await waitFor(() => expect(screen.getByText('Copy failed. Select the key and copy it by hand.')).toBeInTheDocument());
  });

  it.each([
    [404, undefined, 'Sign-up is turned off on this server.'],
    [409, undefined, 'An account already exists for this sign-in.'],
    [429, '120', '2 minutes'],
  ])('maps status %i to a message', async (status, retryAfter, text) => {
    const headers = retryAfter ? { 'Retry-After': retryAfter } : undefined;
    await submitName(vi.fn().mockResolvedValue(new Response('{}', { status, headers })) as unknown as typeof fetch);
    expect(await screen.findByRole('alert')).toHaveTextContent(text);
    expect(screen.getByLabelText('Account name')).toBeInTheDocument();
  });

  it('reports a network failure', async () => {
    await submitName(vi.fn().mockRejectedValue(new TypeError('Failed to fetch')) as unknown as typeof fetch);
    expect(await screen.findByRole('alert')).toHaveTextContent('Could not reach the API');
  });

  it('shows a notice and the quickstart link when sign-up is off', () => {
    render(<SignupPage config={{ ...config, mode: 'off' }} />);
    expect(screen.getByText(/Sign-up is not available/)).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Read the quickstart' })).toHaveAttribute('href', 'https://docs.example/quickstart');
    expect(screen.queryByLabelText('Account name')).not.toBeInTheDocument();
  });
});
