import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { renderConsole, sentBodies, type Handler } from '../testing';

const USAGE = {
  plan: 'free', month: '2026-12', searches: 90, events: 7, products: 12,
  limits: { max_products: 100, max_searches_per_month: 100 }, resets_at: '2027-01-01T00:00:00Z',
};
const KEYS = [
  { key_hint: 'abc123', kind: 'secret', created_at: '2026-12-01T10:00:00Z', allowed_origins: [] },
  { key_hint: 'zzz999', kind: 'public', created_at: '2026-12-02T10:00:00Z', allowed_origins: ['https://shop.example.com'] },
];
const CREATED = { account_id: 'acct_1', name: 'Acme shop', api_key: 'dsk_BRAND_NEW_KEY_VALUE', key_hint: 'E_VALUE', kind: 'secret', allowed_origins: [] };

const routes = (over: Record<string, Handler> = {}): Record<string, Handler> => ({
  'GET /v1/usage': { body: USAGE },
  'GET /v1/account/keys': { body: { keys: KEYS } },
  ...over,
});
const open = async (over: Record<string, Handler> = {}) => {
  const view = renderConsole('/admin/keys', routes(over));
  await screen.findByRole('table', { name: 'Active keys' });
  return view;
};

afterEach(() => vi.unstubAllGlobals());

describe('Keys page: usage', () => {
  it('shows plan, month, counts, limits and the reset time, with a warning near the limit', async () => {
    await open();
    expect(await screen.findByText('Free')).toBeInTheDocument();
    expect(screen.getByText('2026-12')).toBeInTheDocument();
    expect(screen.getByText('90 of 100')).toBeInTheDocument();
    expect(screen.getByText('12 of 100')).toBeInTheDocument();
    expect(screen.getAllByText('Near limit')).toHaveLength(1);
    expect(screen.getByText(/Counters reset on/)).toBeInTheDocument();
  });

  it('says no limit when a limit is null', async () => {
    await open({ 'GET /v1/usage': { body: { ...USAGE, plan: 'usage', limits: { max_products: null, max_searches_per_month: null } } } });
    expect((await screen.findAllByText('Usage')).length).toBeGreaterThan(0);
    expect(screen.getByText('90 (no limit)')).toBeInTheDocument();
    expect(screen.getByText('12 (no limit)')).toBeInTheDocument();
    expect(screen.queryByText('Near limit')).toBeNull();
  });

  it('shows the 503 message while the keys table still renders', async () => {
    await open({ 'GET /v1/usage': { status: 503, body: { detail: 'Usage metering is not enabled.' } } });
    expect(await screen.findByText(/Usage metering is not enabled/)).toBeInTheDocument();
    expect(screen.getByRole('table', { name: 'Active keys' })).toBeInTheDocument();
  });
});

describe('Keys page: list', () => {
  it('shows hint, kind and origins', async () => {
    await open();
    const rows = screen.getAllByRole('row');
    expect(within(rows[1]).getByText('…abc123')).toBeInTheDocument();
    expect(within(rows[1]).getByText('Secret')).toBeInTheDocument();
    expect(within(rows[1]).getByText('This tab is signed in with this key')).toBeInTheDocument();
    expect(within(rows[2]).getByText('Public')).toBeInTheDocument();
    expect(within(rows[2]).getByText('https://shop.example.com')).toBeInTheDocument();
  });
});

describe('Keys page: create', () => {
  it('creates a secret key with only the kind', async () => {
    const { fetchFn } = await open({ 'POST /v1/account/keys': { status: 201, body: CREATED } });
    fireEvent.click(screen.getByRole('button', { name: 'Create key' }));
    await screen.findByRole('dialog', { name: 'Copy your new key now' });
    expect(sentBodies(fetchFn, 'POST', '/v1/account/keys')).toEqual([{ kind: 'secret' }]);
  });

  it('refuses bad origins without sending anything', async () => {
    const { fetchFn } = await open({ 'POST /v1/account/keys': { status: 201, body: CREATED } });
    fireEvent.click(screen.getByRole('radio', { name: /Public key/ }));
    const box = screen.getByLabelText('Allowed origins');
    const submit = () => fireEvent.click(screen.getByRole('button', { name: 'Create key' }));
    submit();
    expect(await screen.findByText('Enter at least one allowed origin.')).toBeInTheDocument();
    expect(box).toHaveAttribute('aria-invalid', 'true');
    for (const bad of ['http://shop.example.com', 'https://*.example.com', 'https://shop.example.com/path', 'not a url', 'https://a.com?x=1']) {
      fireEvent.change(box, { target: { value: bad } });
      submit();
      await waitFor(() => expect(document.getElementById('keys-origins-error')?.textContent).toContain(bad));
    }
    fireEvent.change(box, { target: { value: Array.from({ length: 21 }, (_, i) => `https://s${i}.example.com`).join('\n') } });
    submit();
    expect(await screen.findByText('Enter at most 20 origins.')).toBeInTheDocument();
    expect(sentBodies(fetchFn, 'POST', '/v1/account/keys')).toEqual([]);
  });

  it('sends normalised origins for a public key', async () => {
    const { fetchFn } = await open({ 'POST /v1/account/keys': { status: 201, body: { ...CREATED, kind: 'public', allowed_origins: ['https://shop.example.com'] } } });
    fireEvent.click(screen.getByRole('radio', { name: /Public key/ }));
    fireEvent.change(screen.getByLabelText('Allowed origins'), { target: { value: 'https://Shop.Example.com/\nhttp://localhost:3000' } });
    fireEvent.click(screen.getByRole('button', { name: 'Create key' }));
    await screen.findByRole('dialog', { name: 'Copy your new key now' });
    expect(sentBodies(fetchFn, 'POST', '/v1/account/keys')).toEqual([{ kind: 'public', allowed_origins: ['https://shop.example.com', 'http://localhost:3000'] }]);
  });

  it('shows the key once, copies it, and forgets it after closing', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    vi.stubGlobal('navigator', { ...navigator, clipboard: { writeText } });
    await open({ 'POST /v1/account/keys': { status: 201, body: CREATED } });
    fireEvent.click(screen.getByRole('button', { name: 'Create key' }));
    const dialog = await screen.findByRole('dialog', { name: 'Copy your new key now' });
    const input = within(dialog).getByLabelText('New API key') as HTMLInputElement;
    expect(input.value).toBe(CREATED.api_key);
    expect(input).toHaveAttribute('readonly');
    expect(within(dialog).getByText(/only time the key is shown/)).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Copy key' }));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith(CREATED.api_key));
    expect(await within(dialog).findByText('Copied')).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole('button', { name: 'I have stored the key' }));
    await waitFor(() => expect(screen.queryByLabelText('New API key')).toBeNull());
    expect(document.body.innerHTML).not.toContain(CREATED.api_key);
    expect(document.body.textContent).not.toContain(CREATED.api_key);
  });

  it('says so when copying fails', async () => {
    vi.stubGlobal('navigator', { ...navigator, clipboard: { writeText: vi.fn().mockRejectedValue(new Error('no')) } });
    await open({ 'POST /v1/account/keys': { status: 201, body: CREATED } });
    fireEvent.click(screen.getByRole('button', { name: 'Create key' }));
    const dialog = await screen.findByRole('dialog', { name: 'Copy your new key now' });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Copy key' }));
    expect(await within(dialog).findByText('Copy failed; select the key and copy it')).toBeInTheDocument();
  });

  it('shows the wait on a 429', async () => {
    await open({ 'POST /v1/account/keys': { status: 429, body: { detail: 'slow down' }, headers: { 'retry-after': '90' } } });
    fireEvent.click(screen.getByRole('button', { name: 'Create key' }));
    expect(await screen.findByText(/Try again in 2 minutes/)).toBeInTheDocument();
    expect(screen.queryByRole('dialog')).toBeNull();
  });
});

describe('Keys page: revoke', () => {
  it('asks first, Cancel sends nothing, confirm sends DELETE', async () => {
    let list = KEYS;
    const { fetchFn } = await open({
      'GET /v1/account/keys': () => ({ body: { keys: list } }),
      'DELETE /v1/account/keys/zzz999': () => { list = [KEYS[0]]; return { status: 204 }; },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Revoke key ending zzz999' }));
    const dialog = await screen.findByRole('alertdialog', { name: 'Revoke this key?' });
    expect(within(dialog).getByText(/…zzz999/)).toBeInTheDocument();
    expect(within(dialog).getByText(/stop working at once/)).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }));
    expect(fetchFn.mock.calls.some(([, init]) => init?.method === 'DELETE')).toBe(false);

    fireEvent.click(screen.getByRole('button', { name: 'Revoke key ending zzz999' }));
    fireEvent.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Revoke key' }));
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Revoke key ending zzz999' })).toBeNull());
    expect(fetchFn.mock.calls.filter(([, init]) => init?.method === 'DELETE').map(([url]) => String(url))).toEqual(['/api/discovery/v1/account/keys/zzz999']);
  });

  it('warns before revoking the key this tab uses, then shows the sign-in form', async () => {
    await open({ 'DELETE /v1/account/keys/abc123': { status: 204 } });
    fireEvent.click(screen.getByRole('button', { name: 'Revoke key ending abc123' }));
    const dialog = await screen.findByRole('alertdialog');
    expect(within(dialog).getByText(/signs this tab out/)).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Revoke key' }));
    expect(await screen.findByText(/You revoked the key this tab was using/)).toBeInTheDocument();
    expect(screen.getByLabelText(/key/i, { selector: 'input' })).toBeInTheDocument();
  });
});
