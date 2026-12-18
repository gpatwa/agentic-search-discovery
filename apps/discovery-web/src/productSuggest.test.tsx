import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ProductSearchResponse, SuggestResponse } from './api/client';
import { ProductSearch } from './productSearch';

const found = (): ProductSearchResponse => ({ schema_version: 'product-search-v1', results: [{ product_id: 'P1', title: 'Result one', brand: 'Acme', color: 'red', snippet: '', rank: 1, score: 1 }], total_matches: 1, page: 1, page_size: 10, match: 'all', error: null });
const reply = (over: Partial<SuggestResponse> = {}): SuggestResponse => ({
  query: 'sh',
  suggestions: [{ text: 'shoes', kind: 'query' }, { text: 'Shoeco', kind: 'brand' }, { text: 'Shoes & boots', kind: 'category' }],
  products: [{ product_id: 'P9', title: 'Trail shoe 9', brand: 'Acme' }],
  ...over,
});
const box = () => screen.getByRole('combobox', { name: 'Search products' });
const list = () => screen.getByRole('listbox', { name: 'Suggestions' });
const optionsNow = () => within(list()).getAllByRole('option');
const type = (value: string) => fireEvent.change(box(), { target: { value } });
const settle = (ms = 150) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
const setup = (suggest = vi.fn().mockResolvedValue(reply())) => {
  const client = { searchProducts: vi.fn().mockResolvedValue(found()), suggestProducts: suggest };
  render(<ProductSearch client={client} />);
  return client;
};

beforeEach(() => { vi.useFakeTimers(); });
afterEach(() => { cleanup(); vi.useRealTimers(); });

describe('product type-ahead', () => {
  it('debounces to one call after rapid typing and ignores under 2 characters', async () => {
    const client = setup();
    type('s'); await settle(500);
    expect(client.suggestProducts).not.toHaveBeenCalled();
    type('sh'); await settle(100); type('sho'); await settle(100); type('shoe');
    expect(client.suggestProducts).not.toHaveBeenCalled();
    await settle();
    expect(client.suggestProducts).toHaveBeenCalledTimes(1);
    expect(client.suggestProducts.mock.calls[0][0]).toEqual({ query: 'shoe' });
    expect(client.suggestProducts.mock.calls[0][1]).toBeInstanceOf(AbortSignal);
  });

  it('passes the selected locale', async () => {
    const client = setup();
    fireEvent.change(screen.getByRole('combobox', { name: 'Product locale' }), { target: { value: 'es' } });
    type('sh'); await settle();
    expect(client.suggestProducts.mock.calls[0][0]).toEqual({ query: 'sh', locale: 'es' });
  });

  it('exposes combobox and listbox semantics with suggestions and products', async () => {
    setup();
    expect(box()).toHaveAttribute('aria-autocomplete', 'list');
    expect(box()).toHaveAttribute('aria-expanded', 'false');
    type('sh'); await settle();
    const list = screen.getByRole('listbox', { name: 'Suggestions' });
    expect(box()).toHaveAttribute('aria-expanded', 'true');
    expect(box()).toHaveAttribute('aria-controls', list.id);
    const options = optionsNow();
    expect(options.map((o) => o.textContent)).toEqual(['shoes', 'Shoecobrand', 'Shoes & bootscategory', 'Trail shoe 9Acme']);
    expect(options.every((o) => o.getAttribute('aria-selected') === 'false')).toBe(true);
    expect(box()).not.toHaveAttribute('aria-activedescendant');
    expect(screen.getByText('4 suggestions available')).toBeInTheDocument();
  });

  it('moves with the arrow keys, wrapping, and Enter selects and searches', async () => {
    const client = setup();
    type('sh'); await settle();
    fireEvent.keyDown(box(), { key: 'ArrowDown' });
    const options = optionsNow();
    expect(box()).toHaveAttribute('aria-activedescendant', options[0].id);
    expect(options[0]).toHaveAttribute('aria-selected', 'true');
    fireEvent.keyDown(box(), { key: 'ArrowUp' });
    expect(box()).toHaveAttribute('aria-activedescendant', options[3].id);
    fireEvent.keyDown(box(), { key: 'ArrowDown' });
    fireEvent.keyDown(box(), { key: 'ArrowDown' });
    expect(box()).toHaveAttribute('aria-activedescendant', options[1].id);
    fireEvent.keyDown(box(), { key: 'Enter' });
    await settle();
    expect(box()).toHaveValue('Shoeco');
    expect(client.searchProducts).toHaveBeenCalledWith({ query: 'Shoeco', page: 1, page_size: 10 });
    expect(screen.queryByRole('listbox')).not.toBeInTheDocument();
    expect(client.suggestProducts).toHaveBeenCalledTimes(1);
  });

  it('Enter without an active option submits the typed text', async () => {
    const client = setup();
    type('sh'); await settle();
    fireEvent.keyDown(box(), { key: 'Enter' });
    await settle();
    expect(client.searchProducts).toHaveBeenCalledWith({ query: 'sh', page: 1, page_size: 10 });
    expect(box()).toHaveAttribute('aria-expanded', 'false');
  });

  it('ArrowDown reopens a closed list; Escape closes it, then clears the input', async () => {
    setup();
    type('sh'); await settle();
    fireEvent.keyDown(box(), { key: 'Escape' });
    expect(box()).toHaveValue('sh');
    expect(box()).toHaveAttribute('aria-expanded', 'false');
    fireEvent.keyDown(box(), { key: 'ArrowDown' });
    expect(box()).toHaveAttribute('aria-expanded', 'true');
    fireEvent.keyDown(box(), { key: 'Escape' });
    fireEvent.keyDown(box(), { key: 'Escape' });
    expect(box()).toHaveValue('');
  });

  it('Tab and blur close the list', async () => {
    setup();
    type('sh'); await settle();
    fireEvent.keyDown(box(), { key: 'Tab' });
    expect(box()).toHaveAttribute('aria-expanded', 'false');
    fireEvent.keyDown(box(), { key: 'ArrowDown' });
    expect(box()).toHaveAttribute('aria-expanded', 'true');
    fireEvent.blur(box());
    expect(box()).toHaveAttribute('aria-expanded', 'false');
  });

  it('a click on a product option searches its title', async () => {
    const client = setup();
    type('sh'); await settle();
    const option = within(list()).getByRole('option', { name: /Trail shoe 9/ });
    expect(fireEvent.mouseDown(option)).toBe(false); // default prevented, so the input keeps focus
    fireEvent.click(option);
    await settle();
    expect(box()).toHaveValue('Trail shoe 9');
    expect(client.searchProducts).toHaveBeenCalledWith({ query: 'Trail shoe 9', page: 1, page_size: 10 });
    expect(screen.getByText('Result one')).toBeInTheDocument();
    expect(client.suggestProducts).toHaveBeenCalledTimes(1);
  });

  it('ignores a stale response when newer typing has happened', async () => {
    let releaseFirst: (value: SuggestResponse) => void = () => undefined;
    const suggest = vi.fn()
      .mockReturnValueOnce(new Promise<SuggestResponse>((resolve) => { releaseFirst = resolve; }))
      .mockResolvedValueOnce(reply({ suggestions: [{ text: 'newest', kind: 'query' }], products: [] }));
    setup(suggest);
    type('sh'); await settle();
    type('sho'); await settle();
    await act(async () => { releaseFirst(reply({ suggestions: [{ text: 'stale', kind: 'query' }], products: [] })); });
    expect(screen.queryByText('stale')).not.toBeInTheDocument();
    expect(within(list()).getByRole('option', { name: 'newest' })).toBeInTheDocument();
    expect(suggest.mock.calls[0][1].aborted).toBe(true);
  });

  it('shows nothing when suggestions fail, and search still works', async () => {
    const client = setup(vi.fn().mockRejectedValue(new Error('boom')));
    type('sh'); await settle();
    expect(screen.queryByRole('listbox')).not.toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    fireEvent.keyDown(box(), { key: 'Enter' });
    await settle();
    expect(client.searchProducts).toHaveBeenCalledWith({ query: 'sh', page: 1, page_size: 10 });
    expect(screen.getByText('Result one')).toBeInTheDocument();
  });

  it('works without a suggest function', async () => {
    const client = { searchProducts: vi.fn().mockResolvedValue(found()) };
    render(<ProductSearch client={client} />);
    type('shoes'); await settle();
    expect(box()).toHaveAttribute('aria-expanded', 'false');
  });
});
