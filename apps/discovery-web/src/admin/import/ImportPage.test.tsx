import { cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { renderConsole, sentBodies, type Handler } from '../testing';
import * as report from './report';

afterEach(() => { cleanup(); vi.restoreAllMocks(); });

const PUT = '/v1/catalog/products';
const accept = (vectors = false, failed: string[] = []): Handler => (body) => {
  const count = (body as { products: unknown[] }).products.length;
  return { body: { received: count, accepted: count - failed.length, failed, vectors } };
};
const csv = 'sku,title,price,brand\nA1,Sofa,10,Acme\nA2,,20,Acme\nA3,Table,30,Zed\n';

async function choose(content: string | Uint8Array<ArrayBuffer>, name = 'products.csv') {
  const input = await screen.findByLabelText('CSV or JSON file');
  fireEvent.change(input, { target: { files: [new File([content], name)] } });
}
async function toCheck(content: string = csv) {
  await choose(content);
  fireEvent.click(await screen.findByRole('button', { name: 'Check rows' }));
  await screen.findByRole('heading', { name: 'Check the rows' });
}
const counts = (label: string) => screen.getByText(label, { selector: 'dt' }).nextElementSibling;
const open = (put: Handler = accept()) => renderConsole('/admin/import', { [`PUT ${PUT}`]: put });
const manyRows = (n: number) => `sku,title\n${Array.from({ length: n }, (_, i) => `p${i},t`).join('\n')}`;

describe('Import products', () => {
  it('is in the navigation and says what it is for', async () => {
    open();
    expect(await screen.findByRole('link', { name: 'Import products' })).toHaveAttribute('href', '/admin/import');
    expect(screen.getByText(/up to 50,000 products/)).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'use the API' })).toHaveAttribute('href', expect.stringContaining('CATALOG_API.md'));
  });

  it('matches columns, checks, imports and lists rejected rows', async () => {
    const download = vi.spyOn(report, 'downloadCsv').mockImplementation(() => {});
    const { fetchFn } = open(accept(false, ['A3']));
    await choose(csv);
    const heading = await screen.findByRole('heading', { name: 'Match columns' });
    await waitFor(() => expect(heading).toHaveFocus());
    expect(screen.getByLabelText('Use column sku as')).toHaveValue('product_id');
    expect(screen.getByLabelText('Attribute key for price')).toHaveValue('price');
    expect(screen.getByLabelText('Type for price')).toHaveValue('number');
    expect(screen.getByLabelText(/Also add as a filter attribute \(brand_name\)/)).toBeChecked();
    expect(screen.getByLabelText('Locale for all products')).toHaveValue('us');
    expect(screen.getByText(/changing it later takes a full catalogue sync/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Check rows' }));
    await screen.findByRole('heading', { name: 'Check the rows' });
    expect(counts('Total rows')).toHaveTextContent('3');
    expect(counts('Ready')).toHaveTextContent('2');
    expect(counts('With problems')).toHaveTextContent('1');
    expect(screen.getByRole('table', { name: /first 2 products/ })).toBeInTheDocument();
    expect(screen.getByText('title is empty')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Import 2 products' }));
    await screen.findByRole('heading', { name: 'Import finished' });
    expect(counts('Imported')).toHaveTextContent('1');
    expect(counts('Rejected')).toHaveTextContent('2');
    expect(counts('Not sent')).toHaveTextContent('0');
    expect(screen.getByText(/the index refused this product/)).toBeInTheDocument();
    expect(sentBodies(fetchFn, 'PUT', PUT)).toEqual([{ products: [
      { product_id: 'A1', locale: 'us', title: 'Sofa', brand: 'Acme', attributes: { price: 10, brand_name: 'Acme' } },
      { product_id: 'A3', locale: 'us', title: 'Table', brand: 'Zed', attributes: { price: 30, brand_name: 'Zed' } },
    ] }]);
    fireEvent.click(screen.getByRole('button', { name: 'Download rejected rows' }));
    expect(download.mock.calls[0][1]).toContain('"3","A2","title is empty"');
    expect(screen.getByRole('link', { name: 'Preview a search' })).toHaveAttribute('href', '/admin/rules/preview');
    fireEvent.click(screen.getByRole('button', { name: 'Import another file' }));
    expect(await screen.findByLabelText('CSV or JSON file')).toBeInTheDocument();
  });

  it('says when a few values keep a column from being a number', async () => {
    open();
    await choose('sku,title,price\nA1,Sofa,10\nA2,Desk,20\nA3,Lamp,call us\n');
    expect(await screen.findByLabelText('Type for price')).toHaveValue('text');
    expect(screen.getByText(/2 of 3 values are numbers/)).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('Type for price'), { target: { value: 'number' } });
    expect(screen.queryByText(/values are numbers/)).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Check rows' }));
    expect(await screen.findByText('price: not a plain number')).toBeInTheDocument();
  });

  it('blocks two columns with the same field', async () => {
    open();
    await choose(csv);
    fireEvent.change(await screen.findByLabelText('Use column price as'), { target: { value: 'title' } });
    fireEvent.click(screen.getByRole('button', { name: 'Check rows' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Only one column can be title');
  });

  it.each([
    ['a binary file', new Uint8Array([80, 75, 3, 4, 0, 0]), /binary file/],
    ['an unclosed quote', 'sku,title\n1,"open', /never closed/],
  ])('explains %s', async (_, content, message) => {
    const { fetchFn } = open();
    await choose(content);
    expect(await screen.findByRole('alert')).toHaveTextContent(message);
    expect(screen.getByLabelText('CSV or JSON file')).toBeInTheDocument();
    expect(sentBodies(fetchFn, 'PUT', PUT)).toEqual([]);
  });

  it('cancels after the current batch, warns on leaving meanwhile, and sends the rest on request', async () => {
    let release: (() => void) | undefined;
    const fetchPut = accept();
    const { fetchFn } = open(fetchPut);
    const original = fetchFn.getMockImplementation()!;
    let held = false;
    fetchFn.mockImplementation(async (input, init) => {
      if (init?.method === 'PUT' && !held) { held = true; await new Promise<void>((resolve) => { release = resolve; }); }
      return original(input, init);
    });
    await toCheck(manyRows(60));
    fireEvent.click(screen.getByRole('button', { name: 'Import 60 products' }));
    await waitFor(() => expect(release).toBeDefined());
    expect(screen.getByRole('progressbar', { name: 'Import progress' })).toHaveAttribute('max', '60');
    const leave = new Event('beforeunload', { cancelable: true });
    window.dispatchEvent(leave);
    expect(leave.defaultPrevented).toBe(true);
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(screen.getByText('Stopping after the current batch.')).toBeInTheDocument();
    release!();
    await screen.findByRole('heading', { name: 'Import stopped' });
    expect(screen.getByText(/Products already sent stay loaded/)).toBeInTheDocument();
    expect(counts('Imported')).toHaveTextContent('50');
    expect(counts('Not sent')).toHaveTextContent('10');
    const after = new Event('beforeunload', { cancelable: true });
    window.dispatchEvent(after);
    expect(after.defaultPrevented).toBe(false);
    fireEvent.click(screen.getByRole('button', { name: 'Try the remaining rows again' }));
    await screen.findByRole('heading', { name: 'Import finished' });
    expect(counts('Imported')).toHaveTextContent('60');
    expect(sentBodies(fetchFn, 'PUT', PUT).map((body) => (body as { products: unknown[] }).products.length)).toEqual([50, 10]);
  });

  it('shows the quota message and offers no retry', async () => {
    open({ status: 409, body: { detail: "This load would take the account past the free plan's limit of 1 products.", code: 'quota_exceeded', limit: 1 } });
    await toCheck();
    fireEvent.click(screen.getByRole('button', { name: 'Import 2 products' }));
    expect(await screen.findByRole('alert')).toHaveTextContent("free plan's limit of 1 products");
    expect(screen.queryByRole('button', { name: 'Try the remaining rows again' })).not.toBeInTheDocument();
  });

  it('stops sending when the person signs out', async () => {
    let release: (() => void) | undefined;
    const { fetchFn } = open();
    const original = fetchFn.getMockImplementation()!;
    fetchFn.mockImplementation(async (input, init) => {
      if (init?.method === 'PUT') await new Promise<void>((resolve) => { release = resolve; });
      return original(input, init);
    });
    await toCheck(manyRows(60));
    fireEvent.click(screen.getByRole('button', { name: 'Import 60 products' }));
    await waitFor(() => expect(release).toBeDefined());
    fireEvent.click(screen.getByRole('button', { name: 'Sign out' }));
    release!();
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(sentBodies(fetchFn, 'PUT', PUT)).toHaveLength(1);
  });

  it('gives every control a name', async () => {
    const { container } = open();
    await choose(csv);
    await screen.findByRole('heading', { name: 'Match columns' });
    for (const element of Array.from(container.querySelectorAll<HTMLInputElement>('input, select'))) {
      expect(element.getAttribute('aria-label') || element.labels?.length, element.outerHTML).toBeTruthy();
    }
    expect(within(screen.getByRole('table', { name: 'Columns in the file' })).getAllByRole('row')).toHaveLength(5);
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1);
    expect(container.querySelector('main [style]')).toBeNull();
  });
});

describe('Import products: searched or filter only', () => {
  const file = 'sku,title,category,supplier,price\nA1,Sofa,Sofas,Nordic,10\n';
  const openWith = (settings: Handler) => renderConsole('/admin/import', {
    [`PUT ${PUT}`]: accept(), 'GET /v1/account/searchable-attributes': settings,
  });
  const cell = (column: string) => screen.getByLabelText(`Attribute key for ${column}`).closest('td') as HTMLElement;
  const settings = (mode: string, keys: string[]) => ({ body: { mode, keys, default_keys: ['category'] } });

  it('notes each text column by the default list, following the key as it is edited', async () => {
    openWith(settings('default', []));
    await choose(file);
    expect(await within(await screen.findByRole('table')).findByText('Searched by default')).toBeInTheDocument();
    expect(cell('category')).toHaveTextContent('Searched by default');
    expect(cell('supplier')).toHaveTextContent('Filter only');
    expect(cell('price')).not.toHaveTextContent(/Searched|Filter only/);
    fireEvent.change(screen.getByLabelText('Attribute key for supplier'), { target: { value: 'category_2' } });
    fireEvent.change(screen.getByLabelText('Attribute key for category'), { target: { value: 'kind' } });
    expect(cell('category')).toHaveTextContent('Filter only');
  });

  it('uses the account’s own list when there is one', async () => {
    openWith(settings('custom', ['supplier']));
    await choose(file);
    await screen.findByText('Searched');
    expect(cell('supplier')).toHaveTextContent('Searched');
    expect(cell('category')).toHaveTextContent('Filter only');
  });

  it('shows no note and still imports when the list cannot be read', async () => {
    const { fetchFn } = openWith({ status: 503, body: { detail: 'down' } });
    await toCheck(file);
    fireEvent.click(screen.getByRole('button', { name: 'Back to columns' }));
    expect(screen.queryByText(/Searched|Filter only/)).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Check rows' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Import 1 product' }));
    await screen.findByRole('heading', { name: 'Import finished' });
    expect(sentBodies(fetchFn, 'PUT', PUT)).toHaveLength(1);
  });
});
