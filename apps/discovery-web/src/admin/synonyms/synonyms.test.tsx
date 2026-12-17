import { cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { renderConsole, sentBodies } from '../testing';

const userEvent = {
  click: async (el: HTMLElement) => { fireEvent.click(el); },
  type: async (el: HTMLElement, text: string) => { fireEvent.change(el, { target: { value: text } }); },
  selectOptions: async (el: HTMLElement, value: string) => { fireEvent.change(el, { target: { value } }); },
};

const two = { synonym_id: 's1', kind: 'two_way', terms: ['sofa', 'couch'], input: null, synonyms: [], created_at: '2026-12-01T10:00:00Z' };
const one = { synonym_id: 's2', kind: 'one_way', terms: [], input: 'tv', synonyms: ['television', 'screen'], created_at: '2026-12-02T10:00:00Z' };
const rewrite = (over = {}) => ({
  rewrite_id: 'r1', query: 'sofaa', rewrite: 'sofa', status: 'suggested', source: 'manual', products_found: 3,
  sample_product_ids: ['P1', 'P2'], created_at: '2026-12-01T10:00:00Z', updated_at: '2026-12-01T10:00:00Z', ...over,
});
afterEach(cleanup);

describe('synonym sets', () => {
  it('lists sets with arrows and deletes through a confirm', async () => {
    let sets = [two, one];
    const { fetchFn } = renderConsole('/admin/synonyms', {
      'GET /v1/merchandising/synonyms': () => ({ body: { synonyms: sets } }),
      'DELETE /v1/merchandising/synonyms/s1': () => { sets = [one]; return { status: 204 }; },
    });
    await screen.findByText('sofa ↔ couch');
    expect(screen.getByText('tv → television, screen')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'Delete synonym set sofa ↔ couch' }));
    await userEvent.click(await screen.findByRole('button', { name: 'Delete synonym set', hidden: false }));
    await waitFor(() => expect(screen.queryByText('sofa ↔ couch')).not.toBeInTheDocument());
    expect(fetchFn.mock.calls.some(([, init]) => init?.method === 'DELETE')).toBe(true);
  });

  it('creates a two-way set and a one-way set with the right bodies', async () => {
    const { fetchFn } = renderConsole('/admin/synonyms', {
      'GET /v1/merchandising/synonyms': { body: { synonyms: [] } },
      'POST /v1/merchandising/synonyms': { status: 201, body: two },
    });
    await screen.findByText(/No synonym sets yet/);
    await userEvent.type(screen.getByLabelText('Terms'), 'sofa, couch ,, settee');
    await userEvent.click(screen.getByRole('button', { name: 'Add synonym set' }));
    await waitFor(() => expect(sentBodies(fetchFn, 'POST', '/v1/merchandising/synonyms')).toHaveLength(1));
    expect(sentBodies(fetchFn, 'POST', '/v1/merchandising/synonyms')[0]).toEqual({ kind: 'two_way', terms: ['sofa', 'couch', 'settee'] });
    expect(await screen.findByText('Synonym set added')).toBeInTheDocument();
    expect(screen.getByLabelText('Terms')).toHaveValue('');

    await userEvent.click(screen.getByRole('radio', { name: 'One way' }));
    await userEvent.type(screen.getByLabelText('When people search for'), 'tv');
    await userEvent.type(screen.getByLabelText('Also search for'), 'television, screen');
    await userEvent.click(screen.getByRole('button', { name: 'Add synonym set' }));
    await waitFor(() => expect(sentBodies(fetchFn, 'POST', '/v1/merchandising/synonyms')).toHaveLength(2));
    expect(sentBodies(fetchFn, 'POST', '/v1/merchandising/synonyms')[1]).toEqual({ kind: 'one_way', input: 'tv', synonyms: ['television', 'screen'] });
  });

  it('sends nothing when the form is invalid and focuses the first bad field', async () => {
    const { fetchFn } = renderConsole('/admin/synonyms', { 'GET /v1/merchandising/synonyms': { body: { synonyms: [] } } });
    await screen.findByText(/No synonym sets yet/);
    await userEvent.type(screen.getByLabelText('Terms'), 'sofa');
    await userEvent.click(screen.getByRole('button', { name: 'Add synonym set' }));
    const field = screen.getByLabelText('Terms');
    expect(field).toHaveAttribute('aria-invalid', 'true');
    expect(field).toHaveFocus();
    expect(screen.getByText('Enter at least 2 terms, separated by commas.')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('radio', { name: 'One way' }));
    await userEvent.click(screen.getByRole('button', { name: 'Add synonym set' }));
    expect(screen.getByLabelText('When people search for')).toHaveFocus();
    expect(screen.getByLabelText('Also search for')).toHaveAttribute('aria-invalid', 'true');
    expect(sentBodies(fetchFn, 'POST', '/v1/merchandising/synonyms')).toHaveLength(0);
  });
});

describe('rewrites', () => {
  const open = (path: string, extra = {}) => renderConsole(path, {
    'GET /v1/merchandising/synonyms': { body: { synonyms: [] } },
    'GET /v1/merchandising/rewrites': (_b, url) => ({
      body: { rewrites: url.searchParams.get('status') === 'approved' ? [rewrite({ status: 'approved' })] : [
        rewrite(), rewrite({ rewrite_id: 'r2', query: 'tvv', source: 'mcp' }), rewrite({ rewrite_id: 'r3', query: 'lapt', source: 'llm:claude' }), rewrite({ rewrite_id: 'r4', query: 'x', source: 'other' }),
      ] },
    }),
    ...extra,
  });
  const goToRewrites = async () => { fireEvent.mouseDown(screen.getByRole('tab', { name: 'Zero-result rewrites' }), { button: 0 }); await screen.findByText('sofaa'); };

  it('lists suggested by default, labels sources and filters by status', async () => {
    const { fetchFn } = open('/admin/synonyms');
    await screen.findByText(/No synonym sets yet/);
    await goToRewrites();
    expect(screen.getByText('Added in the console or API by a person')).toBeInTheDocument();
    expect(screen.getByText('Proposed by an AI agent through MCP')).toBeInTheDocument();
    expect(screen.getByText('Offline suggestion job (claude)')).toBeInTheDocument();
    expect(screen.getByText('llm:claude')).toBeInTheDocument();
    expect(screen.getAllByText('other')).toHaveLength(2);
    expect(screen.getAllByText('P1, P2').length).toBeGreaterThan(0);
    expect(fetchFn.mock.calls.some(([url]) => String(url).endsWith('/rewrites?status=suggested'))).toBe(true);
    await userEvent.selectOptions(screen.getByLabelText('Show rewrites that are'), 'approved');
    await waitFor(() => expect(fetchFn.mock.calls.some(([url]) => String(url).endsWith('/rewrites?status=approved'))).toBe(true));
    await waitFor(() => expect(screen.queryByText('tvv')).not.toBeInTheDocument());
    expect(screen.queryByRole('button', { name: 'Approve rewrite for sofaa' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Reject rewrite for sofaa' })).toBeInTheDocument();
  });

  it('approves and rejects with POST and reloads', async () => {
    const { fetchFn } = open('/admin/synonyms?tab=rewrites', {
      'POST /v1/merchandising/rewrites/r1/approve': { body: rewrite({ status: 'approved' }) },
      'POST /v1/merchandising/rewrites/r2/reject': { body: rewrite({ status: 'rejected' }) },
    });
    await screen.findByText('sofaa');
    const loads = () => fetchFn.mock.calls.filter(([url, init]) => String(url).includes('/rewrites?') && (init?.method ?? 'GET') === 'GET').length;
    const before = loads();
    await userEvent.click(screen.getByRole('button', { name: 'Approve rewrite for sofaa' }));
    expect(await screen.findByText('Rewrite approved: searches for “sofaa” that find nothing will search for “sofa”.')).toBeInTheDocument();
    await waitFor(() => expect(loads()).toBe(before + 1));
    await userEvent.click(screen.getByRole('button', { name: 'Reject rewrite for tvv' }));
    expect(await screen.findByText('Rewrite rejected')).toBeInTheDocument();
    expect(fetchFn.mock.calls.filter(([, init]) => init?.method === 'POST')).toHaveLength(2);
  });

  it('deletes a rewrite after confirming', async () => {
    const { fetchFn } = open('/admin/synonyms?tab=rewrites', { 'DELETE /v1/merchandising/rewrites/r1': { status: 204 } });
    await screen.findByText('sofaa');
    await userEvent.click(screen.getByRole('button', { name: 'Delete rewrite for sofaa' }));
    const dialog = await screen.findByRole('alertdialog');
    expect(within(dialog).getByText(/“sofaa” to “sofa”/)).toBeInTheDocument();
    await userEvent.click(within(dialog).getByRole('button', { name: 'Delete rewrite' }));
    await waitFor(() => expect(fetchFn.mock.calls.some(([, init]) => init?.method === 'DELETE')).toBe(true));
  });

  it('prefills the add form from ?query=, selects the tab, sends the body and shows a 422', async () => {
    let fail = true;
    const { fetchFn } = open('/admin/synonyms?query=sofaa', {
      'POST /v1/merchandising/rewrites': () => fail
        ? { status: 422, body: { detail: 'That rewrite finds no products.' } } : { status: 201, body: rewrite({ status: 'approved' }) },
    });
    await screen.findByText('sofaa', { selector: 'td' });
    expect(screen.getByRole('tab', { name: 'Zero-result rewrites' })).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByLabelText('Query that finds nothing')).toHaveValue('sofaa');
    expect(screen.getByLabelText('Show rewrites that are')).toHaveValue('all');
    await waitFor(() => expect(screen.getByLabelText('Search instead for')).toHaveFocus());
    fireEvent.change(screen.getByLabelText('Search instead for'), { target: { value: 'sofa' } });
    await userEvent.click(screen.getByRole('button', { name: 'Add rewrite' }));
    expect(await screen.findByText(/finds no products/)).toBeInTheDocument();
    expect(sentBodies(fetchFn, 'POST', '/v1/merchandising/rewrites')[0]).toEqual({ query: 'sofaa', rewrite: 'sofa' });
    fail = false;
    await userEvent.click(screen.getByRole('button', { name: 'Add rewrite' }));
    expect(await screen.findByText('Rewrite added')).toBeInTheDocument();
  });
});
