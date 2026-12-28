import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { beforeAll, describe, expect, it, vi } from 'vitest';
import type { Rule } from '../api/types';
import { renderConsole, sentBodies } from '../testing';

// Radix Switch measures itself inside a <form>; jsdom has no ResizeObserver.
beforeAll(() => {
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} });
});

const rule = (over: Partial<Rule> = {}): Rule => ({
  rule_id: 'r1', name: 'Winter boots', enabled: true, condition: { match: 'is', query: 'boots' }, priority: 100,
  starts_at: null, ends_at: null, pins: [{ product_id: 'P1', position: 1 }, { product_id: 'P2', position: 2 }],
  boosts: [{ field: 'brand', values: ['Acme'], factor: 2 }, { field: 'color', values: ['red'], factor: 0.5 }],
  hide: ['H1', 'H2', 'H3'], created_at: '2026-12-01T10:00:00Z', updated_at: '2026-12-01T10:00:00Z', ...over,
});
const sale = rule({ rule_id: 'r2', name: 'Sale', enabled: false, condition: { match: 'always' }, pins: [], boosts: [], hide: ['X'], starts_at: '2026-12-20T09:00:00Z', ends_at: '2026-12-24T09:00:00Z' });

const FULL = (r: Rule) => ({
  name: r.name, enabled: r.enabled, condition: r.condition, priority: r.priority, starts_at: r.starts_at, ends_at: r.ends_at,
  pins: r.pins, boosts: r.boosts, hide: r.hide,
});

const type = (label: string | RegExp, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });

describe('rules list', () => {
  it('shows each rule with plain summaries', async () => {
    renderConsole('/admin/rules', { 'GET /v1/merchandising/rules': { body: { rules: [rule(), sale] } } });
    await screen.findByText('Winter boots');
    expect(screen.getByText('Query is “boots”')).toBeInTheDocument();
    expect(screen.getByText('2 pins · 1 boost · 1 bury · 3 hidden')).toBeInTheDocument();
    expect(screen.getByText('Every query')).toBeInTheDocument();
    expect(screen.getByText('1 hidden')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Delete rule Sale' })).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Edit rule Winter boots' })).toHaveAttribute('href', '/admin/rules/r1');
    expect(screen.getByRole('link', { name: 'Preview rule Winter boots' })).toHaveAttribute('href', '/admin/rules/preview?query=boots');
    expect(screen.queryByRole('link', { name: 'Preview rule Sale' })).toBeNull();
    expect(screen.getByRole('switch', { name: 'Enable rule Winter boots' })).toBeChecked();
    expect(screen.getByRole('switch', { name: 'Enable rule Sale' })).not.toBeChecked();
  });

  it('shows an empty state with a link to create a rule', async () => {
    renderConsole('/admin/rules', { 'GET /v1/merchandising/rules': { body: { rules: [] } } });
    expect(await screen.findByRole('link', { name: 'Create your first rule' })).toHaveAttribute('href', '/admin/rules/new');
  });

  it('asks before toggling; Cancel sends nothing; confirm sends the full rule with enabled flipped', async () => {
    const { fetchFn } = renderConsole('/admin/rules', {
      'GET /v1/merchandising/rules': { body: { rules: [rule()] } },
      'PUT /v1/merchandising/rules/r1': (body) => ({ body: { ...rule(), ...(body as object) } }),
    });
    fireEvent.click(await screen.findByRole('switch', { name: 'Enable rule Winter boots' }));
    let dialog = await screen.findByRole('alertdialog');
    expect(within(dialog).getByRole('heading', { name: 'Turn off this rule?' })).toBeInTheDocument();
    expect(within(dialog).getByText('Searches stop using “Winter boots” from the next search. The rule is kept.')).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }));
    expect(sentBodies(fetchFn, 'PUT', '/v1/merchandising/rules/r1')).toHaveLength(0);
    expect(screen.getByRole('switch', { name: 'Enable rule Winter boots' })).toBeChecked();

    fireEvent.click(screen.getByRole('switch', { name: 'Enable rule Winter boots' }));
    dialog = await screen.findByRole('alertdialog');
    expect(sentBodies(fetchFn, 'PUT', '/v1/merchandising/rules/r1')).toHaveLength(0);
    fireEvent.click(within(dialog).getByRole('button', { name: 'Turn off rule' }));
    await waitFor(() => expect(screen.getByRole('switch', { name: 'Enable rule Winter boots' })).not.toBeChecked());
    expect(sentBodies(fetchFn, 'PUT', '/v1/merchandising/rules/r1')).toEqual([{ ...FULL(rule()), enabled: false }]);
    expect(await screen.findByText('Rule disabled')).toBeInTheDocument();
  });

  it('turning a rule on describes what will change and sends enabled true after confirming', async () => {
    const { fetchFn } = renderConsole('/admin/rules', {
      'GET /v1/merchandising/rules': { body: { rules: [sale] } },
      'PUT /v1/merchandising/rules/r2': (body) => ({ body: { ...sale, ...(body as object) } }),
    });
    fireEvent.click(await screen.findByRole('switch', { name: 'Enable rule Sale' }));
    const dialog = await screen.findByRole('alertdialog');
    expect(within(dialog).getByRole('heading', { name: 'Turn on this rule?' })).toBeInTheDocument();
    expect(within(dialog).getByText(/“Sale” will apply to the next search: Every query; 1 hidden; schedule/)).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Turn on rule' }));
    await waitFor(() => expect(sentBodies(fetchFn, 'PUT', '/v1/merchandising/rules/r2')).toEqual([{ ...FULL(sale), enabled: true }]));
    expect(await screen.findByText('Rule enabled')).toBeInTheDocument();
  });

  it('keeps the old state and shows the error in the dialog when toggling fails', async () => {
    renderConsole('/admin/rules', {
      'GET /v1/merchandising/rules': { body: { rules: [rule()] } },
      'PUT /v1/merchandising/rules/r1': { status: 500, body: { detail: 'boom' } },
    });
    fireEvent.click(await screen.findByRole('switch', { name: 'Enable rule Winter boots' }));
    const dialog = await screen.findByRole('alertdialog');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Turn off rule' }));
    await within(dialog).findByRole('alert');
    expect(screen.getByRole('button', { name: 'Turn off rule' })).toBeInTheDocument();
    expect(screen.getByRole('switch', { name: 'Enable rule Winter boots' })).toBeChecked();
  });

  it('asks before deleting; Cancel sends nothing; confirm deletes and the row goes after reload', async () => {
    let rules = [rule(), sale];
    const { fetchFn } = renderConsole('/admin/rules', {
      'GET /v1/merchandising/rules': () => ({ body: { rules } }),
      'DELETE /v1/merchandising/rules/r1': () => { rules = [sale]; return { status: 204 }; },
    });
    fireEvent.click(await screen.findByRole('button', { name: 'Delete rule Winter boots' }));
    const dialog = await screen.findByRole('alertdialog');
    expect(within(dialog).getByText(/Winter boots/)).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }));
    expect(sentBodies(fetchFn, 'DELETE', '/v1/merchandising/rules/r1')).toHaveLength(0);
    fireEvent.click(screen.getByRole('button', { name: 'Delete rule Winter boots' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Delete rule' }));
    await waitFor(() => expect(screen.queryByText('Winter boots')).toBeNull());
    expect(fetchFn.mock.calls.filter(([, init]) => init?.method === 'DELETE')).toHaveLength(1);
  });

  it('keeps the dialog open with a message when delete fails', async () => {
    renderConsole('/admin/rules', {
      'GET /v1/merchandising/rules': { body: { rules: [rule()] } },
      'DELETE /v1/merchandising/rules/r1': { status: 500, body: { detail: 'boom' } },
    });
    fireEvent.click(await screen.findByRole('button', { name: 'Delete rule Winter boots' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Delete rule' }));
    const dialog = await screen.findByRole('alertdialog');
    await within(dialog).findByRole('alert');
    expect(screen.getByRole('button', { name: 'Delete rule' })).toBeInTheDocument();
  });
});

describe('rule editor', () => {
  const emptyList = { 'GET /v1/merchandising/rules': { body: { rules: [] } } };

  it('creates a rule prefilled from ?query with pins, boost, bury, hide and a schedule', async () => {
    const { fetchFn } = renderConsole('/admin/rules/new?query=boots', {
      ...emptyList,
      'POST /v1/merchandising/rules': (body) => ({ status: 201, body: { ...rule(), ...(body as object) } }),
    });
    await screen.findByRole('heading', { level: 1, name: 'New rule' });
    expect(screen.getByLabelText('Name')).toHaveValue('Rule for “boots”');
    expect(screen.getByLabelText('When')).toHaveValue('is');
    expect(screen.getByLabelText('Query text')).toHaveValue('boots');

    fireEvent.click(screen.getByRole('button', { name: 'Add pin' }));
    expect(screen.getByLabelText('Pin 1 product ID')).toHaveFocus();
    type('Pin 1 product ID', 'P1');
    type('Pin 1 position', '2');
    fireEvent.click(screen.getByRole('button', { name: 'Add boost' }));
    fireEvent.change(screen.getByLabelText('Row 1 field'), { target: { value: 'attribute' } });
    type('Row 1 attribute key', 'material');
    type('Row 1 values', 'wool, leather');
    expect(screen.getByLabelText('Row 1 factor')).toHaveValue(2);
    fireEvent.click(screen.getByRole('button', { name: 'Add bury' }));
    type('Row 2 values', 'red');
    fireEvent.change(screen.getByLabelText('Row 2 field'), { target: { value: 'color' } });
    expect(screen.getByText('Buries')).toBeInTheDocument();
    type('Product IDs to hide', 'H1\nH2, H3');
    type('Starts', '2026-12-20T09:00');
    type('Ends', '2026-12-24T18:30');
    fireEvent.click(screen.getByRole('button', { name: 'Create rule' }));

    await waitFor(() => expect(sentBodies(fetchFn, 'POST', '/v1/merchandising/rules')).toHaveLength(1));
    expect(sentBodies(fetchFn, 'POST', '/v1/merchandising/rules')[0]).toEqual({
      name: 'Rule for “boots”', enabled: true, condition: { match: 'is', query: 'boots' }, priority: 100,
      starts_at: new Date('2026-12-20T09:00').toISOString(), ends_at: new Date('2026-12-24T18:30').toISOString(),
      pins: [{ product_id: 'P1', position: 2 }],
      boosts: [{ field: 'attributes.material', values: ['wool', 'leather'], factor: 2 }, { field: 'color', values: ['red'], factor: 0.5 }],
      hide: ['H1', 'H2', 'H3'],
    });
    expect(await screen.findByRole('heading', { level: 1, name: 'Merchandising rules' })).toBeInTheDocument();
    expect(screen.getByText('Rule created')).toBeInTheDocument();
  });

  it('sends nothing and focuses the first invalid field when there are no actions', async () => {
    const { fetchFn } = renderConsole('/admin/rules/new', emptyList);
    await screen.findByLabelText('Name');
    type('Name', 'Anything');
    fireEvent.click(screen.getByRole('button', { name: 'Create rule' }));
    expect(await screen.findByText(/Fix 1 problem/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Add pin' })).toHaveFocus();
    expect(screen.getByRole('button', { name: 'Add pin' })).toHaveAttribute('aria-invalid', 'true');
    expect(sentBodies(fetchFn, 'POST', '/v1/merchandising/rules')).toHaveLength(0);
  });

  it('requires a query, rejects duplicate pin positions and pinned plus hidden products', async () => {
    const { fetchFn } = renderConsole('/admin/rules/new', emptyList);
    await screen.findByLabelText('Name');
    type('Name', 'Bad');
    fireEvent.change(screen.getByLabelText('When'), { target: { value: 'contains' } });
    fireEvent.click(screen.getByRole('button', { name: 'Add pin' }));
    fireEvent.click(screen.getByRole('button', { name: 'Add pin' }));
    type('Pin 1 product ID', 'P1');
    type('Pin 2 product ID', 'P2');
    type('Pin 1 position', '1');
    type('Pin 2 position', '1');
    type('Product IDs to hide', 'P2');
    fireEvent.click(screen.getByRole('button', { name: 'Create rule' }));
    expect(await screen.findByText(/Fix 3 problems/)).toBeInTheDocument();
    const query = screen.getByLabelText('Query text');
    expect(query).toHaveFocus();
    expect(query).toHaveAttribute('aria-invalid', 'true');
    expect(query).toHaveAccessibleDescription('Enter the query this rule applies to.');
    expect(screen.getByLabelText('Pin 2 position')).toHaveAccessibleDescription(/already used/);
    expect(screen.getByLabelText('Product IDs to hide')).toHaveAccessibleDescription(/pinned and hidden: P2/);
    expect(sentBodies(fetchFn, 'POST', '/v1/merchandising/rules')).toHaveLength(0);
  });

  it('moves focus to Add pin when a pin is removed', async () => {
    renderConsole('/admin/rules/new', emptyList);
    await screen.findByLabelText('Name');
    fireEvent.click(screen.getByRole('button', { name: 'Add pin' }));
    fireEvent.click(screen.getByRole('button', { name: 'Remove pin 1' }));
    expect(screen.getByRole('button', { name: 'Add pin' })).toHaveFocus();
  });

  it('loads a rule to edit and saves the whole body with PUT', async () => {
    const { fetchFn } = renderConsole('/admin/rules/r1', {
      'GET /v1/merchandising/rules/r1': { body: rule() },
      'GET /v1/merchandising/rules': { body: { rules: [rule()] } },
      'PUT /v1/merchandising/rules/r1': (body) => ({ body: { ...rule(), ...(body as object) } }),
    });
    await screen.findByRole('heading', { level: 1, name: 'Edit rule' });
    await waitFor(() => expect(screen.getByLabelText('Name')).toHaveValue('Winter boots'));
    expect(screen.getByLabelText('Product IDs to hide')).toHaveValue('H1\nH2\nH3');
    type('Priority', '200');
    fireEvent.click(screen.getByRole('button', { name: 'Save changes' }));
    await waitFor(() => expect(sentBodies(fetchFn, 'PUT', '/v1/merchandising/rules/r1')).toHaveLength(1));
    expect(sentBodies(fetchFn, 'PUT', '/v1/merchandising/rules/r1')[0]).toEqual({ ...FULL(rule()), priority: 200 });
    expect(await screen.findByText('Rule saved')).toBeInTheDocument();
  });

  it('shows the server message on a 422 and keeps the form values', async () => {
    renderConsole('/admin/rules/r1', {
      'GET /v1/merchandising/rules/r1': { body: rule() },
      'PUT /v1/merchandising/rules/r1': { status: 422, body: { detail: 'ends_at must be after starts_at' } },
    });
    await waitFor(() => expect(screen.getByLabelText('Name')).toHaveValue('Winter boots'));
    type('Name', 'Changed');
    fireEvent.click(screen.getByRole('button', { name: 'Save changes' }));
    expect((await screen.findByRole('alert')).textContent).toMatch(/ends_at must be after starts_at/);
    expect(screen.getByLabelText('Name')).toHaveValue('Changed');
  });

  it('shows a way back when the rule does not exist', async () => {
    renderConsole('/admin/rules/nope', { 'GET /v1/merchandising/rules/nope': { status: 404, body: { detail: 'Not Found' } } });
    await screen.findByRole('alert');
    expect(screen.getByRole('link', { name: 'Back to rules' })).toHaveAttribute('href', '/admin/rules');
  });
});

describe('preview', () => {
  const product = (id: string, title: string, rank: number) => ({ product_id: id, title, brand: 'Acme', color: 'red', snippet: '', rank, score: 1 });
  const response = (results: ReturnType<typeof product>[], extra = {}) => ({
    results, total_matches: results.length, page: 1, page_size: 10, retrieval: 'lexical', applied_rules: [], expanded_queries: [], rewritten_query: null, error: null, ...extra,
  });
  const routes = {
    'GET /v1/merchandising/rules': { body: { rules: [rule()] } },
    'POST /v1/merchandising/preview': {
      body: {
        without_merchandising: response([product('A', 'Alpha', 1), product('B', 'Beta', 2), product('C', 'Gamma', 3)]),
        with_merchandising: response([product('C', 'Gamma', 1), product('A', 'Alpha', 2), product('N', 'Nova', 3)], { applied_rules: ['r1'], expanded_queries: ['sneakers'] }),
      },
    },
  };

  it('runs on its own from ?query and shows both columns with movement labels and rule names', async () => {
    const { fetchFn } = renderConsole('/admin/rules/preview?query=boots', routes);
    await screen.findByRole('heading', { level: 2, name: 'With merchandising' });
    expect(sentBodies(fetchFn, 'POST', '/v1/merchandising/preview')).toEqual([{ query: 'boots', page_size: 10 }]);
    expect(screen.getByRole('heading', { level: 2, name: 'Without merchandising' })).toBeInTheDocument();
    expect(screen.getByText('Pinned/moved up 2')).toBeInTheDocument();
    expect(screen.getByText('Moved down 1')).toBeInTheDocument();
    expect(screen.getByText('New in top results')).toBeInTheDocument();
    expect(screen.getByText(/Hidden or pushed out: Beta \(B\)/)).toBeInTheDocument();
    await waitFor(() => expect(screen.getByText(/Rules applied: Winter boots/)).toBeInTheDocument());
    expect(screen.getByText(/Synonyms used: sneakers/)).toBeInTheDocument();
    expect(screen.queryByText(/Understood as/)).not.toBeInTheDocument();
  });

  it('says which product types the query was understood as', async () => {
    const understood = { attribute: 'category', types: [{ value: 'Sofas', share: 0.82 }, { value: 'Chairs', share: 0.1 }] };
    renderConsole('/admin/rules/preview?query=sofa', {
      ...routes,
      'POST /v1/merchandising/preview': {
        body: { without_merchandising: response([]), with_merchandising: response([], { understood, corrected_query: 'sofa', price_limit: { gt: null, gte: null, lt: 500, lte: null } }) },
      },
    });
    expect(await screen.findByText('Understood as: Sofas, Chairs')).toBeInTheDocument();
    expect(screen.getByText('Spelling corrected to “sofa”.')).toBeInTheDocument();
    expect(screen.getByText('Price limit read from the search: under 500.')).toBeInTheDocument();
  });

  it('does not run without a query and runs on submit', async () => {
    const { fetchFn } = renderConsole('/admin/rules/preview', routes);
    await screen.findByLabelText('Query');
    fireEvent.click(screen.getByRole('button', { name: 'Preview' }));
    expect(screen.getByLabelText('Query')).toHaveFocus();
    expect(sentBodies(fetchFn, 'POST', '/v1/merchandising/preview')).toHaveLength(0);
    type('Query', 'shoes');
    type('Locale (optional)', 'en-US');
    fireEvent.click(screen.getByRole('button', { name: 'Preview' }));
    await screen.findByRole('heading', { level: 2, name: 'With merchandising' });
    expect(sentBodies(fetchFn, 'POST', '/v1/merchandising/preview')).toEqual([{ query: 'shoes', locale: 'en-US', page_size: 10 }]);
  });
});
