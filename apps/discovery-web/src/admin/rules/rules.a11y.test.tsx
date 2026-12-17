import { fireEvent, screen, waitFor } from '@testing-library/react';
import { beforeAll, describe, expect, it, vi } from 'vitest';
import { renderConsole } from '../testing';

// Radix Switch measures itself inside a <form>; jsdom has no ResizeObserver.
beforeAll(() => {
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} });
});

const rule = {
  rule_id: 'r1', name: 'Winter boots', enabled: true, condition: { match: 'is', query: 'boots' }, priority: 100, starts_at: null, ends_at: null,
  pins: [{ product_id: 'P1', position: 1 }], boosts: [], hide: [], created_at: '2026-12-01T10:00:00Z', updated_at: '2026-12-01T10:00:00Z',
};
const item = (id: string, rank: number) => ({ product_id: id, title: `Item ${id}`, brand: 'Acme', color: 'red', snippet: '', rank, score: 1 });
const side = (items: ReturnType<typeof item>[]) => ({ results: items, total_matches: items.length, page: 1, page_size: 10, retrieval: 'lexical', applied_rules: [], expanded_queries: [], rewritten_query: null, error: null });
const routes = {
  'GET /v1/merchandising/rules': { body: { rules: [rule] } },
  'GET /v1/merchandising/rules/r1': { body: rule },
  'POST /v1/merchandising/preview': { body: { without_merchandising: side([item('A', 1), item('B', 2)]), with_merchandising: side([item('B', 1), item('A', 2)]) } },
};

function focusable(container: HTMLElement) {
  return Array.from(container.querySelectorAll<HTMLElement>('button, input, select, textarea, a[href], [role="switch"], [tabindex]'))
    .filter((el) => !el.hasAttribute('disabled') && el.tabIndex >= 0);
}

function expectAccessible(container: HTMLElement) {
  const controls = focusable(container).filter((el) => !el.closest('dialog:not([open])'));
  expect(controls.length).toBeGreaterThan(2);
  for (const el of controls) {
    el.focus();
    expect(document.activeElement).toBe(el);
    const name = el.getAttribute('aria-label') ?? el.textContent?.trim() ?? '';
    const labelled = (el as HTMLInputElement).labels?.length;
    const labelledBy = el.hasAttribute('aria-labelledby');
    expect(name.length > 0 || labelled || labelledBy, `${el.outerHTML} has no accessible name`).toBeTruthy();
  }
  expect(container.querySelectorAll('svg:not([aria-hidden="true"])')).toHaveLength(0);
  expect(container.querySelectorAll('h1')).toHaveLength(1);
}

describe('rules a11y', () => {
  it('list: controls are focusable and named, one h1', async () => {
    const { container } = renderConsole('/admin/rules', routes);
    await screen.findByText('Winter boots');
    expectAccessible(container);
  });

  it('editor: controls are focusable and named, one h1', async () => {
    const { container } = renderConsole('/admin/rules/new?query=boots', routes);
    await screen.findByLabelText('Name');
    fireEvent.click(screen.getByRole('button', { name: 'Add pin' }));
    fireEvent.click(screen.getByRole('button', { name: 'Add boost' }));
    expectAccessible(container);
  });

  it('preview: controls are focusable and named, one h1, results announced politely', async () => {
    const { container } = renderConsole('/admin/rules/preview?query=boots', routes);
    await screen.findByRole('heading', { level: 2, name: 'With merchandising' });
    expectAccessible(container);
    expect(container.querySelector('[aria-live="polite"]')).not.toBeNull();
    expect(container.querySelectorAll('.rules-columns ol')).toHaveLength(2);
  });

  it('delete dialog opens on Cancel, closes with Escape and returns focus to Delete', async () => {
    renderConsole('/admin/rules', routes);
    const del = await screen.findByRole('button', { name: 'Delete rule Winter boots' });
    del.focus();
    fireEvent.click(del);
    const dialog = await screen.findByRole('alertdialog');
    await waitFor(() => expect(screen.getByRole('button', { name: 'Cancel' })).toHaveFocus());
    fireEvent(dialog, new Event('cancel'));
    await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull());
    expect(del).toHaveFocus();
  });
});
