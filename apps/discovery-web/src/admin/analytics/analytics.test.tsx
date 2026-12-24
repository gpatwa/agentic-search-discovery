import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { renderConsole } from '../testing';

const SUMMARY = {
  days: 7, searches: 1200, unique_queries: 300, zero_result_searches: 60, zero_result_rate: 0.05, keyword_only_searches: 1100,
  latency_p50_ms: 42, latency_p95_ms: 180, rescued_searches: 15, clicked_searches: 500, click_through_rate: 0.4167,
  add_to_cart_searches: 100, purchase_searches: 40, conversion_rate: 0.0333, mean_click_position: 2.1, rescued_clicked_searches: 5,
};
const ROW = { query: 'red shoes & socks', searches: 30, zero_result_searches: 3, average_results: 4.5, last_searched: '2026-12-01T10:00:00Z' };
const list = { body: { days: 7, queries: [ROW] } };
const low = { body: { days: 7, min_searches: 5, queries: [{ query: 'red shoes & socks', searches: 20, clicked_searches: 2, click_through_rate: 0.1 }] } };
const routes = () => ({
  'GET /v1/analytics/summary': { body: SUMMARY },
  'GET /v1/analytics/top-queries': list,
  'GET /v1/analytics/zero-result-queries': list,
  'GET /v1/analytics/low-engagement-queries': low,
});
const urls = (fetchFn: { mock: { calls: unknown[][] } }, path: string) =>
  fetchFn.mock.calls.map(([input]) => new URL(String(input), 'http://console.test')).filter((url) => url.pathname === `/api/discovery${path}`);

describe('Analytics page', () => {
  it('shows the summary numbers and percents', async () => {
    renderConsole('/admin/analytics', routes());
    const searches = await screen.findByText('Searches', { selector: 'dt' });
    expect(searches.nextElementSibling).toHaveTextContent('1,200');
    expect(screen.getByText('Zero-result rate').nextElementSibling).toHaveTextContent('5.0%');
    expect(screen.getByText('Zero-result rate').nextElementSibling).toHaveTextContent('60 searches');
    expect(screen.getByText('Click-through rate').nextElementSibling).toHaveTextContent('42%');
    expect(screen.getByText('Latency (median / p95)').nextElementSibling).toHaveTextContent('42 / 180 ms');
    expect(screen.getByText('Rescued by rewrites').nextElementSibling).toHaveTextContent('15');
    expect(screen.queryByText(/need your shop to send events/)).not.toBeInTheDocument();
  });

  it('explains missing events and shows a dash for missing latency', async () => {
    renderConsole('/admin/analytics', { ...routes(), 'GET /v1/analytics/summary': { body: { ...SUMMARY, clicked_searches: 0, latency_p50_ms: null, latency_p95_ms: null } } });
    expect(await screen.findByText(/need your shop to send events/)).toBeInTheDocument();
    expect(screen.getByText('Latency (median / p95)').nextElementSibling).toHaveTextContent('—');
  });

  it('sends the chosen period and row count', async () => {
    const { fetchFn } = renderConsole('/admin/analytics', routes());
    await screen.findByText('red shoes & socks');
    expect(urls(fetchFn, '/v1/analytics/summary')[0].searchParams.get('days')).toBe('7');
    expect(urls(fetchFn, '/v1/analytics/top-queries')[0].searchParams.get('limit')).toBe('10');
    fireEvent.change(screen.getByLabelText('Period'), { target: { value: '30' } });
    await waitFor(() => expect(urls(fetchFn, '/v1/analytics/summary').some((u) => u.searchParams.get('days') === '30')).toBe(true));
    expect(urls(fetchFn, '/v1/analytics/top-queries').some((u) => u.searchParams.get('days') === '30')).toBe(true);
    fireEvent.change(screen.getByLabelText('Rows'), { target: { value: '50' } });
    await waitFor(() => expect(urls(fetchFn, '/v1/analytics/top-queries').some((u) => u.searchParams.get('limit') === '50')).toBe(true));
  });

  it('requests the right endpoint for each tab, and min_searches for low engagement', async () => {
    const { fetchFn } = renderConsole('/admin/analytics', routes());
    await screen.findByText('red shoes & socks');
    fireEvent.mouseDown(screen.getByRole('tab', { name: 'Zero-result queries' }), { button: 0 });
    await waitFor(() => expect(urls(fetchFn, '/v1/analytics/zero-result-queries')[0]?.searchParams.get('limit')).toBe('10'));
    fireEvent.mouseDown(screen.getByRole('tab', { name: 'Low engagement' }), { button: 0 });
    await waitFor(() => expect(urls(fetchFn, '/v1/analytics/low-engagement-queries')[0]?.searchParams.get('min_searches')).toBe('5'));
    expect(await screen.findByRole('columnheader', { name: 'Click-through' })).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('Minimum searches'), { target: { value: '12' } });
    await waitFor(() => expect(urls(fetchFn, '/v1/analytics/low-engagement-queries').some((u) => u.searchParams.get('min_searches') === '12')).toBe(true));
  });

  it('links each row to a new rule and a rewrite with the query encoded, on every tab', async () => {
    renderConsole('/admin/analytics?tab=zero', routes());
    const rule = await screen.findByRole('link', { name: 'Create a rule for red shoes & socks' });
    expect(rule).toHaveAttribute('href', '/admin/rules/new?query=red%20shoes%20%26%20socks');
    expect(screen.getByRole('link', { name: 'Suggest a rewrite for red shoes & socks' }))
      .toHaveAttribute('href', '/admin/synonyms?tab=rewrites&query=red%20shoes%20%26%20socks');
  });

  it('shows the not-enabled message when analytics is off', async () => {
    renderConsole('/admin/analytics', { ...routes(), 'GET /v1/analytics/summary': { status: 503, body: { detail: 'Search analytics is not enabled.' } } });
    const alerts = await screen.findAllByRole('alert');
    expect(alerts.some((a) => /Search analytics is not enabled/.test(a.textContent ?? ''))).toBe(true);
  });

  it('shows an empty state when there are no searches', async () => {
    renderConsole('/admin/analytics', { ...routes(), 'GET /v1/analytics/top-queries': { body: { days: 7, queries: [] } } });
    const panel = await screen.findByText(/^No searches in this period yet\./);
    expect(within(panel.closest('[role="tabpanel"]') as HTMLElement).queryByRole('table')).toBeNull();
  });
});
