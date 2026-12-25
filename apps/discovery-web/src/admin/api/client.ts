import { AdminApiError, messageFor, NETWORK_STATUS, parseRetryAfter } from './errors';
import type {
  Account, CreatedKey, CreateKeyRequest, EngagementList, KeyInfo, LoadResponse, PreviewResponse, ProductSearchRequest, QueryList,
  QueryRewrite, RebuildJob, Reindex, RewriteBody, RewriteStatus, RewriteSuggestionStatus, Rule, RuleBody, SearchableAttributes, SuggestionBlock, SuggestionStatus, Summary, SynonymBody, SynonymSet, Usage,
} from './types';

export type AdminClientOptions = {
  /** Origin of the API; empty means this page's origin (the nginx or Vite /api proxy). */
  baseUrl?: string;
  /** Reads the key for each request, so signing out takes effect at once. */
  getKey: () => string | null;
  /** Called on any 401, after which the console signs out. */
  onUnauthorized?: () => void;
  fetchFn?: typeof fetch;
};

export type AnalyticsRange = { days: number; limit?: number };

export type AdminClient = {
  account(): Promise<Account>;
  usage(): Promise<Usage>;
  listKeys(): Promise<KeyInfo[]>;
  createKey(request: CreateKeyRequest): Promise<CreatedKey>;
  revokeKey(keyHint: string): Promise<void>;
  searchableAttributes(): Promise<SearchableAttributes>;
  /** ``null`` goes back to the default list. */
  setSearchableAttributes(keys: string[] | null): Promise<SearchableAttributes>;
  /** Starts a rebuild of the search index. */
  reindex(): Promise<Reindex>;
  rebuildJob(jobId: string): Promise<RebuildJob>;
  /** Adds or replaces products by ``product_id``. */
  loadProducts(products: unknown[]): Promise<LoadResponse>;
  listRules(): Promise<Rule[]>;
  getRule(ruleId: string): Promise<Rule>;
  createRule(body: RuleBody): Promise<Rule>;
  replaceRule(ruleId: string, body: RuleBody): Promise<Rule>;
  deleteRule(ruleId: string): Promise<void>;
  preview(request: ProductSearchRequest): Promise<PreviewResponse>;
  listSynonyms(): Promise<SynonymSet[]>;
  createSynonyms(body: SynonymBody): Promise<SynonymSet>;
  replaceSynonyms(synonymId: string, body: SynonymBody): Promise<SynonymSet>;
  deleteSynonyms(synonymId: string): Promise<void>;
  listRewrites(status?: RewriteStatus): Promise<QueryRewrite[]>;
  createRewrite(body: RewriteBody): Promise<QueryRewrite>;
  approveRewrite(rewriteId: string): Promise<QueryRewrite>;
  rejectRewrite(rewriteId: string): Promise<QueryRewrite>;
  deleteRewrite(rewriteId: string): Promise<void>;
  rewriteSuggestionStatus(): Promise<RewriteSuggestionStatus>;
  setRewriteSuggestions(enabled: boolean): Promise<RewriteSuggestionStatus>;
  runRewriteSuggestions(): Promise<RewriteSuggestionStatus>;
  suggestionStatus(): Promise<SuggestionStatus>;
  refreshSuggestions(): Promise<SuggestionStatus>;
  listSuggestionBlocks(): Promise<SuggestionBlock[]>;
  addSuggestionBlock(term: string): Promise<SuggestionBlock>;
  deleteSuggestionBlock(blockId: string): Promise<void>;
  summary(days: number): Promise<Summary>;
  topQueries(range: AnalyticsRange): Promise<QueryList>;
  zeroResultQueries(range: AnalyticsRange): Promise<QueryList>;
  lowEngagementQueries(range: AnalyticsRange & { minSearches?: number }): Promise<EngagementList>;
};

const PREFIX = '/api/discovery';
const seg = (value: string) => encodeURIComponent(value);

function rangeQuery(range: AnalyticsRange, extra: Record<string, number | undefined> = {}): string {
  const params = new URLSearchParams({ days: String(range.days) });
  if (range.limit !== undefined) params.set('limit', String(range.limit));
  for (const [name, value] of Object.entries(extra)) if (value !== undefined) params.set(name, String(value));
  return params.toString();
}

export function createAdminClient(options: AdminClientOptions): AdminClient {
  const baseUrl = options.baseUrl ?? '';
  const fetchFn = options.fetchFn ?? ((...args: Parameters<typeof fetch>) => fetch(...args));

  async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
    const key = options.getKey();
    if (!key) {
      options.onUnauthorized?.();
      throw new AdminApiError(messageFor(401, null, null), 401);
    }
    const headers: Record<string, string> = { 'X-API-Key': key, accept: 'application/json' };
    if (body !== undefined) headers['content-type'] = 'application/json';
    let response: Response;
    try {
      response = await fetchFn(`${baseUrl}${PREFIX}${path}`, {
        method, headers, body: body === undefined ? undefined : JSON.stringify(body), credentials: 'omit', cache: 'no-store',
      });
    } catch {
      throw new AdminApiError(messageFor(NETWORK_STATUS, null, null), NETWORK_STATUS);
    }
    if (response.ok) {
      if (response.status === 204) return undefined as T;
      return (await response.json()) as T;
    }
    let detail: unknown = null;
    let code: string | null = null;
    try {
      const failure = (await response.json()) as { detail?: unknown; code?: unknown } | null;
      detail = failure?.detail ?? null;
      code = typeof failure?.code === 'string' ? failure.code : null;
    } catch { /* not JSON */ }
    const retryAfter = parseRetryAfter(response.headers.get('retry-after'));
    if (response.status === 401) options.onUnauthorized?.();
    throw new AdminApiError(
      messageFor(response.status, detail, retryAfter), response.status, retryAfter, code, typeof detail === 'string' ? detail : null,
    );
  }

  const get = <T,>(path: string) => request<T>('GET', path);
  const post = <T,>(path: string, body?: unknown) => request<T>('POST', path, body);

  return {
    account: () => get<Account>('/v1/account'),
    usage: () => get<Usage>('/v1/usage'),
    listKeys: async () => (await get<{ keys: KeyInfo[] }>('/v1/account/keys')).keys,
    createKey: (body) => post<CreatedKey>('/v1/account/keys', body),
    revokeKey: (hint) => request<void>('DELETE', `/v1/account/keys/${seg(hint)}`),
    searchableAttributes: () => get<SearchableAttributes>('/v1/account/searchable-attributes'),
    setSearchableAttributes: (keys) => request<SearchableAttributes>('PUT', '/v1/account/searchable-attributes', { keys }),
    reindex: () => post<Reindex>('/v1/catalog/reindex'),
    rebuildJob: (id) => get<RebuildJob>(`/v1/catalog/rebuilds/${seg(id)}`),
    loadProducts: (products) => request<LoadResponse>('PUT', '/v1/catalog/products', { products }),
    listRules: async () => (await get<{ rules: Rule[] }>('/v1/merchandising/rules')).rules,
    getRule: (id) => get<Rule>(`/v1/merchandising/rules/${seg(id)}`),
    createRule: (body) => post<Rule>('/v1/merchandising/rules', body),
    replaceRule: (id, body) => request<Rule>('PUT', `/v1/merchandising/rules/${seg(id)}`, body),
    deleteRule: (id) => request<void>('DELETE', `/v1/merchandising/rules/${seg(id)}`),
    preview: (body) => post<PreviewResponse>('/v1/merchandising/preview', body),
    listSynonyms: async () => (await get<{ synonyms: SynonymSet[] }>('/v1/merchandising/synonyms')).synonyms,
    createSynonyms: (body) => post<SynonymSet>('/v1/merchandising/synonyms', body),
    replaceSynonyms: (id, body) => request<SynonymSet>('PUT', `/v1/merchandising/synonyms/${seg(id)}`, body),
    deleteSynonyms: (id) => request<void>('DELETE', `/v1/merchandising/synonyms/${seg(id)}`),
    listRewrites: async (status) =>
      (await get<{ rewrites: QueryRewrite[] }>(`/v1/merchandising/rewrites${status ? `?status=${status}` : ''}`)).rewrites,
    createRewrite: (body) => post<QueryRewrite>('/v1/merchandising/rewrites', body),
    approveRewrite: (id) => post<QueryRewrite>(`/v1/merchandising/rewrites/${seg(id)}/approve`),
    rejectRewrite: (id) => post<QueryRewrite>(`/v1/merchandising/rewrites/${seg(id)}/reject`),
    deleteRewrite: (id) => request<void>('DELETE', `/v1/merchandising/rewrites/${seg(id)}`),
    rewriteSuggestionStatus: () => get<RewriteSuggestionStatus>('/v1/merchandising/rewrite-suggestions'),
    setRewriteSuggestions: (enabled) => request<RewriteSuggestionStatus>('PUT', '/v1/merchandising/rewrite-suggestions', { enabled }),
    runRewriteSuggestions: () => post<RewriteSuggestionStatus>('/v1/merchandising/rewrite-suggestions/run'),
    suggestionStatus: () => get<SuggestionStatus>('/v1/merchandising/suggestions/status'),
    refreshSuggestions: () => post<SuggestionStatus>('/v1/merchandising/suggestions/refresh'),
    listSuggestionBlocks: async () => (await get<{ blocks: SuggestionBlock[] }>('/v1/merchandising/suggestion-blocks')).blocks,
    addSuggestionBlock: (term) => post<SuggestionBlock>('/v1/merchandising/suggestion-blocks', { term }),
    deleteSuggestionBlock: (id) => request<void>('DELETE', `/v1/merchandising/suggestion-blocks/${seg(id)}`),
    summary: (days) => get<Summary>(`/v1/analytics/summary?days=${days}`),
    topQueries: (range) => get<QueryList>(`/v1/analytics/top-queries?${rangeQuery(range)}`),
    zeroResultQueries: (range) => get<QueryList>(`/v1/analytics/zero-result-queries?${rangeQuery(range)}`),
    lowEngagementQueries: ({ minSearches, ...range }) =>
      get<EngagementList>(`/v1/analytics/low-engagement-queries?${rangeQuery(range, { min_searches: minSearches })}`),
  };
}
