/** The price limit the search read in the query (docs/CATALOG_API.md, Price limits). */
export type PriceLimit = { gt?: number | null; gte?: number | null; lt?: number | null; lte?: number | null };

/** "under $500", "between $100 and $200", "over $100 and under $500". */
export function priceLimitText(limit: PriceLimit, format: (amount: number) => string): string {
  if (limit.gte != null && limit.lte != null) return `between ${format(limit.gte)} and ${format(limit.lte)}`;
  const parts: [string, number | null | undefined][] = [['over', limit.gt], ['at least', limit.gte], ['under', limit.lt], ['up to', limit.lte]];
  return parts.flatMap(([word, amount]) => (amount == null ? [] : [`${word} ${format(amount)}`])).join(' and ');
}
