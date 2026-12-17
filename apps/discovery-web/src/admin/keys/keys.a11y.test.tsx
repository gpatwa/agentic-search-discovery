import { fireEvent, screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { renderConsole } from '../testing';

const routes = {
  'GET /v1/usage': { body: { plan: 'free', month: '2026-12', searches: 1, events: 0, products: 2, limits: { max_products: 10, max_searches_per_month: 10 }, resets_at: '2027-01-01T00:00:00Z' } },
  'GET /v1/account/keys': { body: { keys: [{ key_hint: 'zzz999', kind: 'public', created_at: '2026-12-02T10:00:00Z', allowed_origins: ['https://shop.example.com'] }] } },
  'POST /v1/account/keys': { status: 201, body: { account_id: 'a', name: 'n', api_key: 'dsk_A11Y_KEY', key_hint: 'A11Y_KEY', kind: 'secret', allowed_origins: [] } },
};

function focusable(container: HTMLElement) {
  return Array.from(container.querySelectorAll<HTMLElement>('button, input, select, textarea, [tabindex]')).filter((el) => !el.hasAttribute('disabled') && el.tabIndex >= 0);
}

const open = async () => {
  const view = renderConsole('/admin/keys', routes);
  await screen.findByRole('table', { name: 'Active keys' });
  return view;
};

describe('Keys page: keyboard and names', () => {
  it('has one h1, a radio group with a legend, named focusable controls and hidden icons', async () => {
    const { container } = await open();
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1);
    expect(screen.getByRole('group', { name: 'Kind of key' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('radio', { name: /Public key/ }));
    const main = container.querySelector('main') ?? container;
    for (const element of focusable(main as HTMLElement)) {
      element.focus();
      expect(document.activeElement).toBe(element);
      const name = element.getAttribute('aria-label') ?? element.textContent?.trim() ?? '';
      const labelled = (element instanceof HTMLInputElement || element instanceof HTMLTextAreaElement) && element.labels?.length;
      expect(name.length > 0 || labelled).toBeTruthy();
    }
    expect(container.querySelectorAll('svg:not([aria-hidden="true"])')).toHaveLength(0);
  });

  it('focuses the key input in the created-key dialog and returns focus to Create key', async () => {
    await open();
    const create = screen.getByRole('button', { name: 'Create key' });
    create.focus();
    fireEvent.click(create);
    const dialog = await screen.findByRole('dialog', { name: 'Copy your new key now' });
    expect(within(dialog).getByLabelText('New API key')).toHaveFocus();
    fireEvent.click(within(dialog).getByRole('button', { name: 'I have stored the key' }));
    await screen.findByRole('table', { name: 'Active keys' });
    expect(screen.getByRole('button', { name: 'Create key' })).toHaveFocus();
  });

  it('focuses Cancel in the revoke dialog and returns focus to the Revoke button', async () => {
    await open();
    const revoke = screen.getByRole('button', { name: 'Revoke key ending zzz999' });
    revoke.focus();
    fireEvent.click(revoke);
    const dialog = await screen.findByRole('alertdialog');
    expect(within(dialog).getByRole('button', { name: 'Cancel' })).toHaveFocus();
    fireEvent(dialog, new Event('cancel'));
    await screen.findByRole('button', { name: 'Revoke key ending zzz999' });
    expect(screen.getByRole('button', { name: 'Revoke key ending zzz999' })).toHaveFocus();
  });
});
