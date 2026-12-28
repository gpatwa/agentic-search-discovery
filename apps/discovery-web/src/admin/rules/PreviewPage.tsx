import { useEffect, useRef, useState, type FormEvent } from 'react';
import { useSearchParams } from 'react-router';
import { errorMessage } from '../api/errors';
import type { PreviewResponse, ProductResult, ProductSearchResponse } from '../api/types';
import { priceLimitText } from '../../priceLimit';
import { ErrorNotice, Loading, PageHeader } from '../components';
import { useAdmin, useLoad } from '../context';
import './rules.css';

function movement(product: ProductResult, index: number, without: ProductResult[]): string | null {
  const before = without.findIndex((other) => other.product_id === product.product_id);
  if (before === -1) return 'New in top results';
  if (before > index) return `Pinned/moved up ${before - index}`;
  if (before < index) return `Moved down ${index - before}`;
  return null;
}

function Column({ heading, response, compare, ruleNames }: { heading: string; response: ProductSearchResponse; compare?: ProductResult[]; ruleNames: Map<string, string> }) {
  const withMerch = compare !== undefined;
  return <section aria-labelledby={`preview-${withMerch ? 'with' : 'without'}`}>
    <h2 id={`preview-${withMerch ? 'with' : 'without'}`}>{heading}</h2>
    <p className="rules-meta">{response.total_matches} {response.total_matches === 1 ? 'match' : 'matches'}</p>
    {response.error && <ErrorNotice message={`Search error: ${response.error.message}`} />}
    {response.results.length === 0 && !response.error && <p className="rules-meta">No results.</p>}
    <ol className="rules-list">
      {response.results.map((product, index) => {
        const note = compare ? movement(product, index, compare) : null;
        return <li key={product.product_id}>
          <span className="rules-title">{index + 1}. {product.title}</span>
          <span className="rules-mono">{product.product_id}</span>
          <span className="rules-meta">{product.brand}</span>
          {note && <span><span className="admin-badge good">{note}</span></span>}
        </li>;
      })}
    </ol>
    {withMerch && <>
      {response.applied_rules.length > 0 && <p className="rules-meta">Rules applied: {response.applied_rules.map((id) => ruleNames.get(id) ?? id).join(', ')}</p>}
      {response.applied_rules.length === 0 && <p className="rules-meta">No rules applied.</p>}
      {response.expanded_queries.length > 0 && <p className="rules-meta">Synonyms used: {response.expanded_queries.join(', ')}</p>}
      {response.rewritten_query && <p className="rules-meta">No results; searched for the approved rewrite “{response.rewritten_query}” instead.</p>}
    </>}
  </section>;
}

export function PreviewPage() {
  const { client } = useAdmin();
  const [params, setParams] = useSearchParams();
  const initial = params.get('query') ?? '';
  const [query, setQuery] = useState(initial);
  const [locale, setLocale] = useState('');
  const [pageSize, setPageSize] = useState('10');
  const [result, setResult] = useState<PreviewResponse | null>(null);
  const [ranQuery, setRanQuery] = useState('');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [missing, setMissing] = useState(false);
  const latest = useRef(0);
  const rules = useLoad((c) => c.listRules());
  const ruleNames = new Map((rules.data ?? []).map((rule) => [rule.rule_id, rule.name]));

  const run = async (text: string) => {
    const id = ++latest.current;
    setLoading(true);
    setError(null);
    try {
      const answer = await client.preview({ query: text, ...(locale.trim() ? { locale: locale.trim() } : {}), page_size: Number(pageSize) });
      if (latest.current !== id) return;
      setResult(answer);
      setRanQuery(text);
    } catch (failure) {
      if (latest.current === id) setError(errorMessage(failure));
    } finally {
      if (latest.current === id) setLoading(false);
    }
  };

  useEffect(() => {
    if (initial.trim()) void run(initial.trim());
    return () => { latest.current += 1; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const submit = (event: FormEvent) => {
    event.preventDefault();
    const text = query.trim();
    if (!text) { setMissing(true); document.getElementById('preview-query')?.focus(); return; }
    setMissing(false);
    setParams({ query: text });
    void run(text);
  };

  const without = result?.without_merchandising.results ?? [];
  const withResults = result?.with_merchandising.results ?? [];
  const understood = result?.with_merchandising.understood;
  const gone = without.filter((product) => !withResults.some((other) => other.product_id === product.product_id));

  return <>
    <PageHeader title="Preview a query"
      description="Shows the same search without and with your saved synonyms and rules. Preview searches are not counted in analytics." />
    <form className="admin-panel rules-section" noValidate onSubmit={submit} aria-label="Preview a query">
      <div className="rules-preview-form">
        <div className="admin-field">
          <label htmlFor="preview-query">Query</label>
          <input id="preview-query" type="text" value={query} required aria-invalid={missing} aria-describedby={missing ? 'preview-query-error' : undefined}
            onChange={(e) => setQuery(e.target.value)} />
          {missing && <p className="admin-field-error" id="preview-query-error">Enter a query to preview.</p>}
        </div>
        <div className="admin-field">
          <label htmlFor="preview-locale">Locale (optional)</label>
          <input id="preview-locale" type="text" value={locale} onChange={(e) => setLocale(e.target.value)} />
        </div>
        <div className="admin-field">
          <label htmlFor="preview-size">Results to show</label>
          <select id="preview-size" value={pageSize} onChange={(e) => setPageSize(e.target.value)}>
            <option value="10">10</option><option value="20">20</option><option value="50">50</option>
          </select>
        </div>
        <button type="submit" className="admin-button" disabled={loading}>Preview</button>
      </div>
    </form>
    <div aria-live="polite" aria-label="Preview results">
      {error && <ErrorNotice message={error} />}
      {loading && <Loading label="Running preview…" />}
      {result && !loading && <>
        <p className="rules-summary-line">Results for “{ranQuery}”</p>
        {result.with_merchandising.corrected_query && <p className="rules-meta">Spelling corrected to “{result.with_merchandising.corrected_query}”.</p>}
        {result.with_merchandising.price_limit && <p className="rules-meta">Price limit read from the search: {priceLimitText(result.with_merchandising.price_limit, String)}.</p>}
        {understood && <p className="rules-meta">Understood as: {understood.types.map((type) => type.value).join(', ')}</p>}
        <div className="rules-columns">
          <div>
            <Column heading="Without merchandising" response={result.without_merchandising} ruleNames={ruleNames} />
            {gone.length > 0 && <p className="rules-meta">Hidden or pushed out: {gone.map((product) => `${product.title} (${product.product_id})`).join(', ')}</p>}
          </div>
          <Column heading="With merchandising" response={result.with_merchandising} compare={without} ruleNames={ruleNames} />
        </div>
      </>}
    </div>
  </>;
}
