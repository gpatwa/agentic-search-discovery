import { screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { renderConsole } from '../testing';

const routes = {
  'GET /v1/account/searchable-attributes': { body: {
    mode: 'custom', keys: ['category', 'finish'], active: [], needs_reindex: ['category'], default_keys: ['category', 'finish'], products: 2,
    available: [{ key: 'category', default: true, active: false, products: 2, values: 1, examples: ['Sofas'] }],
  } },
};

describe('Searchable attributes page: keyboard and names', () => {
  it('has one h1, named groups, named focusable controls and hidden icons', async () => {
    const { container } = renderConsole('/admin/attributes', routes);
    await screen.findByRole('button', { name: 'Save' });
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1);
    expect(screen.getByRole('group', { name: 'Searched by default' })).toBeInTheDocument();
    expect(screen.getByRole('group', { name: 'Saved, not found in your catalogue' })).toBeInTheDocument();
    const controls = Array.from((container.querySelector('main') as HTMLElement).querySelectorAll<HTMLElement>('button, input, a[href]'));
    expect(controls.length).toBeGreaterThan(3);
    for (const element of controls) {
      element.focus();
      expect(document.activeElement).toBe(element);
      const labelled = element instanceof HTMLInputElement && element.labels?.length;
      expect(element.textContent?.trim() || labelled).toBeTruthy();
    }
    expect(container.querySelectorAll('svg:not([aria-hidden="true"])')).toHaveLength(0);
  });
});
