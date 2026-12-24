import { describe, expect, it } from 'vitest';
import { MAX_FILE_BYTES, MAX_PRODUCTS, detectDelimiter, parseFile } from './parse';

const bytes = (text: string) => new TextEncoder().encode(text);
const parse = (text: string, name = 'p.csv') => parseFile(bytes(text), name);
const names = (file: ReturnType<typeof parse>) => file.columns.map((column) => column.name);
const cells = (file: ReturnType<typeof parse>) => file.rows.map((row) => row.cells);

describe('CSV', () => {
  it('reads quotes, doubled quotes, delimiters and newlines inside quotes', () => {
    const file = parse('id,title,note\r\n1,"A, ""big"" sofa","line one\r\nline two"\r\n2,3" nail,"abc"def\r\n');
    expect(cells(file)).toEqual([['1', 'A, "big" sofa', 'line one\r\nline two'], ['2', '3" nail', 'abcdef']]);
    expect(file.rows.map((row) => row.row)).toEqual([2, 3]);
  });

  it.each([['LF', '\n'], ['CRLF', '\r\n'], ['CR', '\r']])('accepts %s line endings', (_, end) => {
    expect(cells(parse(['id,title', '1,a', '2,b', ''].join(end)))).toEqual([['1', 'a'], ['2', 'b']]);
  });

  it('skips blank lines but numbers rows as a spreadsheet does', () => {
    const file = parse('id,title\n\n1,a\n,\n   \n2,b');
    expect(file.rows.map((row) => row.row)).toEqual([3, 6]);
  });

  it('detects comma, semicolon and tab, ignoring delimiters inside quotes', () => {
    expect(detectDelimiter('a,b\n')).toBe(',');
    expect(detectDelimiter('"x,y,z";b;c\n')).toBe(';');
    expect(detectDelimiter('a\tb\tc\n')).toBe('\t');
    expect(detectDelimiter('a,b\tc\n', 'p.tsv')).toBe('\t');
    expect(cells(parse('id;title\n1;a, b'))).toEqual([['1', 'a, b']]);
    expect(cells(parse('id\ttitle\n1\ta', 'p.txt'))).toEqual([['1', 'a']]);
  });

  it('pads short rows, ignores empty extra cells and reports extra text', () => {
    const file = parse('id,title,brand\n1,a\n2,b,c,,\n3,c,d,e');
    expect(cells(file)).toEqual([['1', 'a'], ['2', 'b', 'c'], ['3', 'c', 'd']]);
    expect(file.rows.map((row) => row.problem)).toEqual([null, null, 'has 4 cells but the header has 3']);
  });

  it('renames empty and repeated headers without losing data', () => {
    const file = parse('id,,id,__proto__,constructor\n1,2,3,4,5');
    expect(names(file)).toEqual(['id', 'Column 2', 'id (2)', '__proto__', 'constructor']);
    expect(cells(file)).toEqual([['1', '2', '3', '4', '5']]);
    expect(file.notes.join()).toMatch(/new names/);
  });

  it('refuses an unclosed quote', () => {
    expect(() => parse('id,title\n1,"open\n2,b')).toThrow('Row 2 has a quote that is never closed');
  });

  it('refuses empty, header-only and binary files', () => {
    expect(() => parse('')).toThrow('The file is empty.');
    expect(() => parse('id,title\n')).toThrow('The file has no products.');
    expect(() => parse('PK\u0003\u0004\u0000\u0000')).toThrow(/binary file/);
  });

  it('keeps a CSV whose header starts with a bracket', () => {
    expect(names(parse('[id],title\n1,a'))).toEqual(['[id]', 'title']);
  });
});

describe('text decoding', () => {
  it('removes a UTF-8 BOM', () => {
    expect(names(parse('\uFEFFid,title\n1,a'))).toEqual(['id', 'title']);
  });

  it.each([['little', 0xff, 0xfe], ['big', 0xfe, 0xff]])('reads UTF-16 %s-endian', (order, first, second) => {
    const text = 'id,title\n1,Café €';
    const data = [first, second];
    for (const unit of [...text].map((char) => char.charCodeAt(0))) {
      data.push(...(order === 'little' ? [unit & 0xff, unit >> 8] : [unit >> 8, unit & 0xff]));
    }
    expect(cells(parseFile(new Uint8Array(data), 'p.csv'))).toEqual([['1', 'Café €']]);
  });

  it('falls back to Windows-1252 and says so', () => {
    const file = parseFile(new Uint8Array([...bytes('id,title\n1,Caf'), 0xe9, 0x20, 0x80]), 'p.csv');
    expect(cells(file)).toEqual([['1', 'Café €']]);
    expect(file.notes.join()).toMatch(/Windows-1252/);
  });
});

describe('JSON', () => {
  const record = { product_id: 'a', title: 'A', attributes: { price: 1, tags: ['x'] } };

  it.each([
    ['an array', JSON.stringify([record])],
    ['a products object', JSON.stringify({ products: [record] })],
    ['one object per line', `${JSON.stringify(record)}\n\n`],
  ])('reads %s and flattens attributes', (_, text) => {
    const file = parse(text, 'p.json');
    expect(file.columns).toEqual([
      { name: 'product_id', typed: false }, { name: 'title', typed: false },
      { name: 'attributes.price', typed: true }, { name: 'attributes.tags', typed: true },
    ]);
    expect(cells(file)[0]).toEqual(['a', 'A', 1, ['x']]);
  });

  it('decides by content, whatever the name', () => {
    expect(parse('[{"id":1}]', 'p.csv').format).toBe('json');
    expect(parse('{"id":1}\n{"id":2}', 'p.txt').format).toBe('jsonl');
  });

  it('numbers lines and reports rows that are not objects', () => {
    expect(parse('{"id":1}\n\n{"id":2}', 'p.ndjson').rows.map((row) => row.row)).toEqual([1, 3]);
    expect(parse('[{"id":1}, 5]', 'p.json').rows[1]).toMatchObject({ row: 2, problem: 'is not an object' });
  });

  it('treats __proto__ and constructor as ordinary columns', () => {
    const file = parse('[{"__proto__":"a","constructor":"b","attributes":{"__proto__":"c"}},{"id":"2"}]', 'p.json');
    expect(names(file)).toEqual(['__proto__', 'constructor', 'attributes.__proto__', 'id']);
    expect(file.rows[0].cells).toEqual(['a', 'b', 'c']);
    expect(file.rows[1].cells[0]).toBeUndefined();
    expect(({} as { a?: string }).a).toBeUndefined();
  });

  it('explains invalid JSON', () => {
    expect(() => parse('[{"id":1},', 'p.json')).toThrow(/not valid JSON/);
    expect(() => parse('{"id":1}\nnope', 'p.jsonl')).toThrow('Line 2 is not valid JSON.');
  });
});

describe('caps', () => {
  it('accepts 50,000 products and refuses one more', () => {
    const csv = (n: number) => `id\n${'x\n'.repeat(n)}`;
    expect(parse(csv(MAX_PRODUCTS)).rows).toHaveLength(MAX_PRODUCTS);
    expect(() => parse(csv(MAX_PRODUCTS + 1))).toThrow(/more than 50,000/);
    expect(() => parse(`[${Array(MAX_PRODUCTS + 1).fill('{}').join()}]`, 'p.json')).toThrow(/more than 50,000/);
  });

  it('refuses a file over 50 MB', () => {
    expect(() => parseFile(new Uint8Array(MAX_FILE_BYTES + 1), 'p.csv')).toThrow(/larger than 50 MB/);
  });
});
