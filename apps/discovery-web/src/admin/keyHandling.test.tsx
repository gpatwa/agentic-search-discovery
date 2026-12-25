import { fireEvent, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createAdminClient } from './api/client';
import { AdminApiError, messageFor, parseRetryAfter } from './api/errors';
import { createKeyStore, hintOf, KEY_STORAGE_NAME, keyRefusal } from './keyStore';
import { ACCOUNT, fakeApi, memoryKeyStore, renderConsole, SECRET } from './testing';

afterEach(() => { vi.restoreAllMocks(); });

describe('key store', () => {
  it('keeps the key in the given session storage only, and clears it', () => {
    const { keyStore, storage } = memoryKeyStore(false);
    expect(keyStore.read()).toBeNull();
    keyStore.save(SECRET);
    expect(storage.getItem(KEY_STORAGE_NAME)).toBe(SECRET);
    expect(keyStore.read()).toBe(SECRET);
    keyStore.clear();
    expect(storage.getItem(KEY_STORAGE_NAME)).toBeNull();
    expect(keyStore.read()).toBeNull();
  });

  it('uses window.sessionStorage by default, never localStorage', () => {
    const local = window.localStorage && typeof window.localStorage.setItem === 'function' ? vi.spyOn(window.localStorage, 'setItem') : null;
    const keyStore = createKeyStore();
    keyStore.save(SECRET);
    expect(window.sessionStorage.getItem(KEY_STORAGE_NAME)).toBe(SECRET);
    if (local) expect(local).not.toHaveBeenCalled();
    keyStore.clear();
    expect(window.sessionStorage.getItem(KEY_STORAGE_NAME)).toBeNull();
  });

  it('refuses public dpk_ keys, blanks and other text with a message that does not repeat the key', () => {
    const publicKey = 'dpk_publicvalue123456';
    expect(keyRefusal(publicKey)).toMatch(/public key/);
    expect(keyRefusal(publicKey)).not.toContain(publicKey);
    expect(keyRefusal('   ')).toMatch(/Paste/);
    expect(keyRefusal('hello world')).toMatch(/does not look like a secret API key/);
    expect(keyRefusal(` ${SECRET} `)).toBeNull();
    expect(hintOf(SECRET)).toBe('abc123');
  });
});

describe('admin API client', () => {
  it('sends the key in X-API-Key, never in the URL, and omits cookies', async () => {
    const fetchFn = fakeApi({ 'GET /v1/account': { body: ACCOUNT } });
    const client = createAdminClient({ getKey: () => SECRET, fetchFn });
    await client.account();
    const [url, init] = fetchFn.mock.calls[0];
    expect(String(url)).toBe('/api/discovery/v1/account');
    expect(String(url)).not.toContain(SECRET);
    expect((init?.headers as Record<string, string>)['X-API-Key']).toBe(SECRET);
    expect(init?.credentials).toBe('omit');
  });

  it.each([
    [401, { detail: 'A valid X-API-Key header is required.' }, {}, /did not accept this key/],
    [403, { detail: 'x', code: 'key_scope' }, {}, /secret key/],
    [404, { detail: 'No rule with that ID.' }, {}, /No rule with that ID\. It may have been deleted/],
    [409, { detail: 'a rewrite for that query already exists' }, {}, /Conflict: a rewrite for that query already exists\./],
    [422, { detail: [{ loc: ['body', 'condition'], msg: "Value error, a 'is' condition needs a query", input: { secret: SECRET } }] }, {}, /Check the form: condition: a 'is' condition needs a query\./],
    [429, { detail: 'rate limit exceeded' }, { 'retry-after': '90' }, /Try again in 2 minutes\./],
    [429, { detail: 'rate limit exceeded' }, { 'retry-after': '1' }, /Try again in 1 second\./],
    [503, { detail: 'Search analytics is not enabled.' }, {}, /Unavailable: Search analytics is not enabled\. Try again shortly\./],
  ])('gives a plain message for %i, without the key', async (status, body, headers, expected) => {
    const onUnauthorized = vi.fn();
    const client = createAdminClient({ getKey: () => SECRET, onUnauthorized, fetchFn: fakeApi({ 'GET /v1/usage': { status, body, headers } }) });
    const failure = await client.usage().catch((error: unknown) => error);
    expect(failure).toBeInstanceOf(AdminApiError);
    expect((failure as AdminApiError).status).toBe(status);
    expect((failure as AdminApiError).message).toMatch(expected);
    expect((failure as AdminApiError).message).not.toContain(SECRET);
    expect(onUnauthorized).toHaveBeenCalledTimes(status === 401 ? 1 : 0);
  });

  it('keeps the Retry-After wait on the error and reports a network failure plainly', async () => {
    const limited = createAdminClient({ getKey: () => SECRET, fetchFn: fakeApi({ 'GET /v1/usage': { status: 429, headers: { 'retry-after': '30' } } }) });
    expect(((await limited.usage().catch((error: unknown) => error)) as AdminApiError).retryAfterSeconds).toBe(30);
    const offline = createAdminClient({ getKey: () => SECRET, fetchFn: vi.fn().mockRejectedValue(new TypeError(`failed ${SECRET}`)) });
    const failure = (await offline.usage().catch((error: unknown) => error)) as AdminApiError;
    expect(failure.status).toBe(0);
    expect(failure.message).toMatch(/Could not reach the API/);
    expect(failure.message).not.toContain(SECRET);
    expect(parseRetryAfter('Wed, 16 Dec 2026 10:00:30 GMT', Date.parse('Wed, 16 Dec 2026 10:00:00 GMT'))).toBe(30);
    expect(messageFor(429, null, null)).toMatch(/Try again later/);
  });

  it('sends nothing without a key and signs out instead', async () => {
    const fetchFn = fakeApi({});
    const onUnauthorized = vi.fn();
    await expect(createAdminClient({ getKey: () => null, onUnauthorized, fetchFn }).listRules()).rejects.toThrow(/Sign in again/);
    expect(fetchFn).not.toHaveBeenCalled();
    expect(onUnauthorized).toHaveBeenCalled();
  });
});

describe('console sign-in and sign-out', () => {
  it('refuses a public key without calling the API', async () => {
    const { fetchFn, storage } = renderConsole('/admin', {}, { signedIn: false });
    fireEvent.change(screen.getByLabelText('Secret API key'), { target: { value: 'dpk_abcdefabcdef' } });
    fireEvent.click(screen.getByRole('button', { name: 'Sign in' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(/public key \(it starts with dpk_\)/);
    expect(fetchFn).not.toHaveBeenCalled();
    expect(storage.length).toBe(0);
  });

  it('checks the key with GET /v1/account, keeps it in session storage and opens the console', async () => {
    const { fetchFn, storage } = renderConsole('/admin/analytics', {}, { signedIn: false });
    const box = screen.getByLabelText('Secret API key');
    expect(box).toHaveAttribute('type', 'password');
    expect(box).toHaveAttribute('autocomplete', 'off');
    fireEvent.change(box, { target: { value: SECRET } });
    fireEvent.click(screen.getByRole('button', { name: 'Sign in' }));
    expect(await screen.findByRole('navigation', { name: 'Console sections' })).toBeInTheDocument();
    expect(storage.getItem(KEY_STORAGE_NAME)).toBe(SECRET);
    expect(fetchFn.mock.calls[0][0]).toBe('/api/discovery/v1/account');
    expect(screen.getByText('Key …abc123')).toBeInTheDocument();
    expect(document.body.textContent).not.toContain(SECRET);
  });

  it('does not keep a key the API refuses, and says why', async () => {
    const { storage } = renderConsole('/admin', { 'GET /v1/account': { status: 401, body: { detail: 'nope' } } }, { signedIn: false });
    fireEvent.change(screen.getByLabelText('Secret API key'), { target: { value: SECRET } });
    fireEvent.click(screen.getByRole('button', { name: 'Sign in' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(/did not accept this key/);
    expect(storage.length).toBe(0);
    expect(screen.getByLabelText('Secret API key')).toHaveValue(SECRET); // still there to correct; never echoed as text
  });

  it('signs out from the header: the key is removed and the sign-in form returns', async () => {
    const { storage } = renderConsole('/admin/rules', {});
    fireEvent.click(await screen.findByRole('button', { name: 'Sign out' }));
    expect(await screen.findByLabelText('Secret API key')).toBeInTheDocument();
    expect(screen.getByRole('status')).toHaveTextContent(/signed out/);
    expect(storage.getItem(KEY_STORAGE_NAME)).toBeNull();
  });

  it('signs out when the API answers 401 later (a revoked key)', async () => {
    const { storage } = renderConsole('/admin/rules', { 'GET /v1/account': { status: 401, body: { detail: 'revoked' } } });
    expect(await screen.findByLabelText('Secret API key')).toBeInTheDocument();
    expect(screen.getByRole('status')).toHaveTextContent(/did not accept this key/);
    expect(storage.getItem(KEY_STORAGE_NAME)).toBeNull();
  });

  it('never writes the key to the console or logs', async () => {
    const spies = (['log', 'info', 'warn', 'error', 'debug'] as const).map((level) => vi.spyOn(console, level));
    renderConsole('/admin/rules', { 'GET /v1/account': { status: 401 } });
    await screen.findByLabelText('Secret API key');
    for (const spy of spies) for (const call of spy.mock.calls) expect(JSON.stringify(call)).not.toContain(SECRET);
  });
});

describe('console navigation', () => {
  it('links every section by absolute path, even from a nested page, and sends unknown paths to the rules', async () => {
    renderConsole('/admin/rules/new', {});
    const nav = await screen.findByRole('navigation', { name: 'Console sections' });
    const hrefs = Array.from(nav.querySelectorAll('a')).map((link) => link.getAttribute('href'));
    expect(hrefs).toEqual(['/admin/proposals', '/admin/rules', '/admin/synonyms', '/admin/suggestions', '/admin/analytics', '/admin/import', '/admin/attributes', '/admin/keys']);
  });

  it('redirects an unknown console path to the rules page', async () => {
    renderConsole('/admin/nowhere/at/all', { 'GET /v1/merchandising/rules': { body: { rules: [] } } });
    expect(await screen.findByRole('heading', { level: 1, name: 'Merchandising rules' })).toBeInTheDocument();
  });
});

describe('confirm dialog focus', () => {
  it('returns focus to the opener after Cancel, and to the page title after the action is done', async () => {
    const { ConfirmDialog, PageHeader } = await import('./components');
    const { useState } = await import('react');
    const { render: draw } = await import('@testing-library/react');
    function Harness() {
      const [open, setOpen] = useState(false);
      const [gone, setGone] = useState(false);
      return <>
        <PageHeader title="Things" />
        {!gone && <button type="button" onClick={() => setOpen(true)}>Delete thing</button>}
        <ConfirmDialog open={open} title="Delete it?" confirmLabel="Delete" onCancel={() => setOpen(false)}
          onConfirm={() => { setOpen(false); setGone(true); }}>Gone for good.</ConfirmDialog>
      </>;
    }
    draw(<Harness />);
    const opener = screen.getByRole('button', { name: 'Delete thing' });
    opener.focus();
    fireEvent.click(opener);
    expect(screen.getByRole('button', { name: 'Cancel' })).toHaveFocus();
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(opener).toHaveFocus();
    fireEvent.click(opener);
    fireEvent.click(screen.getByRole('button', { name: 'Delete' }));
    expect(screen.getByRole('heading', { level: 1, name: 'Things' })).toHaveFocus();
  });
});
