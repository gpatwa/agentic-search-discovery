import * as Tabs from '@radix-ui/react-tabs';
import { useState } from 'react';
import { Link, useSearchParams } from 'react-router';
import { formatDateTime, formatPercent, EmptyState, ErrorNotice, Loading, PageHeader } from '../components';
import { useLoad } from '../context';
import './analytics.css';

type TabId = 'top' | 'zero' | 'low';
const TABS: { id: TabId; label: string }[] = [
  { id: 'top', label: 'Top queries' },
  { id: 'zero', label: 'Zero-result queries' },
  { id: 'low', label: 'Low engagement' },
];
const PERIODS = [{ days: 7, label: 'Last 7 days' }, { days: 30, label: 'Last 30 days' }, { days: 90, label: 'Last 90 days' }];
const ROWS = [10, 20, 50];

const number = (value: number) => value.toLocaleString();
const valueOr = (value: number | null) => (value === null ? '—' : number(Math.round(value)));

function Stat({ label, value, note }: { label: string; value: string; note?: string }) {
  return <div className="analytics-stat">
    <dt>{label}</dt>
    <dd><span className="analytics-value">{value}</span>{note && <span className="analytics-note">{note}</span>}</dd>
  </div>;
}

function SummaryBlock({ days }: { days: number }) {
  const { data, error, loading, reload } = useLoad((client) => client.summary(days), [days]);
  if (loading && !data) return <Loading label="Loading summary…" />;
  if (error) return <ErrorNotice message={error} onRetry={reload} />;
  if (!data) return null;
  const latency = data.latency_p50_ms === null && data.latency_p95_ms === null
    ? '—'
    : `${valueOr(data.latency_p50_ms)} / ${valueOr(data.latency_p95_ms)} ms`;
  return <section aria-label="Summary">
    <dl className="analytics-stats">
      <Stat label="Searches" value={number(data.searches)} />
      <Stat label="Unique queries" value={number(data.unique_queries)} />
      <Stat label="Zero-result rate" value={formatPercent(data.zero_result_rate)} note={`${number(data.zero_result_searches)} searches`} />
      <Stat label="Rescued by rewrites" value={number(data.rescued_searches)} />
      <Stat label="Click-through rate" value={formatPercent(data.click_through_rate)} note={`${number(data.clicked_searches)} searches with a click`} />
      <Stat label="Conversion rate" value={formatPercent(data.conversion_rate)} note={`${number(data.purchase_searches)} searches with a purchase`} />
      <Stat label="Latency (median / p95)" value={latency} />
      <Stat label="Searches without the model" value={number(data.keyword_only_searches)} />
    </dl>
    {data.clicked_searches === 0 && <p className="admin-help">
      Click and conversion numbers need your shop to send events (POST /v1/catalog/events). Until it does, they stay at zero.
    </p>}
  </section>;
}

function RowLinks({ query }: { query: string }) {
  const encoded = encodeURIComponent(query);
  return <span className="analytics-links">
    <Link to={`/admin/rules/new?query=${encoded}`} aria-label={`Create a rule for ${query}`}>Create a rule</Link>
    <Link to={`/admin/synonyms?tab=rewrites&query=${encoded}`} aria-label={`Suggest a rewrite for ${query}`}>Suggest a rewrite</Link>
  </span>;
}

function QueryTab({ kind, days, limit }: { kind: 'top' | 'zero'; days: number; limit: number }) {
  const { data, error, loading, reload } = useLoad(
    (client) => (kind === 'top' ? client.topQueries({ days, limit }) : client.zeroResultQueries({ days, limit })),
    [kind, days, limit],
  );
  if (loading && !data) return <Loading label="Loading queries…" />;
  if (error) return <ErrorNotice message={error} onRetry={reload} />;
  if (!data) return null;
  if (data.queries.length === 0) return <EmptyState>No searches in this period yet. Searches made with this account's keys show up here; try a longer period or run a search.</EmptyState>;
  const caption = kind === 'top' ? 'Most frequent searches' : 'Searches that found nothing';
  return <div className="admin-table-wrap">
    <table className="admin-table">
      <caption>{caption}</caption>
      <thead><tr>
        <th scope="col">Query</th><th scope="col" className="number">Searches</th><th scope="col" className="number">Zero-result searches</th>
        <th scope="col" className="number">Avg. results</th><th scope="col">Last searched</th><th scope="col">Actions</th>
      </tr></thead>
      <tbody>{data.queries.map((row) => <tr key={row.query}>
        <th scope="row">{row.query}</th>
        <td className="number">{number(row.searches)}</td>
        <td className="number">{number(row.zero_result_searches)}</td>
        <td className="number">{row.average_results.toLocaleString(undefined, { maximumFractionDigits: 1 })}</td>
        <td>{formatDateTime(row.last_searched)}</td>
        <td><RowLinks query={row.query} /></td>
      </tr>)}</tbody>
    </table>
  </div>;
}

function LowEngagementTab({ days, limit }: { days: number; limit: number }) {
  const [text, setText] = useState('5');
  const parsed = Number(text);
  const minSearches = Number.isInteger(parsed) && parsed >= 1 ? parsed : 5;
  const { data, error, loading, reload } = useLoad(
    (client) => client.lowEngagementQueries({ days, limit, minSearches }),
    [days, limit, minSearches],
  );
  return <div>
    <div className="admin-field analytics-tab-controls">
      <label htmlFor="analytics-min-searches">Minimum searches</label>
      <input id="analytics-min-searches" type="number" min={1} step={1} inputMode="numeric" value={text}
        onChange={(event) => setText(event.target.value)} aria-describedby="analytics-min-help" />
      <p id="analytics-min-help" className="admin-help">Only queries searched at least this many times are listed.</p>
    </div>
    {loading && !data ? <Loading label="Loading queries…" />
      : error ? <ErrorNotice message={error} onRetry={reload} />
        : data && data.queries.length === 0 ? <EmptyState>No searches in this period yet. Searches made with this account's keys show up here; try a longer period or run a search.</EmptyState>
          : data && <div className="admin-table-wrap">
            <table className="admin-table">
              <caption>Searches that get few clicks</caption>
              <thead><tr>
                <th scope="col">Query</th><th scope="col" className="number">Searches</th><th scope="col" className="number">Clicked</th>
                <th scope="col" className="number">Click-through</th><th scope="col">Actions</th>
              </tr></thead>
              <tbody>{data.queries.map((row) => <tr key={row.query}>
                <th scope="row">{row.query}</th>
                <td className="number">{number(row.searches)}</td>
                <td className="number">{number(row.clicked_searches)}</td>
                <td className="number">{formatPercent(row.click_through_rate)}</td>
                <td><RowLinks query={row.query} /></td>
              </tr>)}</tbody>
            </table>
          </div>}
  </div>;
}

export function AnalyticsPage() {
  const [params, setParams] = useSearchParams();
  const daysParam = Number(params.get('days'));
  const days = PERIODS.some((period) => period.days === daysParam) ? daysParam : 7;
  const tabParam = params.get('tab');
  const tab: TabId = TABS.some((entry) => entry.id === tabParam) ? (tabParam as TabId) : 'top';
  const [limit, setLimit] = useState(10);

  const update = (name: string, value: string) => {
    const next = new URLSearchParams(params);
    next.set(name, value);
    setParams(next, { replace: true });
  };

  return <div>
    <PageHeader title="Search analytics"
      description="What shoppers search for, what finds nothing, and what gets clicked. Use it to decide which rules and rewrites to add." />
    <form className="analytics-controls" onSubmit={(event) => event.preventDefault()}>
      <div className="admin-field">
        <label htmlFor="analytics-days">Period</label>
        <select id="analytics-days" value={days} onChange={(event) => update('days', event.target.value)}>
          {PERIODS.map((period) => <option key={period.days} value={period.days}>{period.label}</option>)}
        </select>
      </div>
      <div className="admin-field">
        <label htmlFor="analytics-rows">Rows</label>
        <select id="analytics-rows" value={limit} onChange={(event) => setLimit(Number(event.target.value))}>
          {ROWS.map((rows) => <option key={rows} value={rows}>{rows}</option>)}
        </select>
      </div>
    </form>
    <SummaryBlock days={days} />
    <Tabs.Root value={tab} onValueChange={(value) => update('tab', value)}>
      <Tabs.List className="admin-tabs-list" aria-label="Query lists">
        {TABS.map((entry) => <Tabs.Trigger key={entry.id} value={entry.id} className="admin-tab">{entry.label}</Tabs.Trigger>)}
      </Tabs.List>
      <Tabs.Content value="top"><QueryTab kind="top" days={days} limit={limit} /></Tabs.Content>
      <Tabs.Content value="zero"><QueryTab kind="zero" days={days} limit={limit} /></Tabs.Content>
      <Tabs.Content value="low"><LowEngagementTab days={days} limit={limit} /></Tabs.Content>
    </Tabs.Root>
  </div>;
}
