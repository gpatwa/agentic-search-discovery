import { useState, type FormEvent } from 'react';
import { Link } from 'react-router';
import { errorMessage } from '../api/errors';
import type { CreatedKey, KeyInfo, KeyKind, Usage } from '../api/types';
import { ConfirmDialog, EmptyState, ErrorNotice, formatDateTime, Loading, Modal, PageHeader } from '../components';
import { useAdmin, useLoad } from '../context';
import './keys.css';

const MAX_ORIGINS = 20;

/** Normalised origins, or a message saying what is wrong. */
export function parseOrigins(text: string): { origins: string[]; error: string | null } {
  const lines = text.split('\n').map((line) => line.trim()).filter(Boolean);
  if (lines.length === 0) return { origins: [], error: 'Enter at least one allowed origin.' };
  if (lines.length > MAX_ORIGINS) return { origins: [], error: `Enter at most ${MAX_ORIGINS} origins.` };
  const origins: string[] = [];
  for (const line of lines) {
    const bad = `"${line}" is not a valid origin. Use https://host or https://host:port, with no path and no wildcard.`;
    if (line.includes('*')) return { origins: [], error: bad };
    let url: URL;
    try { url = new URL(line); } catch { return { origins: [], error: bad }; }
    const local = url.hostname === 'localhost' || url.hostname === '127.0.0.1';
    const schemeOk = url.protocol === 'https:' || (url.protocol === 'http:' && local);
    if (!schemeOk || (url.pathname !== '/' && url.pathname !== '') || url.search || url.hash || url.username || url.password) {
      return { origins: [], error: schemeOk ? bad : `"${line}" must use https:// (http:// is allowed only for localhost and 127.0.0.1).` };
    }
    if (!origins.includes(url.origin)) origins.push(url.origin);
  }
  return { origins, error: null };
}

function Capped({ label, value, max }: { label: string; value: number; max: number | null }) {
  if (max === null) return <div><dt>{label}</dt><dd>{value.toLocaleString()} (no limit)</dd></div>;
  const ratio = max > 0 ? value / max : 1;
  return <div>
    <dt>{label}</dt>
    <dd>
      {value.toLocaleString()} of {max.toLocaleString()}
      {ratio >= 0.8 && <> <span className="admin-badge warn">{ratio >= 1 ? 'Limit reached' : 'Near limit'}</span></>}
      <meter className="keys-meter" min={0} max={max} value={Math.min(value, max)} aria-label={`${label}: ${value} of ${max}`} />
    </dd>
  </div>;
}

function UsagePanel({ usage }: { usage: Usage }) {
  return <section className="admin-panel" aria-labelledby="keys-usage-title">
    <h2 id="keys-usage-title">Usage</h2>
    <dl className="keys-usage">
      <div><dt>Plan</dt><dd>{usage.plan === 'free' ? 'Free' : 'Usage'}</dd></div>
      <div><dt>Month</dt><dd>{usage.month}</dd></div>
      <Capped label="Searches this month" value={usage.searches} max={usage.limits.max_searches_per_month} />
      <Capped label="Products" value={usage.products} max={usage.limits.max_products} />
      <div><dt>Events this month</dt><dd>{usage.events.toLocaleString()}</dd></div>
    </dl>
    <p className="admin-help">Counters reset on {formatDateTime(usage.resets_at)}</p>
    {usage.products === 0 && <p>No products yet. <Link to="/admin/import">Import products</Link> from a CSV or JSON file.</p>}
  </section>;
}

export function KeysPage() {
  const { client, keyHint, signOut, notify } = useAdmin();
  const usage = useLoad((c) => c.usage());
  const keys = useLoad((c) => c.listKeys());

  const [kind, setKind] = useState<KeyKind>('secret');
  const [originsText, setOriginsText] = useState('');
  const [originsError, setOriginsError] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);
  const [createError, setCreateError] = useState<string | null>(null);
  const [created, setCreated] = useState<CreatedKey | null>(null);
  const [copyStatus, setCopyStatus] = useState('');

  const [revoking, setRevoking] = useState<KeyInfo | null>(null);
  const [revokeBusy, setRevokeBusy] = useState(false);
  const [revokeError, setRevokeError] = useState<string | null>(null);

  async function create(event: FormEvent) {
    event.preventDefault();
    if (creating) return;
    setCreateError(null);
    let request: Parameters<typeof client.createKey>[0] = { kind: 'secret' };
    if (kind === 'public') {
      const parsed = parseOrigins(originsText);
      setOriginsError(parsed.error);
      if (parsed.error) return;
      request = { kind: 'public', allowed_origins: parsed.origins };
    } else {
      setOriginsError(null);
    }
    setCreating(true);
    try {
      const result = await client.createKey(request);
      setCopyStatus('');
      setCreated(result);
      setOriginsText('');
    } catch (error) {
      setCreateError(errorMessage(error));
    } finally {
      setCreating(false);
    }
  }

  function closeCreated() {
    setCreated(null); // the key leaves React state here and is never shown again
    setCopyStatus('');
    keys.reload();
  }

  async function copy() {
    if (!created) return;
    try {
      await navigator.clipboard.writeText(created.api_key);
      setCopyStatus('Copied');
    } catch {
      setCopyStatus('Copy failed; select the key and copy it');
    }
  }

  async function revoke() {
    if (!revoking) return;
    const target = revoking;
    setRevokeBusy(true);
    setRevokeError(null);
    try {
      await client.revokeKey(target.key_hint);
      setRevoking(null);
      notify(`Key …${target.key_hint} revoked`);
      if (target.key_hint === keyHint) {
        signOut('You revoked the key this tab was using. Sign in with another secret key.');
      } else {
        keys.reload();
      }
    } catch (error) {
      setRevokeError(errorMessage(error));
    } finally {
      setRevokeBusy(false);
    }
  }

  const originsId = 'keys-origins';
  const originsHelpId = 'keys-origins-help';
  const originsErrorId = 'keys-origins-error';

  return <>
    <PageHeader title="Keys and usage" description="Your plan, and the API keys for this account." />

    {usage.error && <ErrorNotice message={usage.error} onRetry={usage.reload} />}
    {usage.loading && !usage.data && <Loading label="Loading usage" />}
    {usage.data && <UsagePanel usage={usage.data} />}

    <section className="admin-panel" aria-labelledby="keys-list-title">
      <h2 id="keys-list-title">Keys</h2>
      {keys.error && <ErrorNotice message={keys.error} onRetry={keys.reload} />}
      {keys.loading && !keys.data && <Loading label="Loading keys" />}
      {keys.data && keys.data.length === 0 && <EmptyState>No active keys. Create one below to load products and search.</EmptyState>}
      {keys.data && keys.data.length > 0 && <div className="admin-table-wrap">
        <table className="admin-table">
          <caption>Active keys</caption>
          <thead><tr>
            <th scope="col">Key</th><th scope="col">Kind</th><th scope="col">Allowed origins</th>
            <th scope="col">Created</th><th scope="col">Action</th>
          </tr></thead>
          <tbody>
            {keys.data.map((item) => <tr key={item.key_hint}>
              <td>
                <span className="keys-mono">…{item.key_hint}</span>
                {item.key_hint === keyHint && <span className="keys-current">This tab is signed in with this key</span>}
              </td>
              <td><span className={`admin-badge ${item.kind === 'secret' ? 'good' : 'muted'}`}>{item.kind === 'secret' ? 'Secret' : 'Public'}</span></td>
              <td>{item.allowed_origins.length === 0 ? '—' : <ul className="keys-origins">
                {item.allowed_origins.map((origin) => <li key={origin}>{origin}</li>)}
              </ul>}</td>
              <td>{formatDateTime(item.created_at)}</td>
              <td><button type="button" className="admin-button danger small" aria-label={`Revoke key ending ${item.key_hint}`}
                onClick={() => { setRevokeError(null); setRevoking(item); }}>Revoke</button></td>
            </tr>)}
          </tbody>
        </table>
      </div>}
    </section>

    <section className="admin-panel" aria-labelledby="keys-create-title">
      <h2 id="keys-create-title">Create a key</h2>
      <form onSubmit={create} noValidate>
        <fieldset className="keys-fieldset">
          <legend>Kind of key</legend>
          <label className="keys-radio">
            <input type="radio" name="key-kind" checked={kind === 'secret'} onChange={() => setKind('secret')} />
            <span>Secret key (server-side: full access; never put it in a web page)</span>
          </label>
          <label className="keys-radio">
            <input type="radio" name="key-kind" checked={kind === 'public'} onChange={() => setKind('public')} />
            <span>Public key (dpk_: search and events only, for a web page)</span>
          </label>
        </fieldset>
        {kind === 'public' && <div className="admin-field">
          <label htmlFor={originsId}>Allowed origins</label>
          <textarea id={originsId} rows={4} value={originsText} onChange={(event) => setOriginsText(event.target.value)}
            aria-describedby={originsError ? `${originsHelpId} ${originsErrorId}` : originsHelpId}
            aria-invalid={originsError ? true : undefined} />
          <p id={originsHelpId} className="admin-help">
            One per line, 1 to {MAX_ORIGINS}. Use https://host or https://host:port, with no path and no wildcard
            (http:// only for localhost and 127.0.0.1). Example: <code>https://shop.example.com</code>
          </p>
          {originsError && <p id={originsErrorId} className="admin-field-error">{originsError}</p>}
        </div>}
        {createError && <ErrorNotice message={createError} />}
        <button type="submit" className="admin-button">{creating ? 'Creating…' : 'Create key'}</button>
      </form>
      <p className="admin-help">Deleting the account is done with the API (DELETE /v1/account, see the docs), not here.</p>
    </section>

    <Modal open={created !== null} title="Copy your new key now" onClose={closeCreated}
      footer={<button type="button" className="admin-button" onClick={closeCreated}>I have stored the key</button>}>
      {created && <>
        <p>This is the only time the key is shown. Store it now; it cannot be read back.</p>
        <div className="admin-field">
          <label htmlFor="keys-new-key">New API key</label>
          <input id="keys-new-key" className="keys-mono keys-new-key" readOnly value={created.api_key}
            data-autofocus onFocus={(event) => event.currentTarget.select()} />
        </div>
        <div className="keys-copy-row">
          <button type="button" className="admin-button secondary" onClick={copy}>Copy key</button>
          <span role="status" aria-live="polite">{copyStatus}</span>
        </div>
        <p>
          Kind: {created.kind === 'secret' ? 'Secret' : 'Public'}
          {created.allowed_origins.length > 0 && <> · Allowed origins: {created.allowed_origins.join(', ')}</>}
        </p>
      </>}
    </Modal>

    <ConfirmDialog open={revoking !== null} title="Revoke this key?" confirmLabel="Revoke key" busy={revokeBusy}
      error={revokeError} onCancel={() => setRevoking(null)} onConfirm={revoke}>
      {revoking && <>
        <p>This revokes the {revoking.kind} key ending …{revoking.key_hint}. Apps using it stop working at once. This cannot be undone.</p>
        {revoking.key_hint === keyHint && <p><strong>This tab is signed in with this key. Revoking it signs this tab out.</strong></p>}
      </>}
    </ConfirmDialog>
  </>;
}
