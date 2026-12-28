import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { CatalogSearchResponse } from './api';
import Storefront from './Storefront';

const KEY = 'dpk_test_public_key';
const found = (over: Partial<CatalogSearchResponse> = {}): CatalogSearchResponse => ({
  results: [{ product_id: 'HG-1', title: 'Cove grey linen sofa', brand: 'Quillbrook', color: 'grey', snippet: 'Deep seats.', rank: 1, attributes: { category: 'Sofas', price: 530 } }],
  total_matches: 30, page: 1, match: 'all', query_id: 'q-1', error: null,
  facets: {
    category: { type: 'values', values: [{ value: 'Sofas', count: 20 }, { value: 'Beds', count: 10 }] },
    brand_name: { type: 'values', values: [{ value: 'Quillbrook', count: 30 }] },
    price: { type: 'range', buckets: [{ from: 0, to: 50, count: 0 }, { from: 500, to: 1000, count: 12 }, { from: 1000, to: null, count: 3 }] },
  },
  ...over,
});
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });

type Routes = { config?: () => Response; search?: () => Response | Promise<Response>; suggest?: () => Response; events?: () => Response | Promise<Response> };

function setup(routes: Routes = {}) {
  const fetchMock = vi.fn(async (url: string, _init?: RequestInit) => {
    if (url === '/storefront/config.json') return (routes.config ?? (() => json({ api_key: KEY, name: 'Sample store' })))();
    if (url.endsWith('/catalog/search')) return (routes.search ?? (() => json(found())))();
    if (url.endsWith('/catalog/suggest')) return (routes.suggest ?? (() => json({ query: 'so', suggestions: [{ text: 'sofa', kind: 'query' }], products: [] })))();
    if (url.endsWith('/catalog/events')) return (routes.events ?? (() => json({ accepted: 1, duplicates: 0, rejected: [] })))();
    throw new Error(`unexpected ${url}`);
  });
  vi.stubGlobal('fetch', fetchMock);
  render(<MemoryRouter><Storefront /></MemoryRouter>);
  const calls = (path: string) => fetchMock.mock.calls.filter(([url]) => url.endsWith(path));
  const sent = (path: string) => calls(path).map(([, init]) => JSON.parse(String(init!.body)));
  return { fetchMock, calls, sent };
}

const box = () => screen.findByRole('combobox', { name: 'Search the store' });
const searchFor = async (text: string) => {
  fireEvent.change(await box(), { target: { value: text } });
  fireEvent.keyDown(await box(), { key: 'Enter' });
};

afterEach(() => { cleanup(); vi.useRealTimers(); vi.unstubAllGlobals(); });

describe('storefront configuration', () => {
  it.each([
    ['a missing file', () => new Response('not found', { status: 404 })],
    ['an HTML page instead of JSON', () => new Response('<!doctype html><title>app</title>', { status: 200 })],
    ['no key', () => json({ name: 'Sample store' })],
    ['a secret key', () => json({ api_key: 'dsk_secret' })],
  ])('says how to set the store up with %s', async (_name, config) => {
    const { fetchMock } = setup({ config });
    expect(await screen.findByRole('heading', { name: 'The sample store is not set up yet' })).toBeInTheDocument();
    expect(screen.getByText('scripts/self_run.sh seed')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: /docs\/SELF_RUN\.md/ })).toBeInTheDocument();
    expect(screen.queryByRole('combobox')).not.toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it('offers a retry when the config cannot be fetched', async () => {
    const config = vi.fn().mockReturnValueOnce(new Response('', { status: 502 })).mockReturnValue(json({ api_key: KEY }));
    setup({ config });
    fireEvent.click(await screen.findByRole('button', { name: 'Retry' }));
    expect(await box()).toBeInTheDocument();
  });
});

describe('storefront search', () => {
  it('says which price limit was read and can search for the text as typed', async () => {
    const search = vi.fn().mockReturnValueOnce(json(found({ price_limit: { gt: null, gte: null, lt: 49.5, lte: null } }))).mockReturnValueOnce(json(found({ corrected_query: 'velvet sofa', price_limit: { lt: 500 } }))).mockImplementation(() => json(found({})));
    const { sent } = setup({ search });
    await searchFor('lamp under $49.50');
    expect(await screen.findByText(/Showing results under \$49\.50\./)).toBeInTheDocument();
    await searchFor('velvt sofa under $500');
    expect(await screen.findByText(/Showing results for velvet sofa under \$500\./)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Search for “velvt sofa under $500” instead' }));
    await vi.waitFor(() => expect(screen.queryByText(/Showing results/)).not.toBeInTheDocument());
    expect(sent('/catalog/search').at(-1)).toMatchObject({ query: 'velvt sofa under $500', correct_spelling: false, read_price_limits: false, page: 1 });
  });

  it('says when the spelling was corrected and can search for the text as typed', async () => {
    const search = vi.fn().mockReturnValueOnce(json(found({ corrected_query: 'velvet sofa' }))).mockReturnValueOnce(json(found({ corrected_query: 'velvet sofa', page: 2 }))).mockImplementation(() => json(found({ results: [], total_matches: 0 })));
    const { sent } = setup({ search });
    await searchFor('velvt sofa');
    expect(await screen.findByText(/Showing results for velvet sofa\./)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /next/i }));
    fireEvent.click(await screen.findByRole('button', { name: 'Search for “velvt sofa” instead' }));
    expect(await screen.findByText('No products matched.')).toBeInTheDocument();
    expect(screen.queryByText(/Showing results for/)).not.toBeInTheDocument();
    const bodies = sent('/catalog/search');
    expect(bodies[0]).not.toHaveProperty('correct_spelling');
    expect(bodies.at(-1)).toMatchObject({ query: 'velvt sofa', correct_spelling: false, page: 1 });
  });

  it('starts with suggested searches, sends the public key and shows results, facets and counts', async () => {
    const { calls, sent } = setup();
    fireEvent.click(await screen.findByRole('button', { name: 'sofa' }));
    expect(await screen.findByRole('button', { name: 'Cove grey linen sofa' })).toBeInTheDocument();
    const [url, init] = calls('/catalog/search')[0];
    expect(url).toBe('/api/discovery/v1/catalog/search');
    expect(init!.headers).toMatchObject({ 'x-api-key': KEY });
    expect(sent('/catalog/search')[0]).toMatchObject({
      query: 'sofa', page: 1, page_size: 12, filters: {},
      facets: ['category', 'brand_name', 'colour', 'material', 'room', 'price'],
      facet_buckets: { price: { edges: [0, 50, 100, 250, 500, 1000] } },
    });
    expect(screen.getByText('$530')).toBeInTheDocument();
    expect(screen.getByText('30 products')).toBeInTheDocument();
    expect(screen.getByText('Page 1 of 3')).toBeInTheDocument();
    expect(screen.getByRole('checkbox', { name: 'Sofas 20' })).not.toBeChecked();
    expect(screen.getByRole('checkbox', { name: '$1000 and up 3' })).toBeInTheDocument();
    expect(screen.queryByRole('checkbox', { name: /Under \$50/ })).not.toBeInTheDocument();
    expect(calls('/catalog/suggest')).toHaveLength(0);
  });

  it('updates the request when facets are toggled, paged and cleared', async () => {
    const { sent } = setup();
    await searchFor('sofa');
    const last = () => sent('/catalog/search').at(-1);
    fireEvent.click(await screen.findByRole('checkbox', { name: 'Sofas 20' }));
    expect(last().filters).toEqual({ category: ['Sofas'] });
    fireEvent.click(await screen.findByRole('checkbox', { name: 'Beds 10' }));
    expect(last().filters).toEqual({ category: ['Sofas', 'Beds'] });
    fireEvent.click(await screen.findByRole('checkbox', { name: '$500 to $1000 12' }));
    expect(last().filters).toEqual({ category: ['Sofas', 'Beds'], price: { gte: 500, lt: 1000 } });
    const next = await screen.findByRole('button', { name: 'Next page' });
    await vi.waitFor(() => expect(next).toBeEnabled());
    fireEvent.click(next);
    expect(last()).toMatchObject({ page: 2, filters: { category: ['Sofas', 'Beds'] } });
    fireEvent.click(screen.getByRole('checkbox', { name: 'Sofas 20' }));
    expect(last()).toMatchObject({ page: 1, filters: { category: ['Beds'] } });
    fireEvent.click(screen.getByRole('button', { name: 'Clear filters' }));
    expect(last().filters).toEqual({});
  });

  it('keeps a filter on, and listed once, when its label changes spelling', async () => {
    const respelled = found({ facets: { category: { type: 'values', values: [{ value: 'SOFAS', count: 7 }] } } });
    const search = vi.fn().mockReturnValueOnce(json(found())).mockImplementation(() => json(respelled));
    const { sent } = setup({ search });
    await searchFor('sofa');
    fireEvent.click(await screen.findByRole('checkbox', { name: 'Sofas 20' }));
    const box = await screen.findByRole('checkbox', { name: 'SOFAS 7' });
    expect(box).toBeChecked();
    expect(screen.queryByRole('checkbox', { name: /^Sofas/ })).not.toBeInTheDocument();
    fireEvent.click(box);
    expect(sent('/catalog/search').at(-1).filters).toEqual({});
  });

  it('offers no page past the deepest result the API returns', async () => {
    setup({ search: () => json(found({ total_matches: 2240 })) });
    await searchFor('sofa');
    expect(await screen.findByText('2,240 products')).toBeInTheDocument();
    expect(screen.getByText('Page 1 of 83')).toBeInTheDocument();
  });

  it('opens and closes the filters on a phone, and counts the ones that are on', async () => {
    setup();
    await searchFor('sofa');
    const toggle = await screen.findByRole('button', { name: 'Show filters' });
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    fireEvent.click(await screen.findByRole('checkbox', { name: 'Sofas 20' }));
    expect(await screen.findByRole('button', { name: 'Hide filters (1 on)' })).toBeInTheDocument();
  });

  it('suggests as the shopper types and searches the chosen suggestion', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const { calls, sent } = setup();
    fireEvent.change(await box(), { target: { value: 'so' } });
    await act(async () => { await vi.advanceTimersByTimeAsync(250); });
    const list = screen.getByRole('listbox', { name: 'Suggestions' });
    expect(calls('/catalog/suggest')[0][1]!.headers).toMatchObject({ 'x-api-key': KEY });
    fireEvent.keyDown(await box(), { key: 'ArrowDown' });
    expect(await box()).toHaveAttribute('aria-activedescendant', within(list).getByRole('option', { name: 'sofa' }).id);
    fireEvent.keyDown(await box(), { key: 'Enter' });
    expect(await box()).toHaveValue('sofa');
    expect(sent('/catalog/search')[0].query).toBe('sofa');
    expect(screen.queryByRole('listbox')).not.toBeInTheDocument();
  });

  it('asks for no suggestions after a suggested search is picked or the box is left', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const { calls } = setup();
    fireEvent.change(await box(), { target: { value: 'so' } });
    fireEvent.blur(await box());
    fireEvent.click(screen.getByRole('button', { name: 'vase' }));
    await act(async () => { await vi.advanceTimersByTimeAsync(600); });
    expect(calls('/catalog/suggest')).toHaveLength(0);
    expect(screen.queryByRole('listbox')).not.toBeInTheDocument();
  });

  it('says when nothing matched, and offers to clear filters and other searches', async () => {
    const search = vi.fn()
      .mockReturnValueOnce(json(found()))
      .mockReturnValueOnce(json(found({ results: [], total_matches: 0 })))
      .mockReturnValue(json(found()));
    const { sent } = setup({ search });
    await searchFor('sofa');
    fireEvent.click(await screen.findByRole('checkbox', { name: 'Beds 10' }));
    expect(await screen.findByText('No products matched.')).toBeInTheDocument();
    expect(screen.getByRole('group', { name: 'Suggested searches' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Clear all filters' }));
    expect(await screen.findByRole('button', { name: 'Cove grey linen sofa' })).toBeInTheDocument();
    expect(sent('/catalog/search').at(-1).filters).toEqual({});
  });

  it('shows an error with a retry that repeats the search', async () => {
    const search = vi.fn().mockReturnValueOnce(json({ detail: 'down' }, 503)).mockReturnValue(json(found()));
    const { sent } = setup({ search });
    await searchFor('sofa');
    expect(await screen.findByRole('alert')).toHaveTextContent('Search is unavailable');
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(await screen.findByRole('button', { name: 'Cove grey linen sofa' })).toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(sent('/catalog/search')).toHaveLength(2);
  });

  it.each([[429, 'Too many requests'], [403, "The store's key was refused"]])('explains a %i', async (status, message) => {
    setup({ search: () => json({ detail: 'no' }, status) });
    await searchFor('sofa');
    expect(await screen.findByRole('alert')).toHaveTextContent(message);
  });
});

describe('storefront click events', () => {
  it('sends one UBI click when a result is opened, and none when it is closed', async () => {
    const { calls, sent } = setup();
    await searchFor('sofa');
    const title = await screen.findByRole('button', { name: 'Cove grey linen sofa' });
    fireEvent.click(title);
    expect(title).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByText('Deep seats.')).toBeInTheDocument();
    fireEvent.click(title);
    expect(calls('/catalog/events')).toHaveLength(1);
    expect(calls('/catalog/events')[0][1]!.headers).toMatchObject({ 'x-api-key': KEY });
    const [{ events }] = sent('/catalog/events');
    expect(events).toEqual([{ action_name: 'click', query_id: 'q-1', timestamp: expect.stringMatching(/Z$/), event_attributes: { object: { object_id: 'HG-1' } } }]);
  });

  it.each([
    ['cannot be sent', () => Promise.reject(new TypeError('offline'))],
    ['is refused', () => json({ detail: 'no' }, 429)],
  ])('shows no error when the event %s', async (_name, events) => {
    const { calls } = setup({ events });
    await searchFor('sofa');
    const title = await screen.findByRole('button', { name: 'Cove grey linen sofa' });
    await act(async () => { fireEvent.click(title); });
    expect(calls('/catalog/events')).toHaveLength(1);
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(screen.getByText('Deep seats.')).toBeInTheDocument();
  });
});
