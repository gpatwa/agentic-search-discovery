import { fireEvent, screen, waitFor } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { renderConsole } from '../testing';

const ROW = { query: 'red shoes', searches: 30, zero_result_searches: 3, average_results: 4.5, last_searched: '2026-12-01T10:00:00Z' };
const routes = {
  'GET /v1/analytics/summary': { body: { days: 7, searches: 10, unique_queries: 5, zero_result_searches: 1, zero_result_rate: 0.1, keyword_only_searches: 10, latency_p50_ms: 5, latency_p95_ms: 9, rescued_searches: 0, clicked_searches: 3, click_through_rate: 0.3, add_to_cart_searches: 1, purchase_searches: 1, conversion_rate: 0.1, mean_click_position: 1, rescued_clicked_searches: 0 } },
  'GET /v1/analytics/top-queries': { body: { days: 7, queries: [ROW] } },
  'GET /v1/analytics/zero-result-queries': { body: { days: 7, queries: [ROW] } },
  'GET /v1/analytics/low-engagement-queries': { body: { days: 7, min_searches: 5, queries: [{ query: 'red shoes', searches: 9, clicked_searches: 1, click_through_rate: 0.11 }] } },
};

function focusable(container: HTMLElement) {
  return Array.from(container.querySelectorAll<HTMLElement>('button, input, select, a[href], [tabindex]')).filter((el) => !el.hasAttribute('disabled') && el.tabIndex >= 0 && el.getAttribute('role') !== 'tablist' && !el.hidden);
}

describe('Analytics page: accessibility', () => {
  it('has one h1, named focusable controls and hidden decorative svgs', async () => {
    const { container } = renderConsole('/admin/analytics', routes);
    await screen.findByRole('table');
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1);
    const main = (container.querySelector('main') ?? container) as HTMLElement;
    const controls = focusable(main);
    expect(controls.length).toBeGreaterThanOrEqual(5);
    for (const element of controls) {
      element.focus();
      expect(document.activeElement).toBe(element);
      const name = element.getAttribute('aria-label') ?? element.textContent?.trim() ?? '';
      const labelled = (element instanceof HTMLInputElement || element instanceof HTMLSelectElement) && element.labels?.length;
      expect(name.length > 0 || labelled, element.outerHTML.slice(0, 120)).toBeTruthy();
    }
    expect(container.querySelectorAll('svg:not([aria-hidden="true"])')).toHaveLength(0);
  });

  it('has tabs that work with the arrow keys', async () => {
    renderConsole('/admin/analytics', routes);
    await screen.findByRole('table');
    const tabs = screen.getAllByRole('tab');
    expect(tabs).toHaveLength(3);
    tabs[0].focus();
    fireEvent.keyDown(tabs[0], { key: 'ArrowRight' });
    await waitFor(() => expect(screen.getByRole('tab', { name: 'Zero-result queries' })).toHaveAttribute('aria-selected', 'true'));
  });

  it('gives every table a caption and column headers', async () => {
    renderConsole('/admin/analytics', routes);
    for (const tab of ['Top queries', 'Zero-result queries', 'Low engagement']) {
      fireEvent.mouseDown(screen.getByRole('tab', { name: tab }), { button: 0 });
      const table = await screen.findByRole('table');
      expect(table.querySelector('caption')?.textContent).toBeTruthy();
      const headers = table.querySelectorAll('th[scope="col"]');
      expect(headers.length).toBeGreaterThanOrEqual(5 - 1);
      for (const header of headers) expect(header.textContent?.trim()).toBeTruthy();
    }
  });
});
