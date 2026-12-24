import { describe, expect, it } from 'vitest';
import { guessChoices, type ColumnChoice } from './mapping';
import { parseFile } from './parse';
import { BODY_OVERHEAD, MAX_BODY_BYTES, checkRows, strip } from './validate';

const json = (records: unknown[]) => parseFile(new TextEncoder().encode(JSON.stringify(records)), 'p.json');
// Columns that would be skipped by default are kept as attributes here: a person can still choose that.
const keepAll = (choices: ColumnChoice[]) => choices.map((choice) => (choice.target === 'skip' ? { ...choice, target: 'attribute' as const } : choice));
const check = (records: unknown[], locale = 'us') => {
  const file = json(records);
  return checkRows(file, keepAll(guessChoices(file)), locale);
};
const base = { product_id: 'p1', title: 'A' };
const reason = (extra: object) => check([{ ...base, ...extra }]).problems[0]?.reason;

describe('limits', () => {
  it.each([
    ['product_id', 128], ['title', 500], ['description', 20000], ['bullets', 20000], ['brand', 255], ['color', 255],
  ])('allows %s at %i characters and not one more, counting code points', (field, max) => {
    expect(reason({ [field]: '😀'.repeat(max) })).toBeUndefined();
    expect(reason({ [field]: '😀'.repeat(max + 1) })).toMatch(`${field} is over`);
  });

  it('needs a product ID and a non-blank title', () => {
    expect(reason({ product_id: '' })).toBe('product_id is empty');
    expect(reason({ title: ' \u3000 ' })).toBe('title is empty');
  });

  it('checks the locale length, falling back to the one for all products only when no column has it', () => {
    expect(reason({ locale: 'x' })).toMatch('locale must be 2 to 16');
    expect(reason({ locale: 'x'.repeat(16) })).toBeUndefined();
    expect(reason({ locale: 'x'.repeat(17) })).toMatch('locale');
    expect(reason({ locale: '' })).toMatch('locale');
    expect(check([base], ' de ').items[0].product.locale).toBe('de');
  });

  it('checks attribute text after trimming', () => {
    expect(reason({ attributes: { a: ` ${'x'.repeat(255)} ` } })).toBeUndefined();
    expect(reason({ attributes: { a: 'x'.repeat(256) } })).toMatch('over 255');
    expect(check([{ ...base, attributes: { a: '   ', b: '', c: null, d: [], e: '  v  ' } }]).items[0].product.attributes).toEqual({ e: 'v' });
    expect(check([{ ...base, attributes: { a: '' } }]).items[0].product).not.toHaveProperty('attributes');
  });

  it('checks lists of 1 to 20 texts', () => {
    expect(reason({ attributes: { a: Array(20).fill('x') } })).toBeUndefined();
    expect(reason({ attributes: { a: Array(21).fill('x') } })).toMatch('at most 20');
    expect(reason({ attributes: { a: ['x'.repeat(256)] } })).toMatch('over 255');
    expect(check([{ ...base, attributes: { a: ['x', ' ', 'y '] } }]).items[0].product.attributes).toEqual({ a: ['x', 'y'] });
  });

  it('refuses numbers that are not finite or plain, and nested objects', () => {
    const file = json([{ ...base, price: '1' }, { product_id: 'p2', title: 'B', price: 'free' }]);
    const choices = guessChoices(file).map((choice): ColumnChoice => (choice.key === 'price' ? { ...choice, type: 'number' } : choice));
    expect(checkRows(file, choices, 'us').problems).toEqual([{ row: 2, productId: 'p2', reason: 'price: not a plain number' }]);
    const huge = parseFile(new TextEncoder().encode('[{"product_id":"a","title":"t","attributes":{"n":1e999}}]'), 'p.json');
    expect(checkRows(huge, guessChoices(huge), 'us').problems[0].reason).toMatch('not a plain number');
    expect(reason({ attributes: { a: { b: 1 } } })).toMatch('nested');
    expect(reason({ product_id: 2 ** 60 })).toMatch('too large');
  });

  it('refuses a single product over the request size', () => {
    const attributes = Object.fromEntries(Array.from({ length: 50 }, (_, i) => [`k${i}`, Array(20).fill('😀'.repeat(255))]));
    expect(reason({ attributes })).toMatch('too large to send');
    const fits = check([{ ...base, description: '漢'.repeat(20000) }]).items[0];
    expect(fits.bytes).toBe(new TextEncoder().encode(JSON.stringify(fits.product)).length);
    expect(fits.bytes + BODY_OVERHEAD).toBeLessThan(MAX_BODY_BYTES);
  });
});

describe('products as sent', () => {
  it('converts values, removes the currency symbol and adds brand_name and colour', () => {
    const file = parseFile(new TextEncoder().encode('sku,title,brand,colour,price,in stock,sizes,code,constructor\n7,A,Acme,Red,"$1,200.50",yes,S|M,007,c'), 'p.csv');
    const [item] = checkRows(file, guessChoices(file), 'us').items;
    expect(JSON.parse(JSON.stringify(item.product))).toEqual({
      product_id: '7', locale: 'us', title: 'A', brand: 'Acme', color: 'Red',
      attributes: { price: 1200.5, in_stock: true, sizes: ['S', 'M'], code: '007', constructor: 'c', brand_name: 'Acme', colour: 'Red' },
    });
  });

  it('does not add brand_name when a column already provides it', () => {
    const [item] = check([{ ...base, brand: 'Acme', attributes: { brand_name: 'Other' } }]).items;
    expect(item.product.attributes).toEqual({ brand_name: 'Other' });
  });

  it('sends the last row that passes for a repeated product ID', () => {
    const result = check([base, { ...base, title: 'B' }, { ...base, title: '' }]);
    expect(result.items.map((item) => [item.row, item.product.title])).toEqual([[2, 'B']]);
    expect(result.replaced).toEqual([{ row: 1, productId: 'p1', by: 2 }]);
    expect(result.problems).toEqual([{ row: 3, productId: 'p1', reason: 'title is empty' }]);
    expect(result.total).toBe(3);
  });

  it('strips as Python does', () => {
    expect(strip('\u001c\u0085 a b \u3000')).toBe('a b');
    expect(strip('\uFEFFa')).toBe('\uFEFFa');
  });
});
