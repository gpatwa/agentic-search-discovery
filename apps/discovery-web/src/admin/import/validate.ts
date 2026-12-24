// Builds the products to send and checks each row against the server's limits
// (services/discovery-api/app/ingest/models.py). Lengths are counted in code points and text is trimmed as Python does.
import { drain, type Steps } from './chunk';
import {
  FILTER_COPIES, LOCALE_MAX, LOCALE_MIN, MAX_ATTRIBUTE_TEXT, filterCopies, isEmpty, parseNumber, splitCurrency,
  type ColumnChoice, type ProductField,
} from './mapping';
import type { ParsedFile } from './parse';

export const MAX_BODY_BYTES = 900_000; // nginx in the web app refuses bodies over 1 MB
export const BODY_OVERHEAD = '{"products":[]}'.length;
export const FIELD_LIMITS: Record<Exclude<ProductField, 'locale'>, number> = {
  product_id: 128, title: 500, description: 20_000, bullets: 20_000, brand: 255, color: 255,
};
const MAX_LIST = 20;
const YIELD_EVERY = 1000;

export type AttributeValue = string | number | boolean | string[];
export type Product = {
  product_id: string; locale: string; title: string;
  description?: string; bullets?: string; brand?: string; color?: string;
  attributes?: Record<string, AttributeValue>;
};
export type UploadItem = { row: number; product: Product; bytes: number };
export type Rejection = { row: number; productId: string; reason: string };
export type Replaced = { row: number; productId: string; by: number };
export type Checked = { total: number; items: UploadItem[]; problems: Rejection[]; replaced: Replaced[] };

const SPACE = '[\\t-\\r\\x1c-\\x20\\x85\\xa0\\u1680\\u2000-\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000]';
const EDGES = new RegExp(`^${SPACE}+|(?<!${SPACE})${SPACE}+$`, 'g');
/** Python's ``str.strip``. */
export const strip = (text: string): string => text.replace(EDGES, '');

export const longer = (text: string, max: number): boolean => text.length > max && [...text].length > max;

const encoder = new TextEncoder();
export const byteLength = (text: string): number => encoder.encode(text).length;

class RowProblem extends Error {}

function asText(value: unknown, name: string): string {
  if (value === undefined || value === null) return '';
  if (typeof value === 'string') return value;
  if (typeof value === 'boolean') return String(value);
  if (typeof value === 'number') {
    if (!Number.isFinite(value) || (Number.isInteger(value) && !Number.isSafeInteger(value))) {
      throw new RowProblem(`${name}: the number is too large to read exactly; put it in quotes in the file`);
    }
    return String(value);
  }
  throw new RowProblem(`${name}: nested objects and lists are not supported here`);
}

function checkedText(value: string, name: string): string {
  if (longer(value, MAX_ATTRIBUTE_TEXT)) throw new RowProblem(`${name}: text is over ${MAX_ATTRIBUTE_TEXT} characters`);
  return value;
}

/** The attribute's value, or undefined when the cell is empty. */
export function attributeValue(value: unknown, choice: ColumnChoice): AttributeValue | undefined {
  const name = choice.key;
  if (isEmpty(value)) return undefined;
  if (choice.type === 'number') {
    let number: number | null = null;
    if (typeof value === 'number') number = value;
    else if (typeof value === 'string') {
      const text = strip(value);
      const split = choice.currency ? splitCurrency(text) : null;
      number = parseNumber(split && split.symbol === choice.currency ? split.rest : text);
    }
    if (number === null || !Number.isFinite(number)) throw new RowProblem(`${name}: not a plain number`);
    return number;
  }
  if (choice.type === 'boolean') {
    const text = typeof value === 'boolean' ? String(value) : typeof value === 'string' ? strip(value).toLowerCase() : '';
    if (text === 'true' || text === 'yes') return true;
    if (text === 'false' || text === 'no') return false;
    throw new RowProblem(`${name}: not yes/no or true/false`);
  }
  if (choice.type === 'list') {
    const raw = Array.isArray(value) ? value.map((item) => asText(item, name)) : asText(value, name).split('|');
    const items = raw.map(strip).filter((item) => item !== '');
    if (items.length > MAX_LIST) throw new RowProblem(`${name}: a list can hold at most ${MAX_LIST} items`);
    return items.length ? items.map((item) => checkedText(item, name)) : undefined;
  }
  const text = strip(asText(value, name));
  return text ? checkedText(text, name) : undefined;
}

function buildProduct(cells: unknown[], choices: ColumnChoice[], copies: ('brand' | 'color')[], locale: string): Product {
  const fields = new Map<ProductField, string>();
  choices.forEach((choice, i) => {
    const field = choice.target;
    if (field === 'attribute' || field === 'skip') return;
    const value = cells[i];
    fields.set(field, field === 'bullets' && Array.isArray(value) ? value.map((item) => asText(item, field)).join('\n') : asText(value, field));
  });
  for (const [field, max] of Object.entries(FIELD_LIMITS) as [Exclude<ProductField, 'locale'>, number][]) {
    if (longer(fields.get(field) ?? '', max)) throw new RowProblem(`${field} is over ${max.toLocaleString('en-GB')} characters`);
  }
  const productId = fields.get('product_id') ?? '';
  if (!strip(productId)) throw new RowProblem('product_id is empty');
  const title = fields.get('title') ?? '';
  if (!strip(title)) throw new RowProblem('title is empty');
  const rowLocale = strip(fields.has('locale') ? fields.get('locale')! : locale);
  const length = [...rowLocale].length;
  if (length < LOCALE_MIN || length > LOCALE_MAX) throw new RowProblem(`locale must be ${LOCALE_MIN} to ${LOCALE_MAX} characters`);

  const product: Product = { product_id: productId, locale: rowLocale, title };
  for (const field of ['description', 'bullets', 'brand', 'color'] as const) {
    const value = fields.get(field);
    if (value) product[field] = value;
  }
  // No prototype, so a key such as "constructor" is stored like any other.
  const attributes = Object.create(null) as Record<string, AttributeValue>;
  let count = 0;
  const add = (key: string, value: AttributeValue | undefined) => {
    if (value !== undefined) { attributes[key] = value; count += 1; }
  };
  choices.forEach((choice, i) => { if (choice.target === 'attribute') add(choice.key, attributeValue(cells[i], choice)); });
  for (const field of copies) add(FILTER_COPIES[field], strip(product[field] ?? '') || undefined);
  if (count) product.attributes = attributes;
  return product;
}

/** For a row that failed, its product ID as far as it can be read. */
function idOf(cells: unknown[], choices: ColumnChoice[]): string {
  const value = cells[choices.findIndex((choice) => choice.target === 'product_id')];
  return typeof value === 'string' || typeof value === 'number' ? String(value).slice(0, 128) : '';
}

/** Among rows that pass the checks, the last one with a product ID wins; the earlier ones are listed as replaced. */
export function* checkSteps(file: ParsedFile, choices: ColumnChoice[], locale: string): Steps<Checked> {
  const copies = filterCopies(choices);
  const problems: Rejection[] = [];
  const replaced: Replaced[] = [];
  const byId = new Map<string, UploadItem>();
  for (let i = 0; i < file.rows.length; i += 1) {
    if (i % YIELD_EVERY === YIELD_EVERY - 1) yield;
    const { row, cells, problem } = file.rows[i];
    try {
      if (problem) throw new RowProblem(`the row ${problem}`);
      const product = buildProduct(cells, choices, copies, locale);
      const bytes = byteLength(JSON.stringify(product));
      if (bytes + BODY_OVERHEAD > MAX_BODY_BYTES) throw new RowProblem('the product is too large to send (over 900,000 bytes)');
      const earlier = byId.get(product.product_id);
      if (earlier) {
        replaced.push({ row: earlier.row, productId: product.product_id, by: row });
        byId.delete(product.product_id); // so the order follows the rows that are sent
      }
      byId.set(product.product_id, { row, product, bytes });
    } catch (error) {
      if (!(error instanceof RowProblem)) throw error;
      problems.push({ row, productId: idOf(cells, choices), reason: error.message });
    }
  }
  return { total: file.rows.length, items: [...byId.values()], problems, replaced };
}

export const checkRows = (file: ParsedFile, choices: ColumnChoice[], locale: string): Checked => drain(checkSteps(file, choices, locale));
