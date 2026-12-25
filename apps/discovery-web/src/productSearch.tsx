import { AlertCircle, ChevronLeft, ChevronRight, Package, Search } from 'lucide-react';
import { useEffect, useId, useRef, useState, type KeyboardEvent } from 'react';
import type { DiscoveryClient, ProductSearchResponse, SuggestResponse } from './api/client';
import { authFailureOf } from './api/errors';

const PAGE_SIZE = 10;
const LOCALES = [['', 'All locales'], ['us', 'US'], ['es', 'Spain'], ['jp', 'Japan']] as const;

const SUGGEST_DELAY_MS = 150;
const SUGGEST_MIN_CHARS = 2;

type Attempt = { text: string; page: number; locale: string };
/** One row of the type-ahead list: a suggested query, brand or category, or a product. */
type Option = { key: string; text: string; label: string | null; brand: string | null };

function optionsOf(body: SuggestResponse): Option[] {
  return [
    ...(body.suggestions ?? []).map((item, index) => ({ key: `s${index}`, text: item.text, label: item.kind === 'query' ? null : item.kind, brand: null })),
    ...(body.products ?? []).map((item) => ({ key: `p${item.product_id}`, text: item.title, label: null, brand: item.brand || null })),
  ];
}

/** Keyword product search over the ESCI subset. Nothing is fetched until the user searches. */
export function ProductSearch({ client }: { client: Pick<DiscoveryClient, 'searchProducts'> & Partial<Pick<DiscoveryClient, 'suggestProducts'>> }) {
  const [query, setQuery] = useState('');
  const [locale, setLocale] = useState('');
  const [page, setPage] = useState(1);
  const [response, setResponse] = useState<ProductSearchResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [failed, setFailed] = useState(false);
  // The search that was actually sent. Paging, a locale change and Retry repeat this one, not whatever has since been typed.
  const [attempt, setAttempt] = useState<Attempt | null>(null);
  const latest = useRef(0);
  const resultsRef = useRef<HTMLDivElement>(null);
  const focusResults = useRef(false);
  const [options, setOptions] = useState<Option[]>([]);
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(-1);
  const listId = useId();
  const optionId = (index: number) => `${listId}-option-${index}`;
  // Read through refs so a new client object or a locale change does not restart the debounce.
  const clientRef = useRef(client); clientRef.current = client;
  const localeRef = useRef(locale); localeRef.current = locale;
  // The text a selection put in the box: it is an answer already chosen, so it must not fetch suggestions again.
  const chosen = useRef<string | null>(null);
  const cancelSuggest = useRef<() => void>(() => undefined);

  async function run(next: Attempt, { moveFocus = false } = {}) {
    // A slower, older request must not overwrite the answer to a newer one.
    const id = ++latest.current;
    focusResults.current = moveFocus;
    setAttempt(next); setLoading(true); setFailed(false);
    try {
      const body = await client.searchProducts({ query: next.text, page: next.page, page_size: PAGE_SIZE, ...(next.locale ? { locale: next.locale } : {}) });
      if (id !== latest.current) return;
      setResponse(body); setPage(next.page);
    } catch (error) {
      if (id !== latest.current) return;
      // A sign-in problem is shown by the page-level notice, not as "unavailable".
      focusResults.current = false; setFailed(!authFailureOf(error));
    } finally { if (id === latest.current) setLoading(false); }
  }
  // After paging, put keyboard focus on the new results; the pager button the user pressed may now be disabled.
  useEffect(() => {
    if (focusResults.current && response) { focusResults.current = false; resultsRef.current?.focus(); }
  }, [response]);

  // Debounced type-ahead. The cleanup cancels the timer and aborts the request, so the newest typing always wins.
  useEffect(() => {
    if (chosen.current !== null && chosen.current === query) return;
    chosen.current = null;
    const text = query.trim();
    if (text.length < SUGGEST_MIN_CHARS || !clientRef.current.suggestProducts) { setOptions([]); setOpen(false); setActive(-1); return; }
    const controller = new AbortController();
    const timer = setTimeout(async () => {
      try {
        const body = await clientRef.current.suggestProducts!({ query: text, ...(localeRef.current ? { locale: localeRef.current } : {}) }, controller.signal);
        if (controller.signal.aborted) return;
        const next = optionsOf(body);
        setOptions(next); setActive(-1); setOpen(next.length > 0);
      } catch {
        // Suggestions are a convenience: a failure shows nothing and search keeps working.
        if (!controller.signal.aborted) { setOptions([]); setOpen(false); setActive(-1); }
      }
    }, SUGGEST_DELAY_MS);
    const cancel = () => { clearTimeout(timer); controller.abort(); };
    cancelSuggest.current = cancel;
    return cancel;
  }, [query]);

  function closeList() { setOpen(false); setActive(-1); }
  function submit() { const text = query.trim(); cancelSuggest.current(); closeList(); if (text) void run({ text, page: 1, locale }); }
  function choose(option: Option) {
    chosen.current = option.text; cancelSuggest.current(); closeList();
    setQuery(option.text);
    const text = option.text.trim();
    if (text) void run({ text, page: 1, locale });
  }
  function goToPage(nextPage: number) { if (attempt) void run({ ...attempt, page: nextPage }, { moveFocus: true }); }
  function changeLocale(next: string) {
    setLocale(next);
    if (response && attempt) void run({ text: attempt.text, page: 1, locale: next });
  }
  function onKeyDown(event: KeyboardEvent<HTMLInputElement>) {
    const count = options.length;
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      if (!count) return;
      event.preventDefault();
      const down = event.key === 'ArrowDown';
      if (down && !open) { setOpen(true); setActive(0); return; }
      setOpen(true);
      setActive(down ? (active + 1) % count : active <= 0 ? count - 1 : active - 1);
    } else if (event.key === 'Enter') {
      if (open && options[active]) { event.preventDefault(); choose(options[active]); } else submit();
    } else if (event.key === 'Escape') {
      if (open) { event.preventDefault(); closeList(); } else setQuery('');
    } else if (event.key === 'Tab') closeList();
  }
  const listOpen = open && options.length > 0;

  const total = response?.total_matches ?? 0;
  const pageCount = Math.max(1, Math.ceil(total / PAGE_SIZE));
  const message = failed ? 'Product search is unavailable right now. Try again in a moment.' : response?.error?.message ?? null;
  const showResults = response !== null && !message;

  return <section className="product-search" aria-label="Product search">
    <p className="eyebrow">PRODUCT CATALOG</p>
    <h2>Search products</h2>
    <div className="search-panel">
      <div className="search-row"><Package size={21} aria-hidden="true" /><label className="sr-only" htmlFor="product-query">Search products</label><input id="product-query" autoComplete="off" role="combobox" aria-autocomplete="list" aria-expanded={listOpen} aria-controls={listId} aria-activedescendant={listOpen && active >= 0 ? optionId(active) : undefined} value={query} onChange={(event) => setQuery(event.target.value)} onKeyDown={onKeyDown} onBlur={closeList} placeholder="Try a product, brand, or color" /><button type="button" onClick={submit} disabled={loading || !query.trim()}>{loading ? 'Searching' : 'Search'}</button></div>
      <ul className="suggest-list" role="listbox" id={listId} aria-label="Suggestions" hidden={!listOpen}>{options.map((option, index) => <li key={option.key} id={optionId(index)} role="option" aria-selected={index === active} className={index === active ? 'suggest-option active' : 'suggest-option'} onMouseDown={(event) => event.preventDefault()} onClick={() => choose(option)}><span className="suggest-text">{option.text}</span>{option.label && <span className="suggest-kind">{option.label}</span>}{option.brand && <span className="suggest-brand">{option.brand}</span>}</li>)}</ul>
      <div className="sr-only" aria-live="polite">{listOpen ? `${options.length} ${options.length === 1 ? 'suggestion' : 'suggestions'} available` : ''}</div>
      <div className="filter-row"><label>Product locale<select aria-label="Product locale" value={locale} onChange={(event) => changeLocale(event.target.value)}>{LOCALES.map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></label></div>
    </div>
    {message && <div className="notice error" role="alert"><AlertCircle size={17} aria-hidden="true" /><span>{message}</span><button type="button" onClick={() => attempt && void run(attempt)}>Retry</button></div>}
    {/* Always mounted, so a screen reader hears each change; it holds only the short summary, never the result list. */}
    <div className="product-status" role="status" aria-live="polite">
      {loading ? <p className="eyebrow">Searching products…</p> : showResults && <>
        <p className="eyebrow">{total.toLocaleString()} {total === 1 ? 'product' : 'products'}</p>
        {response.match === 'any' && total > 0 && <p className="product-meta">Few products matched closely, so these match some of the words.</p>}
      </>}
    </div>
    {showResults && <div ref={resultsRef} role="region" aria-label="Product results" aria-busy={loading} tabIndex={-1}>
      {response.results.length === 0 ? <div className="state-panel"><Search size={25} aria-hidden="true" /><p>No products matched that search.</p><small>Try fewer or different words.</small></div> : <ol className="product-list">{response.results.map((item) => <li className="product" key={item.product_id}><span className="product-rank" aria-hidden="true">{String(item.rank).padStart(2, '0')}</span><div><h3>{item.title}</h3>{(item.brand || item.color) && <p className="product-meta">{[item.brand, item.color].filter(Boolean).join(' · ')}</p>}{item.snippet && <p className="product-snippet">{item.snippet}</p>}</div></li>)}</ol>}
      <nav className="pagination" aria-label="Product result pages"><button type="button" aria-label="Previous products page" onClick={() => goToPage(page - 1)} disabled={page <= 1 || loading}><ChevronLeft size={18} aria-hidden="true" /></button><span>Page {page} of {pageCount}</span><button type="button" aria-label="Next products page" onClick={() => goToPage(page + 1)} disabled={page >= pageCount || loading}><ChevronRight size={18} aria-hidden="true" /></button></nav>
    </div>}
  </section>;
}
