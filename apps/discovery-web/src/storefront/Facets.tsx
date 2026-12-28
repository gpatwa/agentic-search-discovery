import { useId, useState } from 'react';
import type { Facet, FacetBucket, FilterValue } from './api';

/** Facet keys in the order shown. All are product attributes of the sample catalogue, so all can be filtered. */
export const FACETS = [
  ['category', 'Category'], ['brand_name', 'Brand'], ['colour', 'Colour'], ['material', 'Material'], ['room', 'Room'],
] as const;
export const PRICE_EDGES = [0, 50, 100, 250, 500, 1000];

// The API counts a value whatever its case and labels it with the commonest spelling, which can change between answers.
const sameValue = (a: string, b: string) => a.toLowerCase() === b.toLowerCase();

export type Selection = { values: Partial<Record<string, string[]>>; price: { from: number; to: number | null } | null };

export const NOTHING_SELECTED: Selection = { values: {}, price: null };

export function hasSelection(selection: Selection): boolean {
  return selection.price !== null || Object.values(selection.values).some((list) => list && list.length > 0);
}

export function filtersOf(selection: Selection): Record<string, FilterValue> {
  const filters: Record<string, FilterValue> = {};
  for (const [key, list] of Object.entries(selection.values)) if (list && list.length) filters[key] = list;
  if (selection.price) filters.price = { gte: selection.price.from, ...(selection.price.to === null ? {} : { lt: selection.price.to }) };
  return filters;
}

const priceLabel = ({ from, to }: { from: number; to: number | null }) => (to === null ? `$${from} and up` : from === 0 ? `Under $${to}` : `$${from} to $${to}`);

export function FacetPanel({ facets, selection, onChange }: { facets: Record<string, Facet>; selection: Selection; onChange(next: Selection): void }) {
  // On a phone the list starts closed, so results come first; storefront.css shows it at all times on wider screens.
  const [open, setOpen] = useState(false);
  const listId = useId();
  function toggle(key: string, value: string) {
    const chosen = selection.values[key] ?? [];
    onChange({ ...selection, values: { ...selection.values, [key]: chosen.some((item) => sameValue(item, value)) ? chosen.filter((item) => !sameValue(item, value)) : [...chosen, value] } });
  }
  const samePrice = (bucket: FacetBucket) => selection.price?.from === bucket.from && selection.price.to === bucket.to;
  const buckets = (facets.price?.buckets ?? []).filter((bucket) => bucket.count > 0 || samePrice(bucket));
  // A selected bucket stays listed, so it can be unchecked, even when the answer no longer mentions it.
  if (selection.price && !buckets.some(samePrice)) buckets.push({ ...selection.price, count: 0 });

  const chosenCount = Object.values(selection.values).reduce((sum, list) => sum + (list?.length ?? 0), selection.price ? 1 : 0);

  return <aside aria-label="Filters">
    <button type="button" className="store-facets-toggle" aria-expanded={open} aria-controls={listId} onClick={() => setOpen(!open)}>{open ? 'Hide filters' : 'Show filters'}{chosenCount > 0 && ` (${chosenCount} on)`}</button>
    <div id={listId} className={open ? 'store-facets open' : 'store-facets'}>
    {hasSelection(selection) && <button type="button" className="store-clear" onClick={() => onChange(NOTHING_SELECTED)}>Clear filters</button>}
    {FACETS.map(([key, label]) => {
      const counted = (facets[key]?.values ?? []).map((item) => ({ value: String(item.value), count: item.count }));
      const missing = (selection.values[key] ?? []).filter((value) => !counted.some((item) => sameValue(item.value, value))).map((value) => ({ value, count: 0 }));
      const items = [...counted, ...missing];
      if (!items.length) return null;
      return <fieldset key={key}><legend>{label}</legend>{items.map((item) => <label key={item.value}><input type="checkbox" checked={(selection.values[key] ?? []).some((value) => sameValue(value, item.value))} onChange={() => toggle(key, item.value)} /><span>{item.value}</span>{' '}<span className="store-count">{item.count}</span></label>)}</fieldset>;
    })}
    {buckets.length > 0 && <fieldset><legend>Price</legend>{buckets.map((bucket) => <label key={bucket.from}><input type="checkbox" checked={samePrice(bucket)} onChange={() => onChange({ ...selection, price: samePrice(bucket) ? null : { from: bucket.from, to: bucket.to } })} /><span>{priceLabel(bucket)}</span>{' '}<span className="store-count">{bucket.count}</span></label>)}</fieldset>}
    </div>
  </aside>;
}
