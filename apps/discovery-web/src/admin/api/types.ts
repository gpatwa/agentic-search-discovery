// Types for the catalogue API routes the console calls (services/discovery-api: app/routes/catalog.py and
// app/routes/merchandising.py; docs/CATALOG_API.md). Only the fields the console reads or sends.

import type { PriceLimit } from '../../priceLimit';

export type Plan = 'free' | 'usage';

export type Account = {
  account_id: string;
  name: string;
  created_at: string;
  product_count: number;
  vector_profile: string;
  search: 'hybrid' | 'lexical';
  index_vector_profile: string | null;
  reindex_needed: boolean;
  rebuild_in_progress: boolean;
  plan: Plan;
};

export type Usage = {
  plan: Plan;
  month: string;
  searches: number;
  events: number;
  products: number;
  limits: { max_products: number | null; max_searches_per_month: number | null };
  resets_at: string;
};

export type LoadResponse = { received: number; accepted: number; failed: string[]; vectors: boolean };

export type KeyKind = 'secret' | 'public';
export type KeyInfo = { key_hint: string; kind: KeyKind; created_at: string; allowed_origins: string[] };
/** The answer to creating a key. ``api_key`` is shown once and never stored by the console. */
export type CreatedKey = { account_id: string; name: string; api_key: string; key_hint: string; kind: KeyKind; allowed_origins: string[] };
export type CreateKeyRequest = { kind: 'secret' } | { kind: 'public'; allowed_origins: string[] };

export type ConditionMatch = 'always' | 'is' | 'contains';
export type Condition = { match: ConditionMatch; query?: string | null };
export type Pin = { product_id: string; position: number };
/** ``field``: product_id, brand, color, locale or attributes.<key>. A factor below 1 buries. */
export type Boost = { field: string; values: string[]; factor: number };
export type RuleBody = {
  name: string;
  enabled: boolean;
  condition: Condition;
  priority: number;
  starts_at: string | null;
  ends_at: string | null;
  pins: Pin[];
  boosts: Boost[];
  hide: string[];
};
export type Rule = RuleBody & { rule_id: string; created_at: string; updated_at: string };

export type SynonymKind = 'two_way' | 'one_way';
export type SynonymBody =
  | { kind: 'two_way'; enabled?: boolean; terms: string[] }
  | { kind: 'one_way'; enabled?: boolean; input: string; synonyms: string[] };
export type SynonymSet = {
  synonym_id: string;
  kind: SynonymKind;
  enabled: boolean;
  terms: string[];
  input: string | null;
  synonyms: string[];
  created_at: string;
};

export type RewriteStatus = 'suggested' | 'approved' | 'rejected';
export type RewriteBody = { query: string; rewrite: string };
export type QueryRewrite = RewriteBody & {
  rewrite_id: string;
  status: RewriteStatus;
  /** 'manual', 'mcp', or 'llm:<provider>' from the offline suggestion job. */
  source: string;
  products_found: number;
  sample_product_ids: string[];
  created_at: string;
  updated_at: string;
};

export type ProductSearchRequest = { query: string; locale?: string; page?: number; page_size?: number };
export type ProductResult = { product_id: string; title: string; brand: string; color: string; snippet: string; rank: number; score: number };
export type ProductSearchResponse = {
  results: ProductResult[];
  total_matches: number;
  page: number;
  page_size: number;
  retrieval: 'lexical' | 'hybrid';
  applied_rules: string[];
  expanded_queries: string[];
  rewritten_query: string | null;
  corrected_query?: string | null;
  price_limit?: PriceLimit | null;
  understood?: { attribute: string; types: { value: string; share: number }[] } | null;
  error: { code: string; message: string } | null;
};
export type PreviewResponse = { with_merchandising: ProductSearchResponse; without_merchandising: ProductSearchResponse };

export type Summary = {
  days: number;
  searches: number;
  unique_queries: number;
  zero_result_searches: number;
  zero_result_rate: number;
  keyword_only_searches: number;
  latency_p50_ms: number | null;
  latency_p95_ms: number | null;
  rescued_searches: number;
  clicked_searches: number;
  click_through_rate: number;
  add_to_cart_searches: number;
  purchase_searches: number;
  conversion_rate: number;
  mean_click_position: number | null;
  rescued_clicked_searches: number;
};
export type QueryCount = { query: string; searches: number; zero_result_searches: number; average_results: number; last_searched: string };
export type QueryList = { days: number; queries: QueryCount[] };
export type EngagementCount = { query: string; searches: number; clicked_searches: number; click_through_rate: number };
export type EngagementList = { days: number; min_searches: number; queries: EngagementCount[] };

export type MiningCounts = {
  candidates: number; private_dropped: number; blocked: number; zero_now: number; search_failures: number; stored: number;
};
export type SuggestionStatus = {
  state: 'never' | 'running' | 'succeeded' | 'failed' | 'interrupted';
  available: boolean;
  automatic: boolean;
  interval_seconds: number;
  completions: number;
  last_mined_at: string | null;
  last_run_started_at: string | null;
  last_run_finished_at: string | null;
  last_run_trigger: 'schedule' | 'manual' | null;
  next_run_at: string | null;
  last_error: string | null;
  counts: MiningCounts | null;
};
export type RewriteRunCounts = {
  queries_seen: number; private_dropped: number; skipped_existing: number; skipped_now_found: number; provider_failures: number;
  candidates: number; suggested: number; search_failures: number; queue_full: number;
};
export type RewriteSuggestionStatus = {
  available: boolean;
  provider: string | null;
  enabled: boolean;
  automatic: boolean;
  interval_seconds: number;
  state: 'never' | 'running' | 'succeeded' | 'failed' | 'interrupted';
  last_run_started_at: string | null;
  last_run_finished_at: string | null;
  last_run_trigger: 'schedule' | 'manual' | null;
  next_run_at: string | null;
  last_error: string | null;
  pending: number;
  max_pending: number;
  counts: RewriteRunCounts | null;
};
export type SuggestionBlock = { block_id: string; term: string; created_at: string };

/** One text attribute found in the catalogue. */
export type AvailableAttribute = { key: string; default: boolean; active: boolean; products: number; values: number; examples: string[] };
export type SearchableAttributes = {
  mode: 'default' | 'custom';
  /** The chosen keys; for ``default``, the default keys the catalogue has. */
  keys: string[];
  active: string[];
  /** Chosen keys that are searched only after a rebuild. */
  needs_reindex: string[];
  available: AvailableAttribute[];
  default_keys: string[];
  products: number;
};
export type RebuildJob = { job_id: string; status: 'queued' | 'running' | 'succeeded' | 'failed' | 'cancelled'; error: string | null };
/** ``job`` is null when there was nothing to rebuild. */
export type Reindex = { job: RebuildJob | null };
