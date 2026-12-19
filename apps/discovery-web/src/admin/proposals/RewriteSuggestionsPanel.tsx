import * as Switch from '@radix-ui/react-switch';
import { useEffect, useRef, useState } from 'react';
import { errorMessage } from '../api/errors';
import type { RewriteSuggestionStatus } from '../api/types';
import { ErrorNotice, Loading, formatDateTime } from '../components';
import { useAdmin, useLoad } from '../context';
import '../suggestions/suggestions.css';

const POLL_MS = 3000;

const everyText = (seconds: number): string => {
  if (seconds >= 3600) {
    const hours = Math.round(seconds / 3600);
    return `Every ${hours} ${hours === 1 ? 'hour' : 'hours'}`;
  }
  const minutes = Math.max(1, Math.round(seconds / 60));
  return `Every ${minutes} ${minutes === 1 ? 'minute' : 'minutes'}`;
};

const scheduleText = (status: RewriteSuggestionStatus): string =>
  status.automatic ? everyText(status.interval_seconds) : 'Automatic runs are off on this server';

export function RewriteSuggestionsPanel({ onRunFinished }: { onRunFinished: () => void }) {
  const { client, notify } = useAdmin();
  const { data, error, loading, reload } = useLoad((api) => api.rewriteSuggestionStatus());
  const [status, setStatus] = useState<RewriteSuggestionStatus | null>(null);
  const [saving, setSaving] = useState(false);
  const [toggleError, setToggleError] = useState<string | null>(null);
  const [starting, setStarting] = useState(false);
  const [runError, setRunError] = useState<string | null>(null);
  const [pollError, setPollError] = useState<string | null>(null);
  const previous = useRef<RewriteSuggestionStatus['state'] | null>(null);
  const finished = useRef(onRunFinished);
  finished.current = onRunFinished;

  useEffect(() => { if (data) setStatus(data); }, [data]);

  const running = status?.state === 'running';
  useEffect(() => {
    const state = status?.state ?? null;
    if (previous.current === 'running' && state !== null && state !== 'running') finished.current();
    previous.current = state;
  }, [status?.state]);

  useEffect(() => {
    if (!running) return;
    let current = true;
    const timer = setInterval(() => {
      client.rewriteSuggestionStatus().then(
        (next) => { if (current) { setStatus(next); setPollError(null); } },
        (failure: unknown) => { if (current) setPollError(errorMessage(failure)); },
      );
    }, POLL_MS);
    return () => { current = false; clearInterval(timer); };
  }, [client, running]);

  async function toggle(enabled: boolean) {
    setSaving(true); setToggleError(null);
    try {
      setStatus(await client.setRewriteSuggestions(enabled));
      notify(enabled ? 'Automatic rewrite suggestions turned on' : 'Automatic rewrite suggestions turned off');
    } catch (failure) {
      setToggleError(errorMessage(failure));
    } finally { setSaving(false); }
  }

  async function runNow() {
    setStarting(true); setRunError(null);
    try {
      setStatus(await client.runRewriteSuggestions());
      notify('Run started. New proposals appear here when it finishes.');
    } catch (failure) {
      setRunError(errorMessage(failure));
    } finally { setStarting(false); }
  }

  const counts = status?.counts ?? null;
  return <section className="admin-panel" aria-labelledby="rw-auto-title">
    <h2 id="rw-auto-title">Automatic rewrite suggestions</h2>
    <p className="admin-help">For searches that found nothing, a model proposes other wordings that do find products. Proposals wait here until you approve them; nothing changes search before that.</p>
    {loading && !status && <Loading label="Loading status…" />}
    {error && !status && <ErrorNotice message={error} onRetry={reload} />}
    {/* Always present, so assistive technology announces the state when it changes. */}
    <div aria-live="polite" className="admin-status-note">
      {status?.available && status.state === 'running' && <p>Looking for rewrites now…</p>}
      {status?.available && status.state === 'failed' && <p>The last run failed ({status.last_error ?? 'unknown error'}).</p>}
      {status?.available && status.state === 'interrupted' && <p>The last run stopped before finishing; it will be retried.</p>}
    </div>
    {status && <>
      <p className="admin-help">When on, the text of your shop's zero-result searches is sent to the model configured on this server ({status.provider ?? 'none configured'}). Searches that look like emails, phone numbers, card numbers or web addresses are never sent.</p>
      <div className="admin-switch-row">
        <Switch.Root id="rw-auto-switch" className="admin-switch" aria-label="Suggest rewrites with a model" checked={status.enabled} disabled={!status.available || saving}
          onCheckedChange={(next) => { void toggle(next); }}>
          <Switch.Thumb className="admin-switch-thumb" />
        </Switch.Root>
        <label htmlFor="rw-auto-switch">Suggest rewrites with a model</label>
      </div>
      {!status.available && <p className="admin-help">No model is configured on this server, so this is off. The operator sets DISCOVERY_REWRITE_PROVIDER to turn it on.</p>}
      {status.available && <>
        <dl className="admin-status-list">
          <dt>Schedule</dt><dd>{scheduleText(status)}</dd>
          <dt>Last run</dt><dd>{status.last_run_finished_at ? formatDateTime(status.last_run_finished_at) : 'Not run yet'}</dd>
          {status.automatic && status.enabled && status.next_run_at && <><dt>Next run</dt><dd>{formatDateTime(status.next_run_at)}</dd></>}
          <dt>Waiting for review</dt><dd>{status.pending} of {status.max_pending}</dd>
        </dl>
        {status.pending >= status.max_pending && <p className="admin-status-note">The review queue is full; new suggestions wait until you approve or reject some.</p>}
        {counts && <>
          <h3>Last run</h3>
          <dl className="admin-status-list">
            <dt>Zero-result searches checked</dt><dd>{counts.queries_seen}</dd>
            <dt>Skipped as private</dt><dd>{counts.private_dropped}</dd>
            <dt>Already proposed</dt><dd>{counts.skipped_existing}</dd>
            <dt>Now find products</dt><dd>{counts.skipped_now_found}</dd>
            <dt>Model failures</dt><dd>{counts.provider_failures}</dd>
            <dt>Candidates checked</dt><dd>{counts.candidates}</dd>
            <dt>Proposed</dt><dd>{counts.suggested}</dd>
            <dt>Failed checks</dt><dd>{counts.search_failures}</dd>
          </dl>
        </>}
        {status.enabled && <button type="button" className="admin-button" onClick={() => { void runNow(); }} disabled={starting || running}>
          {starting ? 'Starting…' : 'Run now'}</button>}
      </>}
    </>}
    {toggleError && <ErrorNotice message={toggleError} />}
    {runError && <ErrorNotice message={runError} />}
    {pollError && <ErrorNotice message={pollError} />}
  </section>;
}
