import { AlertCircle, ChevronLeft, ChevronRight, Search, Store } from 'lucide-react';
import { useEffect, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router';
import { DiscoveryApiError } from '../api/errors';
import { createStorefrontClient, loadStorefrontConfig, type CatalogProduct, type CatalogSearchResponse, type StorefrontConfig } from './api';
import { FACETS, FacetPanel, NOTHING_SELECTED, PRICE_EDGES, filtersOf, hasSelection, type Selection } from './Facets';
import { SearchBox } from './SearchBox';
import { priceLimitText } from '../priceLimit';
import '../styles.css';
import './storefront.css';

const PAGE_SIZE = 12;
const DEEPEST_RESULT = 1000;  // the API returns nothing past it
export const SUGGESTED_QUERIES = ['sofa', 'oak table', 'reading lamp', 'wool rug', 'armchair', 'storage basket', 'cast iron pan', 'vase'];
const SELF_RUN_DOCS = 'https://github.com/gpatwa/agentic-search-discovery/blob/main/docs/SELF_RUN.md#sample-storefront';

const money = new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD', maximumFractionDigits: 0 });
/** Cents only when there are any: a limit of $49.50 must not read as $50. */
const exactMoney = (amount: number) => amount.toLocaleString('en-US', { style: 'currency', currency: 'USD', minimumFractionDigits: Number.isInteger(amount) ? 0 : 2 });

type Attempt = { text: string; page: number; selection: Selection; asTyped?: boolean };

function failureMessage(error: unknown): string {
  const status = error instanceof DiscoveryApiError ? error.status : 0;
  if (status === 429) return 'Too many requests from this address. Wait a minute, then try again.';
  if (status === 401 || status === 403) return "The store's key was refused. Run scripts/self_run.sh seed again, and open the store at the address it prints.";
  return 'Search is unavailable right now. Try again in a moment.';
}

function SuggestedQueries({ onPick }: { onPick(text: string): void }) {
  return <div className="store-suggested" role="group" aria-label="Suggested searches">{SUGGESTED_QUERIES.map((text) => <button type="button" key={text} onClick={() => onPick(text)}>{text}</button>)}</div>;
}

function ProductCard({ product, open, onToggle }: { product: CatalogProduct; open: boolean; onToggle(): void }) {
  const price = product.attributes?.price;
  const details = ['category', 'material', 'room'].map((key) => product.attributes?.[key]).filter(Boolean).join(' · ');
  const initials = (product.brand || product.title).slice(0, 2).toUpperCase();
  return <li className="store-card">
    <div className={`store-tile store-tile-${product.color.toLowerCase().replace(/[^a-z]/g, '')}`} aria-hidden="true">{initials}</div>
    <div className="store-card-copy">
      <h3><button type="button" aria-expanded={open} onClick={onToggle}>{product.title}</button></h3>
      <p className="product-meta">{[product.brand, product.color].filter(Boolean).join(' · ')}</p>
      {typeof price === 'number' && <p className="store-price">{money.format(price)}</p>}
      {open && <div className="store-detail">{product.snippet && <p>{product.snippet}</p>}{details && <p>{details}</p>}</div>}
    </div>
  </li>;
}

function Shop({ apiKey }: { apiKey: string }) {
  const client = useMemo(() => createStorefrontClient(apiKey), [apiKey]);
  const [query, setQuery] = useState('');
  // The search that was sent: facets, paging and Retry repeat this one, not whatever has since been typed.
  const [attempt, setAttempt] = useState<Attempt | null>(null);
  const [response, setResponse] = useState<CatalogSearchResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const [openId, setOpenId] = useState<string | null>(null);
  const latest = useRef(0);
  const resultsRef = useRef<HTMLDivElement>(null);
  const focusResults = useRef(false);

  async function run(next: Attempt, { moveFocus = false } = {}) {
    const id = ++latest.current;
    focusResults.current = moveFocus;
    setAttempt(next); setLoading(true); setFailure(null); setOpenId(null);
    try {
      const body = await client.search({
        query: next.text, ...(next.asTyped ? { correct_spelling: false, read_price_limits: false } : {}), page: next.page, page_size: PAGE_SIZE, filters: filtersOf(next.selection),
        facets: [...FACETS.map(([key]) => key), 'price'], facet_size: 30, facet_buckets: { price: { edges: PRICE_EDGES } },
      });
      if (id !== latest.current) return;
      if (body.error) { setFailure(body.error.message); return; }
      setResponse(body);
    } catch (error) {
      if (id === latest.current) setFailure(failureMessage(error));
    } finally { if (id === latest.current) setLoading(false); }
  }
  useEffect(() => {
    if (focusResults.current && response) { focusResults.current = false; resultsRef.current?.focus(); }
  }, [response]);

  /** A new search starts with no filters; an empty one returns to the suggestions. */
  function search(value: string) {
    const text = value.trim();
    if (text) { void run({ text, page: 1, selection: NOTHING_SELECTED }); return; }
    latest.current++; setAttempt(null); setResponse(null); setLoading(false); setFailure(null);
  }
  function pick(text: string) { setQuery(text); search(text); }
  function select(selection: Selection) { if (attempt) void run({ ...attempt, page: 1, selection }); }
  function goToPage(page: number) { if (attempt) void run({ ...attempt, page }, { moveFocus: true }); }
  function toggle(product: CatalogProduct) {
    const opening = openId !== product.product_id;
    setOpenId(opening ? product.product_id : null);
    if (opening && response?.query_id) void client.click(response.query_id, product.product_id);
  }

  const total = response?.total_matches ?? 0;
  const page = response?.page ?? 1;
  const pageCount = Math.max(1, Math.min(Math.ceil(total / PAGE_SIZE), Math.floor(DEEPEST_RESULT / PAGE_SIZE)));
  const shown = response !== null && !failure;

  return <>
    <SearchBox client={client} value={query} onChange={setQuery} onSearch={search} busy={loading} />
    {failure && <div className="notice error" role="alert"><AlertCircle size={17} aria-hidden="true" /><span>{failure}</span><button type="button" onClick={() => attempt && void run(attempt)}>Retry</button></div>}
    <div className="product-status store-status" role="status" aria-live="polite">
      {loading ? <p className="eyebrow">Searching…</p> : shown && <>
        <p className="eyebrow">{total.toLocaleString()} {total === 1 ? 'product' : 'products'}</p>
        {(response.corrected_query || response.price_limit) && <p className="product-meta">Showing results{response.corrected_query && ` for ${response.corrected_query}`}{response.price_limit && ` ${priceLimitText(response.price_limit, exactMoney)}`}. <button type="button" className="store-as-typed" onClick={() => attempt && void run({ ...attempt, page: 1, asTyped: true })}>Search for “{attempt?.text}” instead</button></p>}
        {response.rewritten_query && <p className="product-meta">Showing results for {response.rewritten_query}.</p>}
        {response.match === 'any' && total > 0 && <p className="product-meta">Few products matched closely, so these match some of the words.</p>}
      </>}
    </div>
    {!attempt && <section className="store-start" aria-label="Start searching"><p>Try one of these searches.</p><SuggestedQueries onPick={pick} /></section>}
    {attempt && response && <div className="store-layout">
      <FacetPanel facets={response.facets ?? {}} selection={attempt.selection} onChange={select} />
      {!failure && <div ref={resultsRef} role="region" aria-label="Results" aria-busy={loading} tabIndex={-1}>
        {response.results.length === 0 ? <div className="state-panel">
          <Search size={25} aria-hidden="true" /><p>No products matched.</p>
          <small>{hasSelection(attempt.selection) ? 'Clear the filters, or try another search.' : 'Try one of these searches.'}</small>
          {hasSelection(attempt.selection) && <button type="button" className="store-clear" onClick={() => select(NOTHING_SELECTED)}>Clear all filters</button>}
          <SuggestedQueries onPick={pick} />
        </div> : <ol className="store-grid">{response.results.map((product) => <ProductCard key={product.product_id} product={product} open={openId === product.product_id} onToggle={() => toggle(product)} />)}</ol>}
        <nav className="pagination" aria-label="Result pages"><button type="button" aria-label="Previous page" onClick={() => goToPage(page - 1)} disabled={page <= 1 || loading}><ChevronLeft size={18} aria-hidden="true" /></button><span>Page {page} of {pageCount}</span><button type="button" aria-label="Next page" onClick={() => goToPage(page + 1)} disabled={page >= pageCount || loading}><ChevronRight size={18} aria-hidden="true" /></button></nav>
      </div>}
    </div>}
  </>;
}

type ConfigState = { kind: 'loading' } | { kind: 'missing' } | { kind: 'failed' } | { kind: 'ready'; config: StorefrontConfig };

/** The sample shop at /: searches the catalogue API with the public key in /storefront/config.json. */
export default function Storefront() {
  const [state, setState] = useState<ConfigState>({ kind: 'loading' });
  const [round, setRound] = useState(0);
  useEffect(() => {
    let current = true;
    setState({ kind: 'loading' });
    loadStorefrontConfig().then(
      (config) => { if (current) setState(config ? { kind: 'ready', config } : { kind: 'missing' }); },
      () => { if (current) setState({ kind: 'failed' }); },
    );
    return () => { current = false; };
  }, [round]);

  return <main className="shell">
    <header className="topbar"><div className="brand"><Store size={22} aria-hidden="true" /><span>AGENTIC SEARCH DISCOVERY</span></div><span className="status"><span className="dot" /> {state.kind === 'ready' ? state.config.name : 'Sample store'}</span></header>
    <h1 className="store-title">Home goods</h1>
    <p className="store-note">A synthetic catalogue: every product and brand is made up.</p>
    {state.kind === 'loading' && <p role="status">Opening the store…</p>}
    {state.kind === 'failed' && <div className="notice error" role="alert"><AlertCircle size={17} aria-hidden="true" /><span>The store could not be opened. Try again in a moment.</span><button type="button" onClick={() => setRound((n) => n + 1)}>Retry</button></div>}
    {state.kind === 'missing' && <section className="state-panel store-setup" aria-labelledby="store-setup-title">
      <h2 id="store-setup-title">The sample store is not set up yet</h2>
      <p>With the self-run stack up, load the sample catalogue and its key:</p>
      <code>scripts/self_run.sh seed</code>
      <small>Then reload this page. See <a href={SELF_RUN_DOCS}>Sample storefront in docs/SELF_RUN.md</a>.</small>
    </section>}
    {state.kind === 'ready' && <Shop apiKey={state.config.apiKey} />}
    <footer className="store-footer"><Link to="/admin">Merchandiser console</Link><Link to="/demo">Discovery demo</Link></footer>
  </main>;
}
