import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { renderConsole, sentBodies, type Handler } from '../testing';

const ROUTE = '/v1/account/searchable-attributes';
const item = (key: string, isDefault: boolean, extra = {}) => ({ key, default: isDefault, active: isDefault, products: 1204, values: 3, examples: ['Sofas', 'Desks'], ...extra });
const settings = (extra = {}) => ({
  mode: 'default', keys: ['category'], active: ['category'], needs_reindex: [], default_keys: ['category', 'colour'], products: 1250,
  available: [item('category', true), item('supplier', false, { values: 1, examples: ['Nordic'] })], ...extra,
});
const stale = settings({ needs_reindex: ['category'], active: [] });
const job = (status: string, error: string | null = null) => ({ job_id: 'rb-1', status, error });

const open = async (routes: Record<string, Handler>) => {
  const view = renderConsole('/admin/attributes', routes);
  await screen.findByRole('button', { name: 'Save' });
  return view;
};

describe('Searchable attributes page', () => {
  it('shows what was found, in two groups, with coverage and examples', async () => {
    await open({ [`GET ${ROUTE}`]: { body: settings() } });
    const defaults = screen.getByRole('group', { name: 'Searched by default' });
    const category = within(defaults).getByRole('checkbox', { name: /category/ });
    expect(category).toBeChecked();
    expect(category).toHaveAccessibleDescription('In 1,204 of 1,250 products · 3 distinct values · For example: Sofas, Desks');
    expect(within(defaults).getByText('Default')).toBeInTheDocument();
    const others = screen.getByRole('group', { name: 'Other fields found' });
    expect(within(others).getByRole('checkbox', { name: 'supplier' })).not.toBeChecked();
    expect(screen.getByText('Using the default list.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Use defaults' })).toBeDisabled();
    expect(screen.queryByRole('button', { name: 'Rebuild index' })).not.toBeInTheDocument();
  });

  it('saves the ticked keys, keeping saved keys the catalogue does not have, and goes back to the defaults', async () => {
    let current = settings({ mode: 'custom', keys: ['category', 'finish'] });
    const { fetchFn } = await open({
      [`GET ${ROUTE}`]: () => ({ body: current }),
      [`PUT ${ROUTE}`]: (body) => {
        const { keys } = body as { keys: string[] | null };
        current = settings(keys ? { mode: 'custom', keys } : {});
        return { body: current };
      },
    });
    expect(screen.getByText('Using your custom list.')).toBeInTheDocument();
    expect(screen.getByRole('checkbox', { name: 'finish' })).toBeChecked();
    fireEvent.click(screen.getByRole('checkbox', { name: 'supplier' }));
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(sentBodies(fetchFn, 'PUT', ROUTE)).toEqual([{ keys: ['category', 'finish', 'supplier'] }]));
    await waitFor(() => expect(screen.getByRole('button', { name: 'Use defaults' })).toBeEnabled());
    fireEvent.click(screen.getByRole('button', { name: 'Use defaults' }));
    await screen.findByText('Using the default list.', { selector: 'form p' });
    expect(sentBodies(fetchFn, 'PUT', ROUTE)[1]).toEqual({ keys: null });
  });

  it('shows a refusal from the API', async () => {
    await open({ [`GET ${ROUTE}`]: { body: settings() }, [`PUT ${ROUTE}`]: { status: 503, body: { detail: 'The catalogue is unavailable right now.' } } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Unavailable');
  });

  it('will not save more than 20 keys', async () => {
    const many = Array.from({ length: 21 }, (_, i) => `k${i}`);
    await open({ [`GET ${ROUTE}`]: { body: settings({ keys: many }) } });
    expect(screen.getByRole('alert')).toHaveTextContent('21 are ticked');
    expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();
  });

  it('points to the import page when nothing is found', async () => {
    await open({ [`GET ${ROUTE}`]: { body: settings({ keys: [], available: [], products: 0 }) } });
    expect(screen.getByText(/No text attributes found/)).toBeInTheDocument();
    expect(screen.getAllByRole('link', { name: 'Import products' }).some((link) => link.closest('main'))).toBe(true);
  });

  it('rebuilds the index and hides the notice when the job succeeds', async () => {
    let current = stale;
    await open({
      [`GET ${ROUTE}`]: () => ({ body: current }),
      'POST /v1/catalog/reindex': { status: 202, body: { job: job('queued') } },
      'GET /v1/catalog/rebuilds/rb-1': () => { current = settings(); return { body: job('succeeded') }; },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Rebuild index' }));
    expect(await screen.findByText('Index rebuilt.')).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Rebuild index' })).not.toBeInTheDocument());
  });

  it.each([
    ['a failed job', { status: 202, body: { job: job('queued') } }, 'The rebuild failed: OpenSearchError: no space.'],
    ['a conflict', { status: 409, body: { detail: 'A rebuild is already in progress for this account.' } }, 'already in progress'],
  ])('reports %s', async (_, reply, message) => {
    await open({
      [`GET ${ROUTE}`]: { body: stale },
      'POST /v1/catalog/reindex': reply,
      'GET /v1/catalog/rebuilds/rb-1': { body: job('failed', 'OpenSearchError: no space') },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Rebuild index' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(message);
    expect(screen.getByRole('button', { name: 'Rebuild index' })).toBeEnabled();
  });
});
