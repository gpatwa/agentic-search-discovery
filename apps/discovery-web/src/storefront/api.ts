/**
 * The catalogue API routes a shop page may call with a public (dpk_) key: search, suggest and events
 * (docs/CATALOG_API.md). The key is held in memory only, and is sent in X-API-Key.
 */
import type { SuggestRequest, SuggestResponse } from '../api/client';
import { DiscoveryApiError } from '../api/errors';
import type { PriceLimit } from '../priceLimit';

export type StorefrontConfig = { apiKey: string; name: string };

export type FilterValue = string[] | { gte?: number; lt?: number };

export type CatalogSearchRequest = {
  query: string;
  page: number;
  page_size: number;
  correct_spelling?: boolean;
  read_price_limits?: boolean;
  filters?: Record<string, FilterValue>;
  facets?: string[];
  facet_size?: number;
  facet_buckets?: Record<string, { edges: number[] }>;
};

export type CatalogProduct = {
  product_id: string;
  title: string;
  brand: string;
  color: string;
  snippet: string;
  rank: number;
  attributes?: Record<string, string | number | boolean | string[]>;
};

export type FacetBucket = { from: number; to: number | null; count: number };

export type Facet = { type: 'values' | 'range'; values?: { value: string | boolean; count: number }[]; buckets?: FacetBucket[] };

export type CatalogSearchResponse = {
  results: CatalogProduct[];
  total_matches: number;
  page: number;
  match: 'all' | 'any';
  query_id?: string | null;
  rewritten_query?: string | null;
  corrected_query?: string | null;
  price_limit?: PriceLimit | null;
  facets?: Record<string, Facet>;
  error?: { code: string; message: string } | null;
};

export const CONFIG_URL = '/storefront/config.json';

/**
 * The runtime config, or null when the store is not set up: no file, a page instead of JSON (a dev server or proxy
 * answering index.html), or no public key. A secret key is refused: it must never be used from a page. Throws when the
 * server cannot be reached or fails, so the caller can offer a retry.
 */
export async function loadStorefrontConfig(): Promise<StorefrontConfig | null> {
  const response = await fetch(CONFIG_URL, { cache: 'no-store' });
  if (response.status >= 500) throw new DiscoveryApiError(`Store config failed with status ${response.status}`, response.status);
  if (!response.ok) return null;
  let body: { api_key?: unknown; name?: unknown } | null;
  try {
    body = JSON.parse(await response.text()) as typeof body;
  } catch {
    return null;
  }
  const key = body?.api_key;
  if (typeof key !== 'string' || !key.startsWith('dpk_')) return null;
  return { apiKey: key, name: typeof body?.name === 'string' && body.name.trim() ? body.name.trim() : 'Sample store' };
}

export function createStorefrontClient(apiKey: string) {
  const send = (path: string, body: unknown, extra: RequestInit = {}) =>
    fetch(`/api/discovery/v1/catalog/${path}`, { ...extra, method: 'POST', headers: { 'content-type': 'application/json', 'x-api-key': apiKey }, body: JSON.stringify(body) });

  async function read<T>(response: Response): Promise<T> {
    if (!response.ok) throw new DiscoveryApiError(`Catalogue request failed with status ${response.status}`, response.status);
    return (await response.json()) as T;
  }

  return {
    async search(request: CatalogSearchRequest): Promise<CatalogSearchResponse> {
      return read<CatalogSearchResponse>(await send('search', request));
    },
    async suggest(request: SuggestRequest, signal?: AbortSignal): Promise<SuggestResponse> {
      return read<SuggestResponse>(await send('suggest', request, signal ? { signal } : {}));
    },
    /** One UBI 1.3.0 click. Best effort: the shopper is never told about a failure. */
    async click(queryId: string, productId: string): Promise<void> {
      try {
        await send('events', { events: [{ action_name: 'click', timestamp: new Date().toISOString(), query_id: queryId, event_attributes: { object: { object_id: productId } } }] }, { keepalive: true });
      } catch {
        // Analytics must not disturb shopping.
      }
    },
  };
}

export type StorefrontClient = ReturnType<typeof createStorefrontClient>;
