import * as Tabs from '@radix-ui/react-tabs';
import * as Switch from '@radix-ui/react-switch';
import { useEffect, useRef, useState, type FormEvent } from 'react';
import { useSearchParams } from 'react-router';
import { errorMessage } from '../api/errors';
import type { QueryRewrite, RewriteStatus, SynonymBody, SynonymSet } from '../api/types';
import { ConfirmDialog, EmptyState, ErrorNotice, Loading, PageHeader, formatDateTime } from '../components';
import { useAdmin, useLoad } from '../context';
import './synonyms.css';

const splitTerms = (text: string): string[] => text.split(',').map((term) => term.trim()).filter(Boolean);

export const summarySynonym = (set: SynonymSet): string =>
  set.kind === 'two_way' ? set.terms.join(' ↔ ') : `${set.input ?? ''} → ${set.synonyms.join(', ')}`;

export function sourceLabel(source: string): string {
  if (source === 'manual') return 'Added in the console or API by a person';
  if (source === 'mcp') return 'Proposed by an AI agent through MCP';
  if (source.startsWith('llm:')) return `Offline suggestion job (${source.slice(4)})`;
  return source;
}

/** The whole-set body the API expects for a replace, in the shape of the set's kind (never mixing the two). */
export function synonymBody(set: SynonymSet, enabled: boolean): SynonymBody {
  return set.kind === 'two_way'
    ? { kind: 'two_way', enabled, terms: set.terms }
    : { kind: 'one_way', enabled, input: set.input ?? '', synonyms: set.synonyms };
}

const STATUS_BADGE: Record<RewriteStatus, string> = { suggested: 'warn', approved: 'good', rejected: 'muted' };
type StatusFilter = RewriteStatus | 'all';

export function SynonymsPage() {
  const [params, setParams] = useSearchParams();
  const tab = params.get('tab') === 'rewrites' || params.has('query') ? 'rewrites' : 'synonyms';
  const [prefill] = useState(() => params.get('query') ?? '');
  return <>
    <PageHeader title="Synonyms and rewrites"
      description="Teach search that different words mean the same thing, and choose what to search instead when a query finds nothing." />
    <Tabs.Root value={tab} onValueChange={(value) => setParams({ tab: value }, { replace: true })}>
      <Tabs.List className="admin-tabs-list" aria-label="Synonyms and rewrites">
        <Tabs.Trigger className="admin-tab" value="synonyms">Synonym sets</Tabs.Trigger>
        <Tabs.Trigger className="admin-tab" value="rewrites">Zero-result rewrites</Tabs.Trigger>
      </Tabs.List>
      <Tabs.Content value="synonyms"><SynonymSets /></Tabs.Content>
      <Tabs.Content value="rewrites"><Rewrites prefill={prefill} /></Tabs.Content>
    </Tabs.Root>
  </>;
}

function FieldError({ id, message }: { id: string; message?: string }) {
  return message ? <p id={id} className="admin-field-error">{message}</p> : null;
}

function SynonymSets() {
  const { client, notify, refreshProposals } = useAdmin();
  const { data, error, loading, reload } = useLoad((c) => c.listSynonyms());
  const [toToggle, setToToggle] = useState<{ set: SynonymSet; next: boolean } | null>(null);
  const [toggling, setToggling] = useState(false);
  const [toggleError, setToggleError] = useState<string | null>(null);
  const [kind, setKind] = useState<'two_way' | 'one_way'>('two_way');
  const [terms, setTerms] = useState('');
  const [input, setInput] = useState('');
  const [alsoSearch, setAlsoSearch] = useState('');
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [saving, setSaving] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);
  const [toDelete, setToDelete] = useState<SynonymSet | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [deleteError, setDeleteError] = useState<string | null>(null);
  const termsRef = useRef<HTMLInputElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const alsoRef = useRef<HTMLInputElement>(null);

  async function submit(event: FormEvent) {
    event.preventDefault();
    const found: Record<string, string> = {};
    let body: SynonymBody | null = null;
    let first: HTMLInputElement | null = null;
    if (kind === 'two_way') {
      const list = splitTerms(terms);
      if (list.length < 2) { found.terms = 'Enter at least 2 terms, separated by commas.'; first = termsRef.current; }
      else if (list.length > 20) { found.terms = 'Use at most 20 terms.'; first = termsRef.current; }
      else body = { kind, terms: list };
    } else {
      const word = input.trim();
      const list = splitTerms(alsoSearch);
      if (!word) { found.input = 'Enter the word people search for.'; first = inputRef.current; }
      else if (word.length > 120) { found.input = 'Use at most 120 characters.'; first = inputRef.current; }
      if (list.length < 1) { found.also = 'Enter at least 1 term to also search for.'; first = first ?? alsoRef.current; }
      else if (list.length > 20) { found.also = 'Use at most 20 terms.'; first = first ?? alsoRef.current; }
      if (!first) body = { kind, input: word, synonyms: list };
    }
    setErrors(found);
    setFormError(null);
    if (!body) { first?.focus(); return; }
    setSaving(true);
    try {
      await client.createSynonyms(body);
      notify('Synonym set added');
      setTerms(''); setInput(''); setAlsoSearch('');
      reload();
      refreshProposals();
    } catch (failure) {
      setFormError(errorMessage(failure));
    } finally { setSaving(false); }
  }

  async function confirmDelete() {
    if (!toDelete) return;
    setDeleting(true); setDeleteError(null);
    try {
      await client.deleteSynonyms(toDelete.synonym_id);
      notify('Synonym set deleted');
      setToDelete(null);
      reload();
      refreshProposals();
    } catch (failure) {
      setDeleteError(errorMessage(failure));
    } finally { setDeleting(false); }
  }

  async function confirmToggle() {
    if (!toToggle) return;
    setToggling(true); setToggleError(null);
    try {
      await client.replaceSynonyms(toToggle.set.synonym_id, synonymBody(toToggle.set, toToggle.next));
      notify(toToggle.next ? 'Synonym set turned on' : 'Synonym set turned off');
      setToToggle(null);
      reload();
      refreshProposals();
    } catch (failure) {
      setToggleError(errorMessage(failure));
    } finally { setToggling(false); }
  }

  return <>
    <form className="admin-panel" onSubmit={submit} noValidate aria-label="Add a synonym set">
      <h2>Add a synonym set</h2>
      <fieldset>
        <legend>Kind</legend>
        <div className="admin-radio">
          <input type="radio" id="syn-kind-two" name="syn-kind" checked={kind === 'two_way'} onChange={() => { setKind('two_way'); setErrors({}); }} aria-describedby="syn-kind-two-help" />
          <div><label htmlFor="syn-kind-two">Both ways</label>
            <span id="syn-kind-two-help" className="admin-help">Every term stands for every other, such as sofa and couch.</span></div>
        </div>
        <div className="admin-radio">
          <input type="radio" id="syn-kind-one" name="syn-kind" checked={kind === 'one_way'} onChange={() => { setKind('one_way'); setErrors({}); }} aria-describedby="syn-kind-one-help" />
          <div><label htmlFor="syn-kind-one">One way</label>
            <span id="syn-kind-one-help" className="admin-help">Searching for the first word also searches the others, but not the other way round.</span></div>
        </div>
      </fieldset>
      {kind === 'two_way' ? <div className="admin-field">
        <label htmlFor="syn-terms">Terms</label>
        <input id="syn-terms" ref={termsRef} value={terms} onChange={(event) => setTerms(event.target.value)}
          aria-invalid={errors.terms ? true : undefined} aria-describedby={`syn-terms-help${errors.terms ? ' syn-terms-error' : ''}`} />
        <span id="syn-terms-help" className="admin-help">Separate terms with commas, for example: sofa, couch, settee</span>
        <FieldError id="syn-terms-error" message={errors.terms} />
      </div> : <>
        <div className="admin-field">
          <label htmlFor="syn-input">When people search for</label>
          <input id="syn-input" ref={inputRef} value={input} onChange={(event) => setInput(event.target.value)} maxLength={400}
            aria-invalid={errors.input ? true : undefined} aria-describedby={errors.input ? 'syn-input-error' : undefined} />
          <FieldError id="syn-input-error" message={errors.input} />
        </div>
        <div className="admin-field">
          <label htmlFor="syn-also">Also search for</label>
          <input id="syn-also" ref={alsoRef} value={alsoSearch} onChange={(event) => setAlsoSearch(event.target.value)}
            aria-invalid={errors.also ? true : undefined} aria-describedby={`syn-also-help${errors.also ? ' syn-also-error' : ''}`} />
          <span id="syn-also-help" className="admin-help">Separate terms with commas.</span>
          <FieldError id="syn-also-error" message={errors.also} />
        </div>
      </>}
      {formError && <ErrorNotice message={formError} />}
      <button type="submit" className="admin-button" disabled={saving}>{saving ? 'Adding…' : 'Add synonym set'}</button>
    </form>

    {loading && !data && <Loading label="Loading synonym sets…" />}
    {error && <ErrorNotice message={error} onRetry={reload} />}
    {data && (data.length === 0 ? <EmptyState>No synonym sets yet. Add one above.</EmptyState> :
      <div className="admin-table-wrap"><table className="admin-table">
        <caption>Synonym sets</caption>
        <thead><tr><th scope="col">Kind</th><th scope="col">Terms</th><th scope="col">Added</th><th scope="col">Enabled</th><th scope="col">Actions</th></tr></thead>
        <tbody>{data.map((set) => <tr key={set.synonym_id}>
          <td>{set.kind === 'two_way' ? 'Both ways' : 'One way'}</td>
          <td>{summarySynonym(set)}{!set.enabled && <> <span className="admin-badge muted">Off</span></>}</td>
          <td>{formatDateTime(set.created_at)}</td>
          <td>
            <Switch.Root className="admin-switch" checked={set.enabled} aria-label={`Enable synonym set ${summarySynonym(set)}`}
              onCheckedChange={(next) => { setToggleError(null); setToToggle({ set, next }); }}>
              <Switch.Thumb className="admin-switch-thumb" />
            </Switch.Root>
          </td>
          <td><button type="button" className="admin-button danger small" aria-label={`Delete synonym set ${summarySynonym(set)}`}
            onClick={() => { setDeleteError(null); setToDelete(set); }}>Delete</button></td>
        </tr>)}</tbody>
      </table></div>)}

    <ConfirmDialog open={toToggle !== null} tone={toToggle?.next === false ? 'danger' : 'primary'}
      title={toToggle?.next === false ? 'Turn off this synonym set?' : 'Turn on this synonym set?'}
      confirmLabel={toToggle?.next === false ? 'Turn off synonym set' : 'Turn on synonym set'}
      onConfirm={() => { void confirmToggle(); }} onCancel={() => setToToggle(null)} busy={toggling} error={toggleError}>
      {toToggle?.next === false
        ? <p>Searches stop using {summarySynonym(toToggle.set)} from the next search. The set is kept.</p>
        : <p>Searches will use {toToggle ? summarySynonym(toToggle.set) : ''} from the next search.</p>}
    </ConfirmDialog>

    <ConfirmDialog open={toDelete !== null} title="Delete this synonym set?" confirmLabel="Delete synonym set"
      onConfirm={confirmDelete} onCancel={() => setToDelete(null)} busy={deleting} error={deleteError}>
      <p>This deletes the synonym set {toDelete ? summarySynonym(toDelete) : ''}. It cannot be undone.</p>
    </ConfirmDialog>
  </>;
}

function Rewrites({ prefill }: { prefill: string }) {
  const { client, notify, refreshProposals } = useAdmin();
  const [status, setStatus] = useState<StatusFilter>(prefill ? 'all' : 'suggested');
  const { data, error, loading, reload } = useLoad((c) => c.listRewrites(status === 'all' ? undefined : status), [status]);
  const [toAct, setToAct] = useState<{ item: QueryRewrite; kind: 'approve' | 'reject' } | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [toDelete, setToDelete] = useState<QueryRewrite | null>(null);
  const [deleteError, setDeleteError] = useState<string | null>(null);
  const [deleting, setDeleting] = useState(false);

  async function act() {
    if (!toAct) return;
    const { item, kind } = toAct;
    setBusyId(item.rewrite_id); setActionError(null);
    try {
      if (kind === 'approve') {
        await client.approveRewrite(item.rewrite_id);
        notify(`Rewrite approved: searches for “${item.query}” that find nothing will search for “${item.rewrite}”.`);
      } else {
        await client.rejectRewrite(item.rewrite_id);
        notify('Rewrite rejected');
      }
      setToAct(null);
      reload();
      refreshProposals();
    } catch (failure) {
      setActionError(errorMessage(failure));
    } finally { setBusyId(null); }
  }

  async function confirmDelete() {
    if (!toDelete) return;
    setDeleting(true); setDeleteError(null);
    try {
      await client.deleteRewrite(toDelete.rewrite_id);
      notify('Rewrite deleted');
      setToDelete(null);
      reload();
      refreshProposals();
    } catch (failure) {
      setDeleteError(errorMessage(failure));
    } finally { setDeleting(false); }
  }

  return <>
    <AddRewrite prefill={prefill} onAdded={() => { reload(); refreshProposals(); }} />
    <div className="admin-field">
      <label htmlFor="rewrite-status">Show rewrites that are</label>
      <select id="rewrite-status" value={status} onChange={(event) => setStatus(event.target.value as StatusFilter)}>
        <option value="suggested">Suggested</option>
        <option value="approved">Approved</option>
        <option value="rejected">Rejected</option>
        <option value="all">All</option>
      </select>
      <span className="admin-help">A rewrite is used in search only when approved, and only when the query finds nothing.</span>
    </div>
    {loading && !data && <Loading label="Loading rewrites…" />}
    {error && <ErrorNotice message={error} onRetry={reload} />}
    {data && (data.length === 0 ? <EmptyState>No rewrites with this status.</EmptyState> :
      <div className="admin-table-wrap"><table className="admin-table">
        <caption>Zero-result rewrites</caption>
        <thead><tr>
          <th scope="col">Query</th><th scope="col">Rewrite</th><th scope="col">Status</th><th scope="col">Source</th>
          <th scope="col">Products found</th><th scope="col">Updated</th><th scope="col">Actions</th>
        </tr></thead>
        <tbody>{data.map((item) => <tr key={item.rewrite_id}>
          <td>{item.query}</td>
          <td>{item.rewrite}</td>
          <td><span className={`admin-badge ${STATUS_BADGE[item.status] ?? 'muted'}`}>{item.status}</span></td>
          <td className="admin-source">{sourceLabel(item.source)}<code>{item.source}</code></td>
          <td>{item.products_found}{item.sample_product_ids.length > 0 && <div className="admin-sample-ids">{item.sample_product_ids.join(', ')}</div>}</td>
          <td>{formatDateTime(item.updated_at)}</td>
          <td><div className="admin-row-actions">
            {item.status !== 'approved' && <button type="button" className="admin-button small" disabled={busyId === item.rewrite_id}
              aria-label={`Approve rewrite for ${item.query}`} onClick={() => { setActionError(null); setToAct({ item, kind: 'approve' }); }}>Approve…</button>}
            {item.status !== 'rejected' && <button type="button" className="admin-button secondary small" disabled={busyId === item.rewrite_id}
              aria-label={`Reject rewrite for ${item.query}`} onClick={() => { setActionError(null); setToAct({ item, kind: 'reject' }); }}>Reject…</button>}
            <button type="button" className="admin-button danger small" disabled={busyId === item.rewrite_id}
              aria-label={`Delete rewrite for ${item.query}`} onClick={() => { setDeleteError(null); setToDelete(item); }}>Delete</button>
          </div></td>
        </tr>)}</tbody>
      </table></div>)}

    <ConfirmDialog open={toAct !== null} tone={toAct?.kind === 'reject' ? 'danger' : 'primary'}
      title={toAct?.kind === 'reject' ? 'Reject this rewrite?' : 'Approve this rewrite?'}
      confirmLabel={toAct?.kind === 'reject' ? 'Reject rewrite' : 'Approve rewrite'}
      onConfirm={() => { void act(); }} onCancel={() => setToAct(null)} busy={busyId !== null} error={actionError}>
      {toAct && (toAct.kind === 'approve'
        ? <p>When a search for “{toAct.item.query}” finds nothing, search will use “{toAct.item.rewrite}” instead. It found {toAct.item.products_found} {toAct.item.products_found === 1 ? 'product' : 'products'} when checked.</p>
        : <p>The rewrite from “{toAct.item.query}” to “{toAct.item.rewrite}” is kept as rejected and never used in search.</p>)}
    </ConfirmDialog>

    <ConfirmDialog open={toDelete !== null} title="Delete this rewrite?" confirmLabel="Delete rewrite"
      onConfirm={confirmDelete} onCancel={() => setToDelete(null)} busy={deleting} error={deleteError}>
      <p>This deletes the rewrite from “{toDelete?.query}” to “{toDelete?.rewrite}”. It cannot be undone.</p>
    </ConfirmDialog>
  </>;
}

function AddRewrite({ prefill, onAdded }: { prefill: string; onAdded(): void }) {
  const { client, notify } = useAdmin();
  const [query, setQuery] = useState(prefill);
  const [rewrite, setRewrite] = useState('');
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [saving, setSaving] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);
  const queryRef = useRef<HTMLInputElement>(null);
  const rewriteRef = useRef<HTMLInputElement>(null);

  useEffect(() => { if (prefill) rewriteRef.current?.focus(); }, [prefill]);

  async function submit(event: FormEvent) {
    event.preventDefault();
    const found: Record<string, string> = {};
    if (!query.trim()) found.query = 'Enter the query that finds nothing.';
    if (!rewrite.trim()) found.rewrite = 'Enter what to search for instead.';
    setErrors(found);
    setFormError(null);
    if (found.query) { queryRef.current?.focus(); return; }
    if (found.rewrite) { rewriteRef.current?.focus(); return; }
    setSaving(true);
    try {
      await client.createRewrite({ query: query.trim(), rewrite: rewrite.trim() });
      notify('Rewrite added');
      setQuery(''); setRewrite('');
      onAdded();
    } catch (failure) {
      setFormError(errorMessage(failure));
    } finally { setSaving(false); }
  }

  return <form className="admin-panel" onSubmit={submit} noValidate aria-label="Add a rewrite">
    <h2>Add a rewrite</h2>
    <p className="admin-help">A rewrite you add here is approved at once. The API checks that it finds at least one product.</p>
    <div className="admin-inline-fields">
      <div className="admin-field">
        <label htmlFor="rewrite-query">Query that finds nothing</label>
        <input id="rewrite-query" ref={queryRef} value={query} onChange={(event) => setQuery(event.target.value)}
          aria-invalid={errors.query ? true : undefined} aria-describedby={errors.query ? 'rewrite-query-error' : undefined} />
        <FieldError id="rewrite-query-error" message={errors.query} />
      </div>
      <div className="admin-field">
        <label htmlFor="rewrite-instead">Search instead for</label>
        <input id="rewrite-instead" ref={rewriteRef} value={rewrite} onChange={(event) => setRewrite(event.target.value)}
          aria-invalid={errors.rewrite ? true : undefined} aria-describedby={errors.rewrite ? 'rewrite-instead-error' : undefined} />
        <FieldError id="rewrite-instead-error" message={errors.rewrite} />
      </div>
    </div>
    {formError && <ErrorNotice message={formError} />}
    <button type="submit" className="admin-button" disabled={saving}>{saving ? 'Adding…' : 'Add rewrite'}</button>
  </form>;
}
