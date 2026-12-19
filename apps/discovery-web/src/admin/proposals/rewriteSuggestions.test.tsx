import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { renderConsole, sentBodies } from '../testing';

beforeAll(() => {
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} });
});
afterEach(() => { cleanup(); vi.useRealTimers(); });

const status = (over = {}) => ({
  available: true, provider: 'scripted', enabled: true, automatic: true, interval_seconds: 21600, state: 'succeeded',
  last_run_started_at: '2026-12-01T09:59:00Z', last_run_finished_at: '2026-12-01T10:00:00Z', last_run_trigger: 'schedule',
  next_run_at: '2026-12-01T16:00:00Z', last_error: null, pending: 2, max_pending: 50,
  counts: {
    queries_seen: 10, private_dropped: 1, skipped_existing: 2, skipped_now_found: 3, provider_failures: 4,
    candidates: 5, suggested: 6, search_failures: 7, queue_full: 0,
  }, ...over,
});
const URL_ = '/v1/merchandising/rewrite-suggestions';
const lists = {
  'GET /v1/merchandising/rewrites': { body: { rewrites: [] } },
  'GET /v1/merchandising/rules': { body: { rules: [] } },
  'GET /v1/merchandising/synonyms': { body: { synonyms: [] } },
};
const panel = () => screen.findByRole('region', { name: 'Automatic rewrite suggestions' });

describe('automatic rewrite suggestions panel', () => {
  it('disables the switch and explains when no model is configured', async () => {
    renderConsole('/admin/proposals', { [`GET ${URL_}`]: { body: status({ available: false, provider: null, enabled: false, counts: null }) }, ...lists });
    const region = await panel();
    expect(await within(region).findByRole('switch', { name: 'Suggest rewrites with a model' })).toBeDisabled();
    expect(within(region).getByText(/No model is configured on this server, so this is off.*DISCOVERY_REWRITE_PROVIDER/)).toBeInTheDocument();
    expect(within(region).getByText(/none configured/)).toBeInTheDocument();
    expect(within(region).queryByRole('button', { name: 'Run now' })).not.toBeInTheDocument();
  });

  it('shows the disclosure with the provider, the status and the counts', async () => {
    renderConsole('/admin/proposals', { [`GET ${URL_}`]: { body: status() }, ...lists });
    const region = await panel();
    expect(await within(region).findByText(/zero-result searches is sent to the model configured on this server \(scripted\)/)).toBeInTheDocument();
    expect(within(region).getByText(/never sent/)).toBeInTheDocument();
    expect(within(region).getByText('Every 6 hours')).toBeInTheDocument();
    expect(within(region).getByText('Waiting for review').nextElementSibling).toHaveTextContent('2 of 50');
    expect(within(region).getByText('Zero-result searches checked').nextElementSibling).toHaveTextContent('10');
    expect(within(region).getByText('Proposed').nextElementSibling).toHaveTextContent('6');
    expect(within(region).getByText('Failed checks').nextElementSibling).toHaveTextContent('7');
    expect(within(region).getByRole('button', { name: 'Run now' })).toBeEnabled();
  });

  it('says when the review queue is full', async () => {
    renderConsole('/admin/proposals', { [`GET ${URL_}`]: { body: status({ pending: 50 }) }, ...lists });
    expect(await screen.findByText(/The review queue is full/)).toBeInTheDocument();
  });

  it('sends enabled: true when the switch is turned on', async () => {
    let current = status({ enabled: false, counts: null, state: 'never', last_run_finished_at: null });
    const { fetchFn } = renderConsole('/admin/proposals', {
      [`GET ${URL_}`]: () => ({ body: current }),
      [`PUT ${URL_}`]: () => { current = status({ counts: null }); return { body: current }; },
      ...lists,
    });
    const toggle = await screen.findByRole('switch', { name: 'Suggest rewrites with a model' });
    expect(screen.queryByRole('button', { name: 'Run now' })).not.toBeInTheDocument();
    fireEvent.click(toggle);
    expect(await screen.findByRole('button', { name: 'Run now' })).toBeInTheDocument();
    expect(sentBodies(fetchFn, 'PUT', URL_)).toEqual([{ enabled: true }]);
    expect(screen.getByRole('switch', { name: 'Suggest rewrites with a model' })).toBeChecked();
  });

  it('shows the error when enabling answers 409', async () => {
    renderConsole('/admin/proposals', {
      [`GET ${URL_}`]: { body: status({ enabled: false }) },
      [`PUT ${URL_}`]: { status: 409, body: { detail: 'No model is available' } },
      ...lists,
    });
    fireEvent.click(await screen.findByRole('switch', { name: 'Suggest rewrites with a model' }));
    expect(await screen.findByText(/No model is available/)).toBeInTheDocument();
  });

  it('runs now, polls to the finished status, then reloads the proposals', async () => {
    let polls = 0;
    let listed = 0;
    const { fetchFn } = renderConsole('/admin/proposals', {
      [`GET ${URL_}`]: () => { polls += 1; return { body: polls === 1 ? status() : status({ pending: 3 }) }; },
      [`POST ${URL_}/run`]: { status: 202, body: status({ state: 'running' }) },
      ...lists,
      'GET /v1/merchandising/rewrites': () => { listed += 1; return { body: { rewrites: [] } }; },
    });
    const button = await screen.findByRole('button', { name: 'Run now' });
    await waitFor(() => expect(listed).toBeGreaterThan(0));
    const before = listed;
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    fireEvent.click(button);
    expect(await screen.findByText('Looking for rewrites now…')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Run now' })).toBeDisabled();
    expect(fetchFn.mock.calls.some(([, init]) => init?.method === 'POST')).toBe(true);
    await act(async () => { await vi.advanceTimersByTimeAsync(3100); });
    await waitFor(() => expect(screen.queryByText('Looking for rewrites now…')).not.toBeInTheDocument());
    expect(screen.getByText('Waiting for review').nextElementSibling).toHaveTextContent('3 of 50');
    await waitFor(() => expect(listed).toBeGreaterThan(before));
  });

  it('shows the rate-limit error when run answers 429', async () => {
    renderConsole('/admin/proposals', {
      [`GET ${URL_}`]: { body: status() },
      [`POST ${URL_}/run`]: { status: 429, body: { detail: 'Too many' }, headers: { 'retry-after': '120' } },
      ...lists,
    });
    fireEvent.click(await screen.findByRole('button', { name: 'Run now' }));
    expect(await screen.findByText(/Too many requests.*2 minutes/)).toBeInTheDocument();
  });

  it('shows the error when run answers 409', async () => {
    renderConsole('/admin/proposals', {
      [`GET ${URL_}`]: { body: status() },
      [`POST ${URL_}/run`]: { status: 409, body: { detail: 'Turn this on first' } },
      ...lists,
    });
    fireEvent.click(await screen.findByRole('button', { name: 'Run now' }));
    expect(await screen.findByText(/Turn this on first/)).toBeInTheDocument();
  });
});
