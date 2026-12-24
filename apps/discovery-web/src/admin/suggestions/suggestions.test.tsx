import { act, cleanup, fireEvent, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { renderConsole, sentBodies } from '../testing';

const status = (over = {}) => ({
  state: 'succeeded', available: true, automatic: true, interval_seconds: 21600, completions: 42,
  last_mined_at: '2026-12-01T10:00:00Z', last_run_started_at: '2026-12-01T09:59:00Z', last_run_finished_at: '2026-12-01T10:00:00Z',
  last_run_trigger: 'schedule', next_run_at: '2026-12-01T16:00:00Z', last_error: null,
  counts: { candidates: 100, private_dropped: 3, blocked: 2, zero_now: 4, search_failures: 1, stored: 42 }, ...over,
});
const block = { block_id: 'b1', term: 'badword', created_at: '2026-12-02T10:00:00Z' };
const blocksRoute = { 'GET /v1/merchandising/suggestion-blocks': { body: { blocks: [] } } };
afterEach(() => { cleanup(); vi.useRealTimers(); });

describe('suggestions status', () => {
  it('shows last mined, count, schedule and last-run counts', async () => {
    renderConsole('/admin/suggestions', { 'GET /v1/merchandising/suggestions/status': { body: status() }, ...blocksRoute });
    expect(await screen.findByText('Every 6 hours')).toBeInTheDocument();
    expect(screen.getByText('Last mined').nextElementSibling).not.toHaveTextContent('Not mined yet');
    expect(screen.getByText('Completions').nextElementSibling).toHaveTextContent('42');
    expect(screen.getByText('Next run')).toBeInTheDocument();
    expect(screen.getByText('Dropped as private').nextElementSibling).toHaveTextContent('3');
    expect(screen.getByRole('button', { name: 'Refresh now' })).toBeEnabled();
  });

  it('says not mined yet and explains when mining is off or unavailable', async () => {
    renderConsole('/admin/suggestions', {
      'GET /v1/merchandising/suggestions/status': { body: status({ state: 'never', available: false, automatic: false, last_mined_at: null, counts: null, completions: 0, next_run_at: null }) },
      ...blocksRoute,
    });
    expect(await screen.findByText('Not mined yet')).toBeInTheDocument();
    expect(screen.getByText('Mining is not available on this server')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Refresh now' })).not.toBeInTheDocument();
  });

  it('says automatic mining is off when available but not automatic', async () => {
    renderConsole('/admin/suggestions', { 'GET /v1/merchandising/suggestions/status': { body: status({ automatic: false }) }, ...blocksRoute });
    expect(await screen.findByText('Automatic mining is off on this server')).toBeInTheDocument();
  });

  it('shows a failed run with its error', async () => {
    renderConsole('/admin/suggestions', { 'GET /v1/merchandising/suggestions/status': { body: status({ state: 'failed', last_error: 'timeout' }) }, ...blocksRoute });
    expect(await screen.findByText(/The last run failed \(timeout\)/)).toBeInTheDocument();
  });

  it('refreshes, shows running, then the finished status after polling', async () => {
    let polls = 0;
    const { fetchFn } = renderConsole('/admin/suggestions', {
      'GET /v1/merchandising/suggestions/status': () => { polls += 1; return { body: polls === 1 ? status() : status({ completions: 50 }) }; },
      'POST /v1/merchandising/suggestions/refresh': { status: 202, body: status({ state: 'running' }) },
      ...blocksRoute,
    });
    const button = await screen.findByRole('button', { name: 'Refresh now' });
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    fireEvent.click(button);
    expect(await screen.findByText('Mining now…')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Refresh now' })).toBeDisabled();
    expect(fetchFn.mock.calls.some(([, init]) => init?.method === 'POST')).toBe(true);
    await act(async () => { await vi.advanceTimersByTimeAsync(3100); });
    await waitFor(() => expect(screen.queryByText('Mining now…')).not.toBeInTheDocument());
    expect(screen.getByText('Completions').nextElementSibling).toHaveTextContent('50');
    expect(screen.getByRole('button', { name: 'Refresh now' })).toBeEnabled();
  });

  it('shows the rate-limit error when refresh answers 429', async () => {
    renderConsole('/admin/suggestions', {
      'GET /v1/merchandising/suggestions/status': { body: status() },
      'POST /v1/merchandising/suggestions/refresh': { status: 429, body: { detail: 'Too many' }, headers: { 'retry-after': '120' } },
      ...blocksRoute,
    });
    fireEvent.click(await screen.findByRole('button', { name: 'Refresh now' }));
    expect(await screen.findByText(/Too many requests.*2 minutes/)).toBeInTheDocument();
  });
});

describe('suggestion block list', () => {
  it('shows the empty state', async () => {
    renderConsole('/admin/suggestions', { 'GET /v1/merchandising/suggestions/status': { body: status() }, ...blocksRoute });
    expect(await screen.findByText('No blocked terms. Add a word or phrase above to keep it out of completions.')).toBeInTheDocument();
  });

  it('adds a term with the right body and clears the input', async () => {
    let blocks: unknown[] = [];
    const { fetchFn } = renderConsole('/admin/suggestions', {
      'GET /v1/merchandising/suggestions/status': { body: status() },
      'GET /v1/merchandising/suggestion-blocks': () => ({ body: { blocks } }),
      'POST /v1/merchandising/suggestion-blocks': () => { blocks = [block]; return { status: 201, body: block }; },
    });
    await screen.findByText('No blocked terms. Add a word or phrase above to keep it out of completions.');
    fireEvent.change(screen.getByLabelText('Word or phrase to block'), { target: { value: ' badword ' } });
    fireEvent.click(screen.getByRole('button', { name: 'Block' }));
    expect(await screen.findByText('badword')).toBeInTheDocument();
    expect(sentBodies(fetchFn, 'POST', '/v1/merchandising/suggestion-blocks')).toEqual([{ term: 'badword' }]);
    expect(screen.getByLabelText('Word or phrase to block')).toHaveValue('');
  });

  it('shows the duplicate message on 409', async () => {
    renderConsole('/admin/suggestions', {
      'GET /v1/merchandising/suggestions/status': { body: status() },
      'GET /v1/merchandising/suggestion-blocks': { body: { blocks: [block] } },
      'POST /v1/merchandising/suggestion-blocks': { status: 409, body: { detail: 'That term is already blocked' } },
    });
    await screen.findByText('badword');
    fireEvent.change(screen.getByLabelText('Word or phrase to block'), { target: { value: 'badword' } });
    fireEvent.click(screen.getByRole('button', { name: 'Block' }));
    expect(await screen.findByText(/That term is already blocked/)).toBeInTheDocument();
  });

  it('removes a term with a DELETE to its id', async () => {
    let blocks = [block];
    const { fetchFn } = renderConsole('/admin/suggestions', {
      'GET /v1/merchandising/suggestions/status': { body: status() },
      'GET /v1/merchandising/suggestion-blocks': () => ({ body: { blocks } }),
      'DELETE /v1/merchandising/suggestion-blocks/b1': () => { blocks = []; return { status: 204 }; },
    });
    fireEvent.click(await screen.findByRole('button', { name: 'Remove "badword"' }));
    await waitFor(() => expect(screen.queryByText('badword')).not.toBeInTheDocument());
    expect(fetchFn.mock.calls.some(([url, init]) => init?.method === 'DELETE' && String(url).endsWith('/v1/merchandising/suggestion-blocks/b1'))).toBe(true);
  });
});
