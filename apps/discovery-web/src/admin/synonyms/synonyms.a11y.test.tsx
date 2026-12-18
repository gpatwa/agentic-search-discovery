import { cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { renderConsole } from '../testing';

const set = { synonym_id: 's1', kind: 'two_way', enabled: true, terms: ['sofa', 'couch'], input: null, synonyms: [], created_at: '2026-12-01T10:00:00Z' };
const rewrite = { rewrite_id: 'r1', query: 'sofaa', rewrite: 'sofa', status: 'suggested', source: 'mcp', products_found: 3, sample_product_ids: ['P1'], created_at: '2026-12-01T10:00:00Z', updated_at: '2026-12-01T10:00:00Z' };
const routes = {
  'GET /v1/merchandising/synonyms': { body: { synonyms: [set] } },
  'GET /v1/merchandising/rewrites': { body: { rewrites: [rewrite] } },
};
afterEach(cleanup);

function focusable(container: HTMLElement) {
  return Array.from(container.querySelectorAll<HTMLElement>('button, input, select, [tabindex]')).filter((el) => !el.hasAttribute('disabled') && el.tabIndex >= 0 && el.getAttribute('role') !== 'tablist' && !el.hidden);
}
function expectNamedAndFocusable(container: HTMLElement) {
  const controls = focusable(container);
  expect(controls.length).toBeGreaterThan(3);
  for (const element of controls) {
    element.focus();
    expect(document.activeElement).toBe(element);
    const name = element.getAttribute('aria-label') ?? element.textContent?.trim() ?? '';
    const labelled = (element instanceof HTMLInputElement || element instanceof HTMLSelectElement) && element.labels?.length;
    expect(name.length > 0 || labelled, element.outerHTML.slice(0, 200)).toBeTruthy();
  }
}

describe('Synonyms and rewrites: keyboard and names', () => {
  it('has named tabs that arrow keys move between', async () => {
    renderConsole('/admin/synonyms', routes);
    await screen.findByText('sofa ↔ couch');
    const tabs = screen.getAllByRole('tab');
    expect(tabs.map((tab) => tab.textContent)).toEqual(['Synonym sets', 'Zero-result rewrites']);
    expect(screen.getByRole('tablist', { name: 'Synonyms and rewrites' })).toBeInTheDocument();
    tabs[0].focus();
    fireEvent.keyDown(tabs[0], { key: 'ArrowRight' });
    await waitFor(() => expect(tabs[1]).toHaveFocus());
  });

  it('gives every enabled control a name on both tabs, a legend to the radio group, and one h1', async () => {
    const { container } = renderConsole('/admin/synonyms', routes);
    await screen.findByText('sofa ↔ couch');
    expect(screen.getByRole('group', { name: 'Kind' })).toBeInTheDocument();
    expect(screen.getByRole('radio', { name: 'Both ways' })).toBeChecked();
    expectNamedAndFocusable(container);
    fireEvent.mouseDown(screen.getByRole('tab', { name: 'Zero-result rewrites' }), { button: 0 });
    await screen.findByText('sofaa');
    expectNamedAndFocusable(container);
    expect(container.querySelectorAll('svg:not([aria-hidden="true"])')).toHaveLength(0);
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1);
  });

  it('starts dialog focus on Cancel and returns it to the trigger after a cancel event', async () => {
    renderConsole('/admin/synonyms', routes);
    const trigger = await screen.findByRole('button', { name: 'Delete synonym set sofa ↔ couch' });
    trigger.focus();
    fireEvent.click(trigger);
    const dialog = await screen.findByRole('alertdialog');
    await waitFor(() => expect(within(dialog).getByRole('button', { name: 'Cancel' })).toHaveFocus());
    fireEvent(dialog, new Event('cancel', { cancelable: true }));
    await waitFor(() => expect(trigger).toHaveFocus());
  });
});
