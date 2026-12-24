// Reads a CSV or JSON file in the browser into columns and rows. Column names are only ever held in arrays and Maps,
// never used as object keys, so names such as "__proto__" are ordinary data.
import { drain, type Steps } from './chunk';

export const MAX_PRODUCTS = 50_000;
export const MAX_FILE_BYTES = 50 * 1024 * 1024;
export const MAX_COLUMNS = 500;
const YIELD_EVERY = 2000;

/** A problem with the file as a whole. The message is shown to the person. */
export class ImportFileError extends Error {}

/** ``typed`` columns come from a record's ``attributes`` object, so their JSON types are kept as they are. */
export type Column = { name: string; typed: boolean };
/** ``row`` is the number the person sees: spreadsheet row (header = 1), JSON array position, or JSONL line. */
export type Row = { row: number; cells: unknown[]; problem: string | null };
export type ParsedFile = { format: 'csv' | 'json' | 'jsonl'; columns: Column[]; rows: Row[]; notes: string[] };

const tooManyProducts = () => new ImportFileError(`The file holds more than ${MAX_PRODUCTS.toLocaleString('en-GB')} products. Split it, or use the API.`);
const tooManyColumns = () => new ImportFileError(`The file has more than ${MAX_COLUMNS} columns.`);
export const tooLargeMessage = 'The file is larger than 50 MB. Split it, or use the API.';

export const isPlainObject = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null && !Array.isArray(value);

export function decodeText(bytes: Uint8Array): { text: string; notes: string[] } {
  const notes: string[] = [];
  let text: string;
  if (bytes[0] === 0xff && bytes[1] === 0xfe) text = new TextDecoder('utf-16le').decode(bytes);
  else if (bytes[0] === 0xfe && bytes[1] === 0xff) text = new TextDecoder('utf-16be').decode(bytes);
  else {
    try {
      text = new TextDecoder('utf-8', { fatal: true }).decode(bytes);
    } catch {
      text = new TextDecoder('windows-1252').decode(bytes);
      notes.push('The file is not UTF-8, so it was read as Windows-1252. Check that accented letters and symbols look right.');
    }
  }
  if (text.charCodeAt(0) === 0xfeff) text = text.slice(1);
  if (text.includes('\u0000')) {
    throw new ImportFileError('This looks like a binary file, such as an Excel workbook. Save it as CSV or JSON and try again.');
  }
  return { text, notes };
}

/** The delimiter found most often outside quotes in the first non-blank line; a tab for .tsv files that have one. */
export function detectDelimiter(text: string, fileName = ''): ',' | ';' | '\t' {
  const counts = { ',': 0, ';': 0, '\t': 0 };
  let quoted = false;
  let content = false;
  for (let i = 0; i < text.length; i += 1) {
    const char = text[i];
    if (char === '"') { quoted = !quoted; content = true; continue; }
    if (quoted) continue;
    if (char === '\n' || char === '\r') { if (content) break; continue; }
    content = true;
    if (char === ',' || char === ';' || char === '\t') counts[char] += 1;
  }
  if (/\.tsv$/i.test(fileName) && counts['\t'] > 0) return '\t';
  return (['\t', ';'] as const).reduce<',' | ';' | '\t'>((best, next) => (counts[next] > counts[best] ? next : best), ',');
}

/** RFC 4180 records, numbered as a spreadsheet would show them. A quote inside an unquoted field is kept as text. */
export function* csvRecords(text: string, delimiter: string): Generator<{ row: number; cells: string[]; blank: boolean }> {
  const end = new RegExp(`[${delimiter === '\t' ? '\\t' : delimiter}\\r\\n]`, 'g');
  const length = text.length;
  let i = 0;
  let row = 0;
  while (i < length) {
    row += 1;
    const cells: string[] = [];
    let quotedAny = false;
    for (;;) {
      let field = '';
      if (text[i] === '"') {
        quotedAny = true;
        i += 1;
        for (;;) {
          const quote = text.indexOf('"', i);
          if (quote < 0) throw new ImportFileError(`Row ${row} has a quote that is never closed, so the rest of the file cannot be read.`);
          field += text.slice(i, quote);
          if (text[quote + 1] === '"') { field += '"'; i = quote + 2; continue; }
          i = quote + 1;
          break;
        }
      }
      end.lastIndex = i;
      const stop = end.exec(text)?.index ?? length;
      field += text.slice(i, stop);
      i = stop;
      cells.push(field);
      if (text[i] !== delimiter) break;
      i += 1;
    }
    if (text[i] === '\r') i += 1;
    if (text[i] === '\n') i += 1;
    // A line with nothing on it, or only delimiters (spreadsheets often end with some), holds no data.
    const blank = cells.every((cell) => cell.trim() === '') && (!quotedAny || cells.length > 1);
    yield { row, cells, blank };
  }
}

/** Makes every name unique and non-empty, without dropping a column. */
function uniqueNames(names: string[], notes: string[]): string[] {
  const used = new Set<string>();
  let renamed = false;
  const result = names.map((raw, index) => {
    const base = raw.trim() || `Column ${index + 1}`;
    let name = base;
    for (let n = 2; used.has(name); n += 1) name = `${base} (${n})`;
    used.add(name);
    if (name !== raw.trim()) renamed = true;
    return name;
  });
  if (renamed) notes.push('Some column names were empty or repeated, so they were given new names.');
  return result;
}

function* parseCsv(text: string, fileName: string, notes: string[]): Steps<ParsedFile> {
  const delimiter = detectDelimiter(text, fileName);
  let header: string[] | null = null;
  const rows: Row[] = [];
  let seen = 0;
  for (const record of csvRecords(text, delimiter)) {
    if ((seen += 1) % YIELD_EVERY === 0) yield;
    if (record.blank) continue;
    if (!header) {
      if (record.cells.length > MAX_COLUMNS) throw tooManyColumns();
      header = record.cells;
      continue;
    }
    if (rows.length >= MAX_PRODUCTS) throw tooManyProducts();
    // Too few cells read as empty. Extra cells that are empty carry nothing; extra cells with text are a problem.
    const extra = record.cells.slice(header.length).some((cell) => cell.trim() !== '');
    rows.push({
      row: record.row,
      cells: record.cells.slice(0, header.length),
      problem: extra ? `has ${record.cells.length} cells but the header has ${header.length}` : null,
    });
  }
  if (!header) throw new ImportFileError('The file is empty.');
  const columns = uniqueNames(header, notes).map((name) => ({ name, typed: false }));
  return { format: 'csv', columns, rows, notes };
}

type JsonRecord = { row: number; value: unknown };

function* fromRecords(records: JsonRecord[], format: 'json' | 'jsonl', notes: string[]): Steps<ParsedFile> {
  if (records.length > MAX_PRODUCTS) throw tooManyProducts();
  const top = new Map<string, number>();
  const nested = new Map<string, number>();
  const found: { key: string; typed: boolean }[] = [];
  const indexOf = (map: Map<string, number>, key: string, typed: boolean): number => {
    let index = map.get(key);
    if (index === undefined) {
      if (found.length >= MAX_COLUMNS) throw tooManyColumns();
      index = found.push({ key: typed ? `attributes.${key}` : key, typed }) - 1;
      map.set(key, index);
    }
    return index;
  };
  const rows: Row[] = [];
  for (const { row, value } of records) {
    if (rows.length % YIELD_EVERY === YIELD_EVERY - 1) yield;
    const cells: unknown[] = [];
    if (!isPlainObject(value)) {
      rows.push({ row, cells, problem: 'is not an object' });
      continue;
    }
    for (const key of Object.keys(value)) {
      const item = value[key];
      if (key === 'attributes' && (item === null || isPlainObject(item))) {
        for (const name of Object.keys(item ?? {})) cells[indexOf(nested, name, true)] = (item as Record<string, unknown>)[name];
      } else {
        cells[indexOf(top, key, false)] = item;
      }
    }
    rows.push({ row, cells, problem: null });
  }
  const names = uniqueNames(found.map((column) => column.key), notes);
  return { format, columns: names.map((name, index) => ({ name, typed: found[index].typed })), rows, notes };
}

function* parseJson(text: string, notes: string[]): Steps<ParsedFile> {
  let whole: unknown;
  let parsed = true;
  try { whole = JSON.parse(text); } catch { parsed = false; }
  yield;
  if (parsed) {
    const list = Array.isArray(whole) ? whole : isPlainObject(whole) && Array.isArray(whole.products) ? whole.products : null;
    if (list) return yield* fromRecords(list.map((value, index) => ({ row: index + 1, value })), 'json', notes);
  }
  // One object per line. A single object spread over several lines is not accepted.
  const records: JsonRecord[] = [];
  const lines = text.split(/\r\n|\n|\r/);
  for (let i = 0; i < lines.length; i += 1) {
    if (i % YIELD_EVERY === YIELD_EVERY - 1) yield;
    if (lines[i].trim() === '') continue;
    let value: unknown;
    try { value = JSON.parse(lines[i]); } catch {
      throw new ImportFileError(records.length
        ? `Line ${i + 1} is not valid JSON.`
        : 'This is not valid JSON. Use an array of objects, {"products": [...]} or one object per line.');
    }
    if (records.length >= MAX_PRODUCTS) throw tooManyProducts();
    records.push({ row: i + 1, value });
  }
  return yield* fromRecords(records, 'jsonl', notes);
}

/** The content decides first; the file name only settles what the content leaves open. */
export function* parseSteps(bytes: Uint8Array, fileName: string): Steps<ParsedFile> {
  if (bytes.length > MAX_FILE_BYTES) throw new ImportFileError(tooLargeMessage);
  const { text, notes } = decodeText(bytes);
  const start = text.trimStart()[0];
  if (start === undefined) throw new ImportFileError('The file is empty.');
  const jsonName = /\.(json|jsonl|ndjson)$/i.test(fileName);
  // A CSV file whose first header starts with "[" or "{" is still CSV.
  const looksJson = (start === '[' || start === '{') && !(/\.(csv|tsv)$/i.test(fileName) && !/^\s*(\{\s*["}]|\[\s*[[{\]])/.test(text));
  const result: ParsedFile = looksJson || jsonName ? yield* parseJson(text, notes) : yield* parseCsv(text, fileName, notes);
  if (result.rows.length === 0) throw new ImportFileError('The file has no products.');
  return result;
}

export const parseFile = (bytes: Uint8Array, fileName: string): ParsedFile => drain(parseSteps(bytes, fileName));
