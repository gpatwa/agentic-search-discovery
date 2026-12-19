import { cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { renderConsole } from '../testing';

beforeAll(() => {
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} });
});
afterEach(cleanup);

const rewrite = { rewrite_id: 'r1', query: 'sofaa', rewrite: 'sofa', status: 'suggested', source: 'mcp', products_found: 3, sample_product_ids: ['P1'], created_at: '2026-12-01T10:00:00Z', updated_at: '2026-12-01T10:00:00Z' };
const rule = {
  rule_id: 'u1', name: 'Winter boots', enabled: false, condition: { match: 'is', query: 'boots' }, priority: 100, starts_at: null, ends_at: null,
  pins: [], boosts: [], hide: ['H1'], created_at: '2026-12-01T10:00:00Z', updated_at: '2026-12-01T10:00:00Z',
};
const set = { synonym_id: 's1', kind: 'two_way', enabled: false, terms: ['sofa', 'couch'], input: null, synonyms: [], created_at: '2026-12-01T10:00:00Z' };
const routes = {
  'GET /v1/merchandising/rewrite-suggestions': { body: {
    available: true, provider: 'scripted', enabled: true, automatic: true, interval_seconds: 21600, state: 'succeeded',
    last_run_started_at: null, last_run_finished_at: '2026-12-01T10:00:00Z', last_run_trigger: 'manual', next_run_at: null, last_error: null,
    pending: 1, max_pending: 50, counts: null,
  } },
  'GET /v1/merchandising/rewrites': { body: { rewrites: [rewrite] } },
  'GET /v1/merchandising/rules': { body: { rules: [rule] } },
  'GET /v1/merchandising/synonyms': { body: { synonyms: [set] } },
};

function focusable(container: HTMLElement) {
  return Array.from(container.querySelectorAll<HTMLElement>('button, input, select, a[href], [tabindex]')).filter((el) => !el.hasAttribute('disabled') && el.tabIndex >= 0 && !el.hidden);
}

describe('Proposals: keyboard and names', () => {
  it('gives every enabled control a name, has one h1, and hides decorative icons', async () => {
    const { container } = renderConsole('/admin/proposals', routes);
    await screen.findByRole('button', { name: 'Turn on synonym set sofa ↔ couch' });
    const controls = focusable(container).filter((el) => el.id !== 'admin-main' && !el.classList.contains('admin-page-title'));
    expect(controls.length).toBeGreaterThan(8);
    for (const element of controls) {
      element.focus();
      expect(document.activeElement).toBe(element);
      expect(element.getAttribute('aria-label') ?? element.textContent?.trim() ?? '', element.outerHTML.slice(0, 200)).not.toBe('');
    }
    expect(container.querySelectorAll('svg:not([aria-hidden="true"])')).toHaveLength(0);
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1);
  });

  it('names the switch and the run button in the automatic suggestions panel', async () => {
    renderConsole('/admin/proposals', routes);
    const region = await screen.findByRole('region', { name: 'Automatic rewrite suggestions' });
    expect(await within(region).findByRole('switch', { name: 'Suggest rewrites with a model' })).toBeChecked();
    expect(within(region).getByRole('button', { name: 'Run now' })).toBeEnabled();
    expect(within(region).getByRole('heading', { level: 2 })).toBeInTheDocument();
  });

  it('exposes each section as a named region with a heading', async () => {
    renderConsole('/admin/proposals', routes);
    for (const name of ['Rewrites waiting for review', 'Disabled rules', 'Disabled synonym sets']) {
      const region = await screen.findByRole('region', { name: new RegExp(name) });
      expect(within(region).getByRole('heading', { level: 2, name: new RegExp(name) })).toBeInTheDocument();
    }
    expect(screen.getByRole('navigation', { name: 'Console sections' })).toBeInTheDocument();
  });

  it('starts dialog focus on Cancel and returns it to the trigger after a cancel event', async () => {
    renderConsole('/admin/proposals', routes);
    const trigger = await screen.findByRole('button', { name: 'Approve rewrite for sofaa' });
    trigger.focus();
    fireEvent.click(trigger);
    const dialog = await screen.findByRole('alertdialog');
    await waitFor(() => expect(within(dialog).getByRole('button', { name: 'Cancel' })).toHaveFocus());
    fireEvent(dialog, new Event('cancel', { cancelable: true }));
    await waitFor(() => expect(trigger).toHaveFocus());
  });
});
