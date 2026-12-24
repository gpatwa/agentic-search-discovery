// Which column means what: the guesses, the attribute types and the checks that block an import.
import type { ParsedFile } from './parse';

export const PRODUCT_FIELDS = ['product_id', 'title', 'locale', 'description', 'bullets', 'brand', 'color'] as const;
export type ProductField = (typeof PRODUCT_FIELDS)[number];
export type Target = ProductField | 'attribute' | 'skip';
export type AttributeType = 'text' | 'number' | 'boolean' | 'list';

export type ColumnChoice = {
  target: Target;
  /** The attribute's key and type; used only when ``target`` is ``attribute``. */
  key: string;
  type: AttributeType;
  /** A currency symbol every value carries; removed when the type is number. */
  currency: string | null;
  /** For brand and color: also send the value as a filter attribute. */
  alsoFilter: boolean;
};

// The server's limits (services/discovery-api/app/ingest/models.py).
export const ATTRIBUTE_KEY = /^[a-z][a-z0-9_]{0,39}$/;
export const MAX_ATTRIBUTES = 50;
export const MAX_ATTRIBUTE_TEXT = 255;
export const LOCALE_MIN = 2;
export const LOCALE_MAX = 16;

/** The filter attributes added for brand and color; the sample storefront uses these keys. */
export const FILTER_COPIES = { brand: 'brand_name', color: 'colour' } as const;

// Earlier names win when two columns could be the same field.
const ALIASES: Record<ProductField, readonly string[]> = {
  product_id: ['productid', 'sku', 'id', 'itemnumber', 'handle'],
  title: ['title', 'productname', 'name', 'producttitle'],
  locale: ['locale', 'language', 'lang'],
  description: ['description', 'body', 'bodyhtml'],
  bullets: ['bullets', 'bulletpoints'],
  brand: ['brand', 'vendor', 'manufacturer'],
  color: ['color', 'colour'],
};

const normalise = (name: string) => name.toLowerCase().replace(/[^\p{L}\p{N}]/gu, '');

export function slugKey(name: string): string {
  const slug = name.normalize('NFKD').replace(/\p{M}/gu, '').toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_+|_+$/g, '');
  return (/^[0-9]/.test(slug) ? `f_${slug}` : slug).slice(0, 40).replace(/_+$/, '');
}

export const isEmpty = (value: unknown): boolean =>
  value === undefined || value === null || (typeof value === 'string' && value.trim() === '') || (Array.isArray(value) && value.length === 0);

/** ``1234.56`` or ``1,234.56``. Leading zeros (codes such as 00123), ``1.234,56`` and integers too large to hold exactly are not numbers. */
export function parseNumber(text: string): number | null {
  const trimmed = text.trim();
  if (!/^-?(0|[1-9]\d*|[1-9]\d{0,2}(,\d{3})+)(\.\d+)?$/.test(trimmed)) return null;
  const value = Number(trimmed.replace(/,/g, ''));
  if (!Number.isFinite(value)) return null;
  return !trimmed.includes('.') && !Number.isSafeInteger(value) ? null : value;
}

/** Splits ``$12.50``, ``-£3`` or ``12 €`` into the symbol and the rest; null when there is no currency symbol. */
export function splitCurrency(text: string): { symbol: string; rest: string } | null {
  const match = /^(-?)\s*(\p{Sc})\s*(.*)$/u.exec(text.trim()) ?? /^(-?)(.*?)\s*(\p{Sc})$/u.exec(text.trim());
  if (!match) return null;
  const before = /^\p{Sc}$/u.test(match[2]);
  return { symbol: before ? match[2] : match[3], rest: `${match[1]}${before ? match[3] : match[2]}` };
}

const BOOLEANS = new Set(['true', 'false', 'yes', 'no']);

/** The type that fits every non-empty value of a column. */
export function inferType(values: Iterable<unknown>, typed: boolean): { type: AttributeType; currency: string | null } {
  let count = 0;
  let list = false;
  let pipe = false;
  let number = true;
  let boolean = true;
  let currency: string | null | undefined; // undefined: none seen yet; null: not every value carries the same one
  for (const value of values) {
    if (isEmpty(value)) continue;
    count += 1;
    if (Array.isArray(value)) { list = true; continue; }
    const text = typeof value === 'string' && !typed ? value.trim() : null;
    if (typeof value !== 'boolean' && !(text !== null && BOOLEANS.has(text.toLowerCase()))) boolean = false;
    if (typeof value !== 'number' && !(text !== null && parseNumber(text) !== null)) number = false;
    if (currency !== null) {
      const split = text === null ? null : splitCurrency(text);
      currency = split && parseNumber(split.rest) !== null && (currency === undefined || currency === split.symbol) ? split.symbol : null;
    }
    if (text?.includes('|')) pipe = true;
  }
  if (count === 0) return { type: 'text', currency: null };
  if (list) return { type: 'list', currency: null };
  if (boolean) return { type: 'boolean', currency: null };
  if (number) return { type: 'number', currency: null };
  if (currency) return { type: 'number', currency };
  return { type: pipe ? 'list' : 'text', currency: null };
}

function* columnValues(file: ParsedFile, index: number) {
  for (const row of file.rows) yield row.cells[index];
}

export function sampleValue(file: ParsedFile, index: number): string {
  for (const value of columnValues(file, index)) {
    if (isEmpty(value)) continue;
    const text = typeof value === 'object' ? JSON.stringify(value) : String(value);
    return text.length > 60 ? `${text.slice(0, 60)}…` : text;
  }
  return '';
}

/** For a column where most values, but not all, are plain numbers: how many are. Null otherwise. */
export function mostlyNumbers(file: ParsedFile, index: number): { numbers: number; total: number } | null {
  let numbers = 0;
  let total = 0;
  for (const value of columnValues(file, index)) {
    if (isEmpty(value)) continue;
    total += 1;
    if (typeof value === 'number' || (typeof value === 'string' && parseNumber(value) !== null)) numbers += 1;
  }
  return numbers < total && numbers * 2 > total ? { numbers, total } : null;
}

/** Whether every value could be stored as an attribute; long texts and nested objects cannot. */
function fitsAttribute(values: Iterable<unknown>): boolean {
  for (const value of values) {
    if (typeof value === 'string' && value.trim().length > MAX_ATTRIBUTE_TEXT && !value.includes('|')) return false;
    if (typeof value === 'object' && value !== null && !Array.isArray(value)) return false;
  }
  return true;
}

export function guessChoices(file: ParsedFile): ColumnChoice[] {
  const fields = new Map<number, ProductField>();
  for (const field of PRODUCT_FIELDS) {
    for (const alias of ALIASES[field]) {
      const index = file.columns.findIndex((column, i) => !column.typed && !fields.has(i) && normalise(column.name) === alias);
      if (index >= 0) { fields.set(index, field); break; }
    }
  }
  return file.columns.map((column, index) => {
    const name = column.typed ? column.name.replace(/^attributes\./, '') : column.name;
    const generated = !column.typed && /^Column \d+$/.test(column.name);
    const usable = !generated && sampleValue(file, index) !== '' && fitsAttribute(columnValues(file, index));
    return {
      target: fields.get(index) ?? (usable ? 'attribute' : 'skip'),
      key: column.typed && ATTRIBUTE_KEY.test(name) ? name : slugKey(name),
      ...inferType(columnValues(file, index), column.typed),
      alsoFilter: true,
    };
  });
}

/** The column whose attribute already uses the key that brand or color would be copied to, or -1. */
export const copyClash = (choices: ColumnChoice[], field: 'brand' | 'color'): number =>
  choices.findIndex((choice) => choice.target === 'attribute' && choice.key === FILTER_COPIES[field]);

/** Which of brand and color are also sent as filter attributes. */
export function filterCopies(choices: ColumnChoice[]): ('brand' | 'color')[] {
  return (['brand', 'color'] as const).filter((field) =>
    choices.some((choice) => choice.target === field && choice.alsoFilter) && copyClash(choices, field) < 0);
}

/** Why the import cannot go ahead with these choices; empty when it can. */
export function mappingProblems(file: ParsedFile, choices: ColumnChoice[], locale: string): string[] {
  const problems: string[] = [];
  for (const field of PRODUCT_FIELDS) {
    const names = file.columns.filter((_, i) => choices[i].target === field).map((column) => `"${column.name}"`);
    if (names.length > 1) problems.push(`Only one column can be ${field}. Now ${names.join(' and ')} are.`);
  }
  for (const field of ['product_id', 'title'] as const) {
    if (!choices.some((choice) => choice.target === field)) problems.push(`Choose the column that holds ${field}.`);
  }
  const length = [...locale.trim()].length;
  if (!choices.some((choice) => choice.target === 'locale') && (length < LOCALE_MIN || length > LOCALE_MAX)) {
    problems.push(`Enter a locale for all products, ${LOCALE_MIN} to ${LOCALE_MAX} characters.`);
  }
  const keys = new Map<string, string>();
  choices.forEach((choice, i) => {
    if (choice.target !== 'attribute') return;
    const name = file.columns[i].name;
    if (!ATTRIBUTE_KEY.test(choice.key)) {
      problems.push(`Column "${name}" needs a key of up to 40 lower-case letters, digits and underscores, starting with a letter.`);
    } else if (keys.has(choice.key)) {
      problems.push(`Columns "${keys.get(choice.key)}" and "${name}" both use the key ${choice.key}.`);
    } else {
      keys.set(choice.key, name);
    }
  });
  const total = choices.filter((choice) => choice.target === 'attribute').length + filterCopies(choices).length;
  if (total > MAX_ATTRIBUTES) problems.push(`A product can have at most ${MAX_ATTRIBUTES} filter attributes; ${total} are chosen. Set some columns to Skip.`);
  return problems;
}
