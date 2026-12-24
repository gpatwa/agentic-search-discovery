import { describe, expect, it } from 'vitest';
import { guessChoices, inferType, mappingProblems, mostlyNumbers, parseNumber, slugKey, type ColumnChoice } from './mapping';
import { parseFile } from './parse';

const file = (text: string, name = 'p.csv') => parseFile(new TextEncoder().encode(text), name);
const guess = (header: string) => guessChoices(file(`${header}\n${header.split(',').map(() => 'x').join()}`)).map((choice) => choice.target);
const infer = (...values: unknown[]) => inferType(values, false);

describe('header guesses', () => {
  it('ignores case and punctuation', () => {
    expect(guess('SKU,Product Name,Vendor,Colour,Body (HTML),Lang,Bullet Points')).toEqual(
      ['product_id', 'title', 'brand', 'color', 'description', 'locale', 'bullets']);
    expect(guess('Product_ID,Product-Title,Manufacturer')).toEqual(['product_id', 'title', 'brand']);
    expect(guess('Item Number,name')).toEqual(['product_id', 'title']);
  });

  it('prefers the better name and leaves the other as an attribute', () => {
    expect(guess('Handle,SKU,Title')).toEqual(['attribute', 'product_id', 'title']);
  });

  it('skips empty and unnamed columns', () => {
    expect(guessChoices(file('id,title,empty,\n1,a,,z')).map((choice) => choice.target)).toEqual(['product_id', 'title', 'skip', 'skip']);
  });

  it('keeps the key and JSON types of our own API shape', () => {
    const choices = guessChoices(file('[{"product_id":"1","title":"a","attributes":{"code":"12","stock":3,"ok":true,"sizes":["L"]}}]', 'p.json'));
    expect(choices.slice(2).map((choice) => [choice.key, choice.type])).toEqual(
      [['code', 'text'], ['stock', 'number'], ['ok', 'boolean'], ['sizes', 'list']]);
  });

  it('slugifies headers to the key pattern', () => {
    expect(slugKey('Price (GBP)')).toBe('price_gbp');
    expect(slugKey('Matière')).toBe('matiere');
    expect(slugKey('3D model')).toBe('f_3d_model');
    expect(slugKey('__proto__')).toBe('proto');
    expect(slugKey('a'.repeat(60))).toHaveLength(40);
    expect(slugKey('价格')).toBe('');
  });
});

describe('type inference', () => {
  it('needs every value to be a number', () => {
    expect(infer('1', '1,234.56', '', '-2.5', '0', '0.5').type).toBe('number');
    expect(infer(...Array(100).fill('1'), 'n/a').type).toBe('text');
  });

  it('keeps leading zeros, European numbers and over-long codes as text', () => {
    expect(infer('1', '00123').type).toBe('text');
    expect(infer('1.234,56').type).toBe('text');
    expect(infer('12345678901234567890').type).toBe('text');
    expect(parseNumber('1,23')).toBeNull();
    expect(parseNumber('1e5')).toBeNull();
  });

  it('offers yes/no only for words, not 0 and 1', () => {
    expect(infer('Yes', 'no', 'TRUE', 'false').type).toBe('boolean');
    expect(infer('0', '1').type).toBe('number');
    expect(infer('yes', 'maybe').type).toBe('text');
  });

  it('offers number with a single currency symbol', () => {
    expect(infer('$1', '$1,200.50', '-$3')).toEqual({ type: 'number', currency: '$' });
    expect(infer('12 €', '€3')).toEqual({ type: 'number', currency: '€' });
    expect(infer('$1', '£2')).toEqual({ type: 'text', currency: null });
    expect(infer('$1', '2')).toEqual({ type: 'text', currency: null });
  });

  it('finds lists and empty columns', () => {
    expect(infer('a|b', 'c').type).toBe('list');
    expect(infer(['a'], 'b').type).toBe('list');
    expect(infer('', '  ').type).toBe('text');
  });
});

describe('mapping problems', () => {
  const parsed = file('id,title,brand,extra\n1,a,b,c');
  const choices = () => guessChoices(parsed);
  const change = (index: number, next: Partial<ColumnChoice>) => choices().map((choice, i) => (i === index ? { ...choice, ...next } : choice));

  it('accepts the guesses', () => expect(mappingProblems(parsed, choices(), 'us')).toEqual([]));

  it('refuses two columns for one field and a missing required field', () => {
    const problems = mappingProblems(parsed, change(3, { target: 'title' }), 'us');
    expect(problems.join()).toMatch('Only one column can be title');
    expect(mappingProblems(parsed, change(0, { target: 'skip' }), 'us').join()).toMatch('holds product_id');
  });

  it('checks the locale for all products', () => {
    for (const locale of ['', 'a', 'x'.repeat(17)]) expect(mappingProblems(parsed, choices(), locale)).toHaveLength(1);
    for (const locale of ['us', 'x'.repeat(16)]) expect(mappingProblems(parsed, choices(), locale)).toEqual([]);
  });

  it('refuses empty, invalid and duplicate keys', () => {
    for (const key of ['', 'Price', '1a', '__proto__', 'a'.repeat(41)]) {
      expect(mappingProblems(parsed, change(3, { key }), 'us').join()).toMatch('needs a key');
    }
    const twice = change(3, { key: 'same' }).map((choice, i) => (i === 2 ? { ...choice, target: 'attribute' as const, key: 'same' } : choice));
    expect(mappingProblems(parsed, twice, 'us').join()).toMatch('both use the key same');
  });

  it('counts brand_name towards the 50 attributes', () => {
    const header = ['id', 'title', 'brand', ...Array.from({ length: 50 }, (_, i) => `a${i}`)];
    const wide = file(`${header.join()}\n${header.map(() => 'x').join()}`);
    expect(mappingProblems(wide, guessChoices(wide), 'us').join()).toMatch('at most 50 filter attributes; 51');
    const fewer = guessChoices(wide).map((choice, i) => (i === 2 ? { ...choice, alsoFilter: false } : choice));
    expect(mappingProblems(wide, fewer, 'us')).toEqual([]);
  });
});

describe('columns that cannot be filter attributes', () => {
  it('skips long texts and nested objects by default, and keeps the rest', () => {
    const long = 'x'.repeat(256);
    const parsed = parseFile(new TextEncoder().encode(JSON.stringify([
      { id: 'a', title: 't', care: 'short', size: { w: 1 }, tag: 'x'.repeat(255) },
      { id: 'b', title: 't', care: long, tag: 'y' },
    ])), 'a.json');
    expect(guessChoices(parsed).map((choice) => choice.target)).toEqual(['product_id', 'title', 'skip', 'skip', 'attribute']);
  });
});

describe('mostlyNumbers', () => {
  const of = (...prices: unknown[]) =>
    mostlyNumbers(parseFile(new TextEncoder().encode(JSON.stringify(prices.map((price) => ({ price })))), 'a.json'), 0);

  it('reports a column that a few values keep from being numbers', () => {
    expect(of('1', 2, '1,300.50', 'call us', '', null)).toEqual({ numbers: 3, total: 4 });
  });

  it('is silent when all values are numbers, or half or fewer are', () => {
    expect(of('1', '2')).toBeNull();
    expect(of('1', 'x')).toBeNull();
    expect(of('', 'x')).toBeNull();
  });
});
