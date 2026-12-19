import { cleanup, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { renderConsole } from '../testing';

const status = {
  state: 'running', available: true, automatic: true, interval_seconds: 3600, completions: 5,
  last_mined_at: '2026-12-01T10:00:00Z', last_run_started_at: null, last_run_finished_at: null, last_run_trigger: 'manual',
  next_run_at: null, last_error: null, counts: null,
};
const routes = {
  'GET /v1/merchandising/suggestions/status': { body: status },
  'GET /v1/merchandising/suggestion-blocks': { body: { blocks: [{ block_id: 'b1', term: 'badword', created_at: '2026-12-02T10:00:00Z' }] } },
};
afterEach(cleanup);

describe('Query suggestions: names and structure', () => {
  it('gives every enabled control a name, one h1, a polite status region and no unnamed icons', async () => {
    const { container } = renderConsole('/admin/suggestions', routes);
    await screen.findByRole('button', { name: 'Remove "badword"' });
    await screen.findByText('Mining now…'); // the status loads separately from the block list
    const controls = Array.from(container.querySelectorAll<HTMLElement>('button, input')).filter((el) => !el.hasAttribute('disabled'));
    expect(controls.length).toBeGreaterThan(1);
    for (const element of controls) {
      element.focus();
      expect(document.activeElement).toBe(element);
      const name = element.getAttribute('aria-label') ?? element.textContent?.trim() ?? '';
      const labelled = element instanceof HTMLInputElement && element.labels?.length;
      expect(name.length > 0 || labelled, element.outerHTML.slice(0, 200)).toBeTruthy();
    }
    expect(screen.getByLabelText('Word or phrase to block')).toBeInTheDocument();
    expect(container.querySelector('[aria-live="polite"]')).toHaveTextContent('Mining now…');
    expect(container.querySelectorAll('svg:not([aria-hidden="true"])')).toHaveLength(0);
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1);
  });
});
