import { useEffect, useRef, useState, type FormEvent } from 'react';
import { Link } from 'react-router';
import { errorMessage } from '../api/errors';
import type { AvailableAttribute, RebuildJob, SearchableAttributes } from '../api/types';
import { EmptyState, ErrorNotice, Loading, PageHeader } from '../components';
import { useAdmin, useLoad } from '../context';
import './attributes.css';

const MAX_KEYS = 20; // the server's limit (services/discovery-api/app/engine/types.py)
const POLL_MS = 2000;
const EXAMPLE_CHARS = 40; // a value can be 255 long

const short = (text: string) => (text.length > EXAMPLE_CHARS ? `${text.slice(0, EXAMPLE_CHARS)}…` : text);
const count = (value: number) => value.toLocaleString('en-GB');
const active = (job: RebuildJob | null) => job?.status === 'queued' || job?.status === 'running';

export function AttributesPage() {
  const settings = useLoad((c) => c.searchableAttributes());
  return <>
    <PageHeader title="Searchable attributes"
      description="Keyword search looks in the title, brand, color, bullets and description. Choose which text attributes it also looks in." />
    {settings.error && <ErrorNotice message={settings.error} onRetry={settings.reload} />}
    {!settings.data && settings.loading && <Loading label="Loading attributes…" />}
    {settings.data && <>
      <RebuildNotice keys={settings.data.needs_reindex} onDone={settings.reload} />
      <Chooser data={settings.data} onSaved={settings.reload} />
    </>}
  </>;
}

function Chooser({ data, onSaved }: { data: SearchableAttributes; onSaved(): void }) {
  const { client, notify } = useAdmin();
  const [selected, setSelected] = useState(() => new Set(data.keys));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const saved = data.keys.join();
  // A new saved list replaces the ticks; reloading the same one (after a rebuild) keeps unsaved changes.
  useEffect(() => { setSelected(new Set(data.keys)); }, [saved]); // eslint-disable-line react-hooks/exhaustive-deps

  const found = new Set(data.available.map((item) => item.key));
  const missing = data.keys.filter((key) => !found.has(key));
  const groups: [string, AvailableAttribute[]][] = [
    ['Searched by default', data.available.filter((item) => item.default)],
    ['Other fields found', data.available.filter((item) => !item.default)],
  ];
  const tooMany = selected.size > MAX_KEYS;

  const toggle = (key: string, on: boolean) => setSelected((before) => {
    const next = new Set(before);
    if (on) next.add(key); else next.delete(key);
    return next;
  });

  async function save(keys: string[] | null) {
    setBusy(true);
    setError(null);
    try {
      await client.setSearchableAttributes(keys);
      notify(keys ? 'Searchable attributes saved.' : 'Using the default list.');
      onSaved();
    } catch (failure) {
      setError(errorMessage(failure));
    }
    setBusy(false);
  }

  const submit = (event: FormEvent) => { event.preventDefault(); if (!busy && !tooMany) void save([...selected]); };

  const row = (key: string, isDefault: boolean, detail: string) => <li key={key}>
    <label className="attributes-row">
      <input type="checkbox" checked={selected.has(key)} onChange={(event) => toggle(key, event.target.checked)} aria-describedby={`attribute-${key}`} />
      <code>{key}</code>
      {isDefault && <span className="admin-badge">Default</span>}
    </label>
    <p id={`attribute-${key}`} className="admin-help">{detail}</p>
  </li>;

  return <form className="admin-panel" onSubmit={submit}>
    <p>{data.mode === 'custom' ? 'Using your custom list.' : 'Using the default list.'}</p>
    {data.available.length === 0 && <EmptyState>
      No text attributes found in your catalogue yet. <Link to="/admin/import">Import products</Link>
    </EmptyState>}
    {groups.map(([title, items]) => items.length > 0 && <fieldset key={title} className="attributes-group">
      <legend>{title}</legend>
      <ul>{items.map((item) => row(item.key, item.default, [
        `In ${count(item.products)} of ${count(data.products)} products`,
        `${count(item.values)} distinct ${item.values === 1 ? 'value' : 'values'}`,
        ...(item.examples.length ? [`For example: ${item.examples.map(short).join(', ')}`] : []),
      ].join(' · ')))}</ul>
    </fieldset>)}
    {missing.length > 0 && <fieldset className="attributes-group">
      <legend>Saved, not found in your catalogue</legend>
      <ul>{missing.map((key) => row(key, data.default_keys.includes(key), 'No product has it as a text attribute yet.'))}</ul>
    </fieldset>}
    <p className="admin-help">Saving makes this your own list, of up to {MAX_KEYS}: an attribute added later is searched only if you tick it.</p>
    {tooMany && <p className="admin-field-error" role="alert">{selected.size} are ticked. Untick some to save.</p>}
    {error && <ErrorNotice message={error} />}
    <div className="attributes-actions">
      <button type="submit" className="admin-button" disabled={busy || tooMany}>Save</button>
      <button type="button" className="admin-button secondary" disabled={busy || data.mode === 'default'} onClick={() => save(null)}>Use defaults</button>
    </div>
  </form>;
}

/** Shown while chosen attributes wait for a rebuild: starts one and follows it to the end. */
function RebuildNotice({ keys, onDone }: { keys: string[]; onDone(): void }) {
  const { client, notify } = useAdmin();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const shown = useRef(true);
  useEffect(() => {
    shown.current = true;
    return () => { shown.current = false; };
  }, []);

  async function rebuild() {
    setBusy(true);
    setError(null);
    try {
      let { job } = await client.reindex();
      while (job && active(job)) {
        job = await client.rebuildJob(job.job_id);
        if (active(job)) await new Promise((resolve) => setTimeout(resolve, POLL_MS));
        if (!shown.current) return;
      }
      if (job?.status === 'failed') setError(`The rebuild failed${job.error ? `: ${job.error}` : ''}.`);
      else if (job?.status === 'cancelled') setError('The rebuild was cancelled.');
      else {
        if (job) notify('Index rebuilt.');
        onDone();
      }
    } catch (failure) {
      setError(errorMessage(failure));
    }
    setBusy(false);
  }

  if (keys.length === 0) return null;
  return <section className="admin-panel" aria-label="Rebuild needed">
    <p className="attributes-keys">Rebuild the index to search: {keys.join(', ')}.</p>
    {busy && <Loading label="Rebuilding the index…" />}
    {error && <ErrorNotice message={error} />}
    <button type="button" className="admin-button" disabled={busy} onClick={rebuild}>Rebuild index</button>
  </section>;
}
