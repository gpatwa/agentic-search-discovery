import { cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import type { QueryRewrite, Rule, SynonymSet } from '../api/types';
import { renderConsole, sentBodies, type Handler } from '../testing';

beforeAll(() => {
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} });
});
afterEach(cleanup);

const rewrite = (over: Partial<QueryRewrite> = {}): QueryRewrite => ({
  rewrite_id: 'r1', query: 'sofaa', rewrite: 'sofa', status: 'suggested', source: 'mcp', products_found: 3,
  sample_product_ids: ['P1', 'P2'], created_at: '2026-12-01T10:00:00Z', updated_at: '2026-12-01T10:00:00Z', ...over,
});
const rule = (over: Partial<Rule> = {}): Rule => ({
  rule_id: 'u1', name: 'Winter boots', enabled: false, condition: { match: 'is', query: 'boots' }, priority: 100,
  starts_at: null, ends_at: null, pins: [{ product_id: 'P1', position: 1 }], boosts: [{ field: 'brand', values: ['Acme'], factor: 2 }],
  hide: ['H1'], created_at: '2026-12-01T10:00:00Z', updated_at: '2026-12-01T10:00:00Z', ...over,
});
const twoWay = (over: Partial<SynonymSet> = {}): SynonymSet => ({
  synonym_id: 's1', kind: 'two_way', enabled: false, terms: ['sofa', 'couch'], input: null, synonyms: [], created_at: '2026-12-01T10:00:00Z', ...over,
});
const oneWay = (over: Partial<SynonymSet> = {}): SynonymSet => ({
  synonym_id: 's2', kind: 'one_way', enabled: false, terms: [], input: 'tv', synonyms: ['television', 'screen'], created_at: '2026-12-02T10:00:00Z', ...over,
});
const FULL = (r: Rule) => ({
  name: r.name, enabled: r.enabled, condition: r.condition, priority: r.priority, starts_at: r.starts_at, ends_at: r.ends_at,
  pins: r.pins, boosts: r.boosts, hide: r.hide,
});

const idle = {
  available: true, provider: 'scripted', enabled: false, automatic: true, interval_seconds: 21600, state: 'never',
  last_run_started_at: null, last_run_finished_at: null, last_run_trigger: null, next_run_at: null, last_error: null,
  pending: 0, max_pending: 50, counts: null,
};
type Data = { rewrites?: QueryRewrite[]; rules?: Rule[]; synonyms?: SynonymSet[] };
/** Routes that read the data lazily, so a test can change it between loads. */
function routes(data: Data, extra: Record<string, Handler> = {}): Record<string, Handler> {
  return {
    'GET /v1/merchandising/rewrite-suggestions': { body: { ...idle, available: false, provider: null } },
    'GET /v1/merchandising/rewrites': (_b, url) => ({
      body: { rewrites: (data.rewrites ?? []).filter((item) => !url.searchParams.get('status') || item.status === url.searchParams.get('status')) },
    }),
    'GET /v1/merchandising/rules': () => ({ body: { rules: data.rules ?? [] } }),
    'GET /v1/merchandising/synonyms': () => ({ body: { synonyms: data.synonyms ?? [] } }),
    ...extra,
  };
}
const region = (name: string) => screen.findByRole('region', { name: new RegExp(name) });

describe('proposals lists', () => {
  const data = (): Data => ({
    rewrites: [rewrite(), rewrite({ rewrite_id: 'r2', query: 'old', status: 'approved' }), rewrite({ rewrite_id: 'r3', query: 'nope', status: 'rejected' })],
    rules: [rule(), rule({ rule_id: 'u2', name: 'Live rule', enabled: true })],
    synonyms: [twoWay(), oneWay({ enabled: true, synonym_id: 's3' })],
  });

  it('lists only suggested rewrites, disabled rules and disabled sets, asking for ?status=suggested', async () => {
    const { fetchFn } = renderConsole('/admin/proposals', routes(data()));
    const rewrites = await region('Rewrites waiting for review');
    expect(within(rewrites).getByText('sofaa')).toBeInTheDocument();
    expect(within(rewrites).getByText('P1, P2')).toBeInTheDocument();
    expect(within(rewrites).getByText('Proposed by an AI agent through MCP')).toBeInTheDocument();
    expect(within(rewrites).getByText('mcp')).toBeInTheDocument();
    expect(within(rewrites).queryByText('old')).toBeNull();
    expect(within(rewrites).queryByText('nope')).toBeNull();
    expect(fetchFn.mock.calls.some(([url]) => String(url).endsWith('/rewrites?status=suggested'))).toBe(true);
    expect(fetchFn.mock.calls.every(([url]) => !String(url).includes('/rewrites') || String(url).endsWith('?status=suggested'))).toBe(true);

    const rules = await region('Disabled rules');
    expect(within(rules).getByRole('link', { name: 'Winter boots' })).toHaveAttribute('href', '/admin/rules/u1');
    expect(within(rules).getByText('Query is “boots”')).toBeInTheDocument();
    expect(within(rules).queryByText('Live rule')).toBeNull();
    expect(within(rules).getByText(/Rules do not record who created them/)).toBeInTheDocument();

    const sets = await region('Disabled synonym sets');
    expect(within(sets).getByText('sofa ↔ couch')).toBeInTheDocument();
    expect(within(sets).queryByText(/tv →/)).toBeNull();
    expect(within(sets).getByText(/Synonym sets do not record who created them/)).toBeInTheDocument();
    expect(screen.queryByText('Nothing is waiting for review. Proposals from AI agents, turned-off rules and synonym sets will appear here.')).toBeNull();
  });

  it('shows previews with the right links and the honest caveats', async () => {
    renderConsole('/admin/proposals', routes({ rewrites: [rewrite()], rules: [rule(), rule({ rule_id: 'u3', name: 'Sitewide', condition: { match: 'always' } })], synonyms: [twoWay(), oneWay()] }));
    expect(await screen.findByRole('link', { name: 'Preview rewrite for sofaa' })).toHaveAttribute('href', '/admin/rules/preview?query=sofa');
    expect(screen.getByRole('link', { name: 'Preview live results for rule Winter boots' })).toHaveAttribute('href', '/admin/rules/preview?query=boots');
    expect(screen.queryByRole('link', { name: 'Preview live results for rule Sitewide' })).toBeNull();
    expect(screen.getByRole('link', { name: 'Preview live results for synonym set sofa ↔ couch' })).toHaveAttribute('href', '/admin/rules/preview?query=sofa');
    expect(screen.getByRole('link', { name: 'Preview live results for synonym set tv → television, screen' })).toHaveAttribute('href', '/admin/rules/preview?query=tv');
    expect(screen.getByText("Preview shows today's results for the rewrite text, which is what a shopper would see after approval when their query finds nothing.")).toBeInTheDocument();
    expect(screen.getByText("Preview shows today's live results. A disabled rule is not applied in the preview, so it shows what shoppers see now, not what this rule would do.")).toBeInTheDocument();
    expect(screen.getByText("Preview shows today's live results. A disabled set is not applied in the preview, so it shows what shoppers see now, not what this set would do.")).toBeInTheDocument();
  });

  it('shows an overall empty state when nothing waits', async () => {
    renderConsole('/admin/proposals', routes({ rules: [rule({ enabled: true })], synonyms: [twoWay({ enabled: true })] }));
    expect(await screen.findByText('Nothing is waiting for review. Proposals from AI agents, turned-off rules and synonym sets will appear here.')).toBeInTheDocument();
    expect(screen.getByText('No rewrites are waiting for review.')).toBeInTheDocument();
    expect(screen.queryByRole('status', { name: /Loading/ })).toBeNull();
    expect(screen.queryByRole('link', { name: /^Proposals/ })).toHaveAccessibleName('Proposals');
  });

  it('shows an error with Retry for a section that fails to load, and recovers', async () => {
    let fail = true;
    renderConsole('/admin/proposals', routes({ rewrites: [rewrite()] }, {
      'GET /v1/merchandising/rules': () => (fail ? { status: 500, body: { detail: 'boom' } } : { body: { rules: [rule()] } }),
    }));
    const section = await region('Disabled rules');
    const alert = await within(section).findByRole('alert');
    expect(alert).toBeInTheDocument();
    expect(within(await region('Rewrites waiting for review')).getByText('sofaa')).toBeInTheDocument();
    expect(screen.queryByText('Nothing is waiting for review. Proposals from AI agents, turned-off rules and synonym sets will appear here.')).toBeNull();
    fail = false;
    fireEvent.click(within(alert).getByRole('button', { name: 'Retry' }));
    expect(await within(section).findByText('Winter boots')).toBeInTheDocument();
  });
});

describe('proposals nav badge', () => {
  it('shows the total with an accessible name and updates after an action', async () => {
    const data: Data = { rewrites: [rewrite()], rules: [rule()], synonyms: [twoWay()] };
    renderConsole('/admin/proposals', routes(data, {
      'POST /v1/merchandising/rewrites/r1/approve': () => { data.rewrites = []; return { body: rewrite({ status: 'approved' }) }; },
    }));
    const nav = await screen.findByRole('navigation', { name: 'Console sections' });
    const link = await within(nav).findByRole('link', { name: 'Proposals, 3 waiting' });
    expect(link).toHaveTextContent(/^Proposals/);
    expect(within(link).getByText('3')).toHaveClass('admin-nav-count');
    fireEvent.click(await screen.findByRole('button', { name: 'Approve rewrite for sofaa' }));
    fireEvent.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Approve rewrite' }));
    expect(await within(nav).findByRole('link', { name: 'Proposals, 2 waiting' })).toBeInTheDocument();
  });

  it('shows no badge when the count is zero or cannot be loaded', async () => {
    renderConsole('/admin/proposals', routes({}));
    const nav = await screen.findByRole('navigation', { name: 'Console sections' });
    await screen.findByText('Nothing is waiting for review. Proposals from AI agents, turned-off rules and synonym sets will appear here.');
    expect(within(nav).getByRole('link', { name: 'Proposals' })).toBeInTheDocument();
    expect(nav.querySelector('.admin-nav-count')).toBeNull();
    cleanup();
    renderConsole('/admin/proposals', {});
    const second = await screen.findByRole('navigation', { name: 'Console sections' });
    await waitFor(() => expect(screen.getAllByRole('alert').length).toBeGreaterThan(0));
    expect(second.querySelector('.admin-nav-count')).toBeNull();
  });
});

describe('approve and reject a rewrite', () => {
  const open = (extra: Record<string, Handler> = {}) => renderConsole('/admin/proposals', routes({ rewrites: [rewrite()] }, extra));

  it('approve: shows what will change, sends nothing before confirming, then exactly one POST', async () => {
    const { fetchFn } = open({ 'POST /v1/merchandising/rewrites/r1/approve': { body: rewrite({ status: 'approved' }) } });
    fireEvent.click(await screen.findByRole('button', { name: 'Approve rewrite for sofaa' }));
    const dialog = await screen.findByRole('alertdialog');
    expect(within(dialog).getByRole('heading', { name: 'Approve this rewrite?' })).toBeInTheDocument();
    expect(dialog).toHaveTextContent('When a search for “sofaa” finds nothing, search will use “sofa” instead. It found 3 products when checked.');
    expect(sentBodies(fetchFn, 'POST', '/v1/merchandising/rewrites/r1/approve')).toHaveLength(0);
    fireEvent.click(within(dialog).getByRole('button', { name: 'Approve rewrite' }));
    await waitFor(() => expect(sentBodies(fetchFn, 'POST', '/v1/merchandising/rewrites/r1/approve')).toHaveLength(1));
    expect(await screen.findByText('Rewrite approved')).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull());
  });

  it('cancel sends nothing', async () => {
    const { fetchFn } = open();
    fireEvent.click(await screen.findByRole('button', { name: 'Approve rewrite for sofaa' }));
    fireEvent.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Cancel' }));
    fireEvent.click(screen.getByRole('button', { name: 'Reject rewrite for sofaa' }));
    fireEvent.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Cancel' }));
    expect(fetchFn.mock.calls.filter(([, init]) => init?.method === 'POST')).toHaveLength(0);
  });

  it('reject: asks first, then exactly one POST to reject', async () => {
    const { fetchFn } = open({ 'POST /v1/merchandising/rewrites/r1/reject': { body: rewrite({ status: 'rejected' }) } });
    fireEvent.click(await screen.findByRole('button', { name: 'Reject rewrite for sofaa' }));
    const dialog = await screen.findByRole('alertdialog');
    expect(within(dialog).getByRole('heading', { name: 'Reject this rewrite?' })).toBeInTheDocument();
    expect(dialog).toHaveTextContent('The rewrite from “sofaa” to “sofa” is kept as rejected and never used in search.');
    expect(sentBodies(fetchFn, 'POST', '/v1/merchandising/rewrites/r1/reject')).toHaveLength(0);
    fireEvent.click(within(dialog).getByRole('button', { name: 'Reject rewrite' }));
    await waitFor(() => expect(sentBodies(fetchFn, 'POST', '/v1/merchandising/rewrites/r1/reject')).toHaveLength(1));
    expect(sentBodies(fetchFn, 'POST', '/v1/merchandising/rewrites/r1/approve')).toHaveLength(0);
    expect(await screen.findByText('Rewrite rejected')).toBeInTheDocument();
  });

  it('keeps the dialog open and shows the error inside it when the action fails', async () => {
    open({ 'POST /v1/merchandising/rewrites/r1/approve': { status: 409, body: { detail: 'Already decided.' } } });
    fireEvent.click(await screen.findByRole('button', { name: 'Approve rewrite for sofaa' }));
    const dialog = await screen.findByRole('alertdialog');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Approve rewrite' }));
    const alert = await within(dialog).findByRole('alert');
    expect(alert).toHaveTextContent(/Already decided\./);
    expect(screen.getByRole('alertdialog')).toBeInTheDocument();
    expect(screen.getByText('sofaa', { selector: 'td' })).toBeInTheDocument();
  });
});

describe('turn on a rule or a synonym set', () => {
  it('rule: asks first, then PUTs the whole rule with enabled true', async () => {
    const data: Data = { rules: [rule()] };
    const { fetchFn } = renderConsole('/admin/proposals', routes(data, {
      'PUT /v1/merchandising/rules/u1': (body) => { data.rules = [{ ...rule(), ...(body as object) }]; return { body: data.rules[0] }; },
    }));
    fireEvent.click(await screen.findByRole('button', { name: 'Turn on rule Winter boots' }));
    const dialog = await screen.findByRole('alertdialog');
    expect(within(dialog).getByRole('heading', { name: 'Turn on this rule?' })).toBeInTheDocument();
    expect(dialog).toHaveTextContent('“Winter boots” will apply to the next search: Query is “boots”; 1 pin · 1 boost · 1 hidden; schedule Always.');
    expect(sentBodies(fetchFn, 'PUT', '/v1/merchandising/rules/u1')).toHaveLength(0);
    fireEvent.click(within(dialog).getByRole('button', { name: 'Turn on rule' }));
    await waitFor(() => expect(sentBodies(fetchFn, 'PUT', '/v1/merchandising/rules/u1')).toEqual([{ ...FULL(rule()), enabled: true }]));
    expect(await screen.findByText('Rule turned on')).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Turn on rule Winter boots' })).toBeNull());
  });

  it('two-way set: PUTs kind, enabled and terms only', async () => {
    const { fetchFn } = renderConsole('/admin/proposals', routes({ synonyms: [twoWay()] }, {
      'PUT /v1/merchandising/synonyms/s1': { body: twoWay({ enabled: true }) },
    }));
    fireEvent.click(await screen.findByRole('button', { name: 'Turn on synonym set sofa ↔ couch' }));
    const dialog = await screen.findByRole('alertdialog');
    expect(within(dialog).getByRole('heading', { name: 'Turn on this synonym set?' })).toBeInTheDocument();
    expect(dialog).toHaveTextContent('Searches will use sofa ↔ couch from the next search.');
    expect(sentBodies(fetchFn, 'PUT', '/v1/merchandising/synonyms/s1')).toHaveLength(0);
    fireEvent.click(within(dialog).getByRole('button', { name: 'Turn on synonym set' }));
    await waitFor(() => expect(sentBodies(fetchFn, 'PUT', '/v1/merchandising/synonyms/s1')).toEqual([{ kind: 'two_way', enabled: true, terms: ['sofa', 'couch'] }]));
  });

  it('one-way set: PUTs kind, enabled, input and synonyms only', async () => {
    const { fetchFn } = renderConsole('/admin/proposals', routes({ synonyms: [oneWay()] }, {
      'PUT /v1/merchandising/synonyms/s2': { body: oneWay({ enabled: true }) },
    }));
    fireEvent.click(await screen.findByRole('button', { name: 'Turn on synonym set tv → television, screen' }));
    fireEvent.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Turn on synonym set' }));
    await waitFor(() => expect(sentBodies(fetchFn, 'PUT', '/v1/merchandising/synonyms/s2')).toEqual([
      { kind: 'one_way', enabled: true, input: 'tv', synonyms: ['television', 'screen'] },
    ]));
  });

  it('shows a failed turn-on inside the dialog and keeps it open', async () => {
    renderConsole('/admin/proposals', routes({ rules: [rule()] }, { 'PUT /v1/merchandising/rules/u1': { status: 500, body: { detail: 'boom' } } }));
    fireEvent.click(await screen.findByRole('button', { name: 'Turn on rule Winter boots' }));
    const dialog = await screen.findByRole('alertdialog');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Turn on rule' }));
    await within(dialog).findByRole('alert');
    expect(screen.getByRole('alertdialog')).toBeInTheDocument();
  });
});
