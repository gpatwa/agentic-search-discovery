import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react';
import { errorMessage } from '../api/errors';
import type { SuggestionStatus } from '../api/types';
import { EmptyState, ErrorNotice, Loading, PageHeader, formatDateTime } from '../components';
import { useAdmin, useLoad } from '../context';
import './suggestions.css';

const POLL_MS = 3000;

const everyText = (seconds: number): string => {
  if (seconds >= 3600) {
    const hours = Math.round(seconds / 3600);
    return `Every ${hours} ${hours === 1 ? 'hour' : 'hours'}`;
  }
  const minutes = Math.max(1, Math.round(seconds / 60));
  return `Every ${minutes} ${minutes === 1 ? 'minute' : 'minutes'}`;
};

function scheduleText(status: SuggestionStatus): string {
  if (!status.available) return 'Mining is not available on this server';
  if (!status.automatic) return 'Automatic mining is off on this server';
  return everyText(status.interval_seconds);
}

export function SuggestionsPage() {
  return <>
    <PageHeader title="Query suggestions"
      description="Search completions are mined from queries that find products. Check when they were last updated and block words you never want shown." />
    <StatusPanel />
    <BlockList />
  </>;
}

function StatusPanel() {
  const { client, notify } = useAdmin();
  const { data, error, loading, reload } = useLoad((api) => api.suggestionStatus());
  const [status, setStatus] = useState<SuggestionStatus | null>(null);
  const [refreshing, setRefreshing] = useState(false);
  const [refreshError, setRefreshError] = useState<string | null>(null);
  const [pollError, setPollError] = useState<string | null>(null);

  useEffect(() => { if (data) setStatus(data); }, [data]);

  const running = status?.state === 'running';
  useEffect(() => {
    if (!running) return;
    let current = true;
    const timer = setInterval(() => {
      client.suggestionStatus().then(
        (next) => { if (current) { setStatus(next); setPollError(null); } },
        (failure: unknown) => { if (current) setPollError(errorMessage(failure)); },
      );
    }, POLL_MS);
    return () => { current = false; clearInterval(timer); };
  }, [client, running]);

  async function refresh() {
    setRefreshing(true); setRefreshError(null);
    try {
      setStatus(await client.refreshSuggestions());
      notify('Mining started. Completions update when it finishes.');
    } catch (failure) {
      setRefreshError(errorMessage(failure));
    } finally { setRefreshing(false); }
  }

  const counts = status?.counts ?? null;
  return <section className="admin-panel" aria-labelledby="sug-status-title">
    <h2 id="sug-status-title">Mining status</h2>
    {loading && !status && <Loading label="Loading status…" />}
    {error && !status && <ErrorNotice message={error} onRetry={reload} />}
    {/* Always present, so assistive technology announces the state when it changes. */}
    <div aria-live="polite" className="admin-status-note">
      {status?.state === 'running' && <p>Mining now…</p>}
      {status?.state === 'failed' && <p>The last run failed ({status.last_error ?? 'unknown error'}). The previous completions are still served.</p>}
      {status?.state === 'interrupted' && <p>The last run stopped before finishing; it will be retried.</p>}
    </div>
    {status && <>
      <dl className="admin-status-list">
        <dt>Last mined</dt><dd>{status.last_mined_at ? formatDateTime(status.last_mined_at) : 'Not mined yet'}</dd>
        <dt>Completions</dt><dd>{status.completions}</dd>
        <dt>Schedule</dt><dd>{scheduleText(status)}</dd>
        {status.available && status.automatic && status.next_run_at && <><dt>Next run</dt><dd>{formatDateTime(status.next_run_at)}</dd></>}
      </dl>
      {counts && <>
        <h3>Last run</h3>
        <dl className="admin-status-list">
          <dt>Candidates checked</dt><dd>{counts.candidates}</dd>
          <dt>Stored</dt><dd>{counts.stored}</dd>
          <dt>Dropped as private</dt><dd>{counts.private_dropped}</dd>
          <dt>Blocked</dt><dd>{counts.blocked}</dd>
          <dt>No longer finding products</dt><dd>{counts.zero_now}</dd>
          <dt>Failed checks</dt><dd>{counts.search_failures}</dd>
        </dl>
      </>}
      {status.available && <button type="button" className="admin-button" onClick={refresh} disabled={refreshing || running}>
        {refreshing ? 'Starting…' : 'Refresh now'}</button>}
    </>}
    {refreshError && <ErrorNotice message={refreshError} />}
    {pollError && <ErrorNotice message={pollError} />}
  </section>;
}

function BlockList() {
  const { client, notify } = useAdmin();
  const { data, error, loading, reload } = useLoad((api) => api.listSuggestionBlocks());
  const [term, setTerm] = useState('');
  const [saving, setSaving] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);
  const [removeError, setRemoveError] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);
  const input = useRef<HTMLInputElement>(null);

  const submit = useCallback(async (event: FormEvent) => {
    event.preventDefault();
    const value = term.trim();
    if (!value) { setFormError('Enter a word or phrase to block.'); input.current?.focus(); return; }
    setSaving(true); setFormError(null);
    try {
      await client.addSuggestionBlock(value);
      notify('Blocked term added');
      setTerm('');
      reload();
    } catch (failure) {
      setFormError(errorMessage(failure));
    } finally { setSaving(false); }
  }, [client, notify, reload, term]);

  async function remove(blockId: string) {
    setBusyId(blockId); setRemoveError(null);
    try {
      await client.deleteSuggestionBlock(blockId);
      notify('Blocked term removed');
      reload();
    } catch (failure) {
      setRemoveError(errorMessage(failure));
    } finally { setBusyId(null); }
  }

  return <>
    <form className="admin-panel" onSubmit={submit} noValidate aria-labelledby="sug-block-title">
      <h2 id="sug-block-title">Blocked words and phrases</h2>
      <p className="admin-help">Completions containing a blocked word or phrase are never shown. Blocking takes effect on the next request; no re-mining needed. Product, brand and category suggestions are not affected.</p>
      <div className="admin-inline-form">
        <div className="admin-field">
          <label htmlFor="sug-block-term">Word or phrase to block</label>
          <input id="sug-block-term" ref={input} value={term} onChange={(event) => setTerm(event.target.value)} autoComplete="off" />
        </div>
        <button type="submit" className="admin-button" disabled={saving}>{saving ? 'Blocking…' : 'Block'}</button>
      </div>
      {formError && <ErrorNotice message={formError} />}
    </form>

    {loading && !data && <Loading label="Loading blocked terms…" />}
    {error && <ErrorNotice message={error} onRetry={reload} />}
    {removeError && <ErrorNotice message={removeError} />}
    {data && (data.length === 0 ? <EmptyState>No blocked terms. Add a word or phrase above to keep it out of completions.</EmptyState> :
      <div className="admin-table-wrap"><table className="admin-table">
        <caption>Blocked terms</caption>
        <thead><tr><th scope="col">Term</th><th scope="col">Added</th><th scope="col">Actions</th></tr></thead>
        <tbody>{data.map((block) => <tr key={block.block_id}>
          <td>{block.term}</td>
          <td>{formatDateTime(block.created_at)}</td>
          <td><button type="button" className="admin-button danger small" aria-label={`Remove "${block.term}"`}
            disabled={busyId === block.block_id} onClick={() => remove(block.block_id)}>Remove</button></td>
        </tr>)}</tbody>
      </table></div>)}
  </>;
}
