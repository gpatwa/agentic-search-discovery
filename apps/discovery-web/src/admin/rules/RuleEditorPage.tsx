import * as Switch from '@radix-ui/react-switch';
import { Plus, Trash2 } from 'lucide-react';
import { useEffect, useRef, useState, type FormEvent } from 'react';
import { Link, useNavigate, useParams, useSearchParams } from 'react-router';
import { errorMessage } from '../api/errors';
import type { Rule, RuleBody } from '../api/types';
import { ErrorNotice, Loading, PageHeader } from '../components';
import { useAdmin, useLoad } from '../context';
import './rules.css';

type PinRow = { key: number; product_id: string; position: string };
type BoostField = 'product_id' | 'brand' | 'color' | 'locale' | 'attribute';
type BoostRow = { key: number; field: BoostField; attr: string; values: string; factor: string };
type FormState = {
  name: string; enabled: boolean; match: 'always' | 'is' | 'contains'; query: string; priority: string;
  startsAt: string; endsAt: string; pins: PinRow[]; boosts: BoostRow[]; hide: string;
};
type Problem = { id: string; message: string };

const FIELDS: { value: BoostField; label: string }[] = [
  { value: 'product_id', label: 'Product ID' }, { value: 'brand', label: 'Brand' }, { value: 'color', label: 'Color' },
  { value: 'locale', label: 'Locale' }, { value: 'attribute', label: 'Attribute…' },
];
const MAX_PINS = 20;
const MAX_BOOSTS = 10;

let nextKey = 1;
const newKey = () => nextKey++;

const pad = (n: number) => String(n).padStart(2, '0');
function toLocalInput(iso: string | null): string {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '';
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function fromRule(rule: Rule): FormState {
  return {
    name: rule.name, enabled: rule.enabled, match: rule.condition.match, query: rule.condition.query ?? '', priority: String(rule.priority),
    startsAt: toLocalInput(rule.starts_at), endsAt: toLocalInput(rule.ends_at),
    pins: rule.pins.map((pin) => ({ key: newKey(), product_id: pin.product_id, position: String(pin.position) })),
    boosts: rule.boosts.map((boost) => {
      const known = FIELDS.find((f) => f.value === boost.field && f.value !== 'attribute');
      return {
        key: newKey(), field: known ? known.value : boost.field.startsWith('attributes.') ? 'attribute' : 'product_id',
        attr: boost.field.startsWith('attributes.') ? boost.field.slice('attributes.'.length) : '',
        values: boost.values.join(', '), factor: String(boost.factor),
      };
    }),
    hide: rule.hide.join('\n'),
  };
}

function blank(prefill: string | null): FormState {
  return {
    name: prefill ? `Rule for “${prefill}”` : '', enabled: true, match: prefill ? 'is' : 'always', query: prefill ?? '', priority: '100',
    startsAt: '', endsAt: '', pins: [], boosts: [], hide: '',
  };
}

const splitList = (text: string, separator: RegExp) => text.split(separator).map((part) => part.trim()).filter(Boolean);
const hiddenIds = (text: string) => Array.from(new Set(splitList(text, /[\n,]/)));

/** Checks the form the way the server will, in page order. Returns the body when nothing is wrong. */
function validate(form: FormState): { problems: Problem[]; body: RuleBody | null } {
  const problems: Problem[] = [];
  const add = (id: string, message: string) => problems.push({ id, message });

  const name = form.name.trim();
  if (!name) add('rule-name', 'Enter a name.');
  else if (name.length > 120) add('rule-name', 'The name can be at most 120 characters.');

  const query = form.query.trim();
  if (form.match !== 'always') {
    if (!query) add('rule-query', 'Enter the query this rule applies to.');
    else if (query.length > 256) add('rule-query', 'The query can be at most 256 characters.');
  }

  const priority = Number(form.priority);
  if (form.priority.trim() === '' || !Number.isInteger(priority) || priority < 0 || priority > 1000) add('rule-priority', 'Priority must be a whole number from 0 to 1000.');

  const startsAt = form.startsAt ? new Date(form.startsAt) : null;
  const endsAt = form.endsAt ? new Date(form.endsAt) : null;
  if (startsAt && Number.isNaN(startsAt.getTime())) add('rule-starts', 'Enter a valid start time.');
  if (endsAt && Number.isNaN(endsAt.getTime())) add('rule-ends', 'Enter a valid end time.');
  if (startsAt && endsAt && !Number.isNaN(startsAt.getTime()) && !Number.isNaN(endsAt.getTime()) && endsAt <= startsAt) add('rule-ends', 'The end time must be after the start time.');

  const seen = new Set<number>();
  const pins = form.pins.map((pin, index) => {
    const id = pin.product_id.trim();
    const position = Number(pin.position);
    if (!id) add(`rule-pin-${pin.key}-product`, `Pin ${index + 1}: enter a product ID.`);
    else if (id.length > 128) add(`rule-pin-${pin.key}-product`, `Pin ${index + 1}: the product ID can be at most 128 characters.`);
    if (pin.position.trim() === '' || !Number.isInteger(position) || position < 1 || position > 100) add(`rule-pin-${pin.key}-position`, `Pin ${index + 1}: position must be a whole number from 1 to 100.`);
    else if (seen.has(position)) add(`rule-pin-${pin.key}-position`, `Pin ${index + 1}: position ${position} is already used by another pin.`);
    else seen.add(position);
    return { product_id: id, position };
  });

  const boosts = form.boosts.map((row, index) => {
    const label = `Boost ${index + 1}`;
    const attr = row.attr.trim();
    if (row.field === 'attribute' && !attr) add(`rule-boost-${row.key}-attr`, `${label}: enter the attribute key.`);
    const values = splitList(row.values, /,/);
    if (values.length === 0) add(`rule-boost-${row.key}-values`, `${label}: enter at least one value.`);
    else if (values.length > 50) add(`rule-boost-${row.key}-values`, `${label}: use at most 50 values.`);
    const factor = Number(row.factor);
    if (row.factor.trim() === '' || !Number.isFinite(factor) || factor <= 0 || factor > 100) add(`rule-boost-${row.key}-factor`, `${label}: factor must be above 0 and at most 100.`);
    return { field: row.field === 'attribute' ? `attributes.${attr}` : row.field, values, factor };
  });

  const hide = hiddenIds(form.hide);
  if (hide.length > 100) add('rule-hide', 'Hide at most 100 products.');
  else if (hide.some((id) => id.length > 128)) add('rule-hide', 'A product ID can be at most 128 characters.');
  const clash = pins.map((pin) => pin.product_id).filter((id) => id && hide.includes(id));
  if (clash.length) add('rule-hide', `A product cannot be both pinned and hidden: ${Array.from(new Set(clash)).join(', ')}.`);

  if (pins.length === 0 && boosts.length === 0 && hide.length === 0) add('rule-add-pin', 'Add at least one pin, boost, bury or hidden product.');

  if (problems.length) return { problems, body: null };
  return {
    problems,
    body: {
      name, enabled: form.enabled,
      condition: form.match === 'always' ? { match: 'always' } : { match: form.match, query },
      priority, starts_at: startsAt ? startsAt.toISOString() : null, ends_at: endsAt ? endsAt.toISOString() : null,
      pins, boosts, hide,
    },
  };
}

function Field({ id, label, help, error, children }: { id: string; label: string; help?: string; error?: string; children: (props: { id: string; 'aria-invalid': boolean; 'aria-describedby': string | undefined }) => React.ReactNode }) {
  const describedBy = [help ? `${id}-help` : '', error ? `${id}-error` : ''].filter(Boolean).join(' ') || undefined;
  return <div className="admin-field">
    <label htmlFor={id}>{label}</label>
    {children({ id, 'aria-invalid': Boolean(error), 'aria-describedby': describedBy })}
    {help && <p className="admin-help" id={`${id}-help`}>{help}</p>}
    {error && <p className="admin-field-error" id={`${id}-error`}>{error}</p>}
  </div>;
}

function RuleForm({ ruleId, initial }: { ruleId: string | undefined; initial: FormState }) {
  const { client, notify, refreshProposals } = useAdmin();
  const navigate = useNavigate();
  const [form, setForm] = useState<FormState>(initial);
  const [problems, setProblems] = useState<Problem[]>([]);
  const [serverError, setServerError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const addPinRef = useRef<HTMLButtonElement>(null);
  const addBoostRef = useRef<HTMLButtonElement>(null);
  const pendingFocus = useRef<string | null>(null);

  useEffect(() => {
    if (pendingFocus.current) {
      document.getElementById(pendingFocus.current)?.focus();
      pendingFocus.current = null;
    }
  });

  const set = <K extends keyof FormState>(name: K, value: FormState[K]) => setForm((previous) => ({ ...previous, [name]: value }));
  const errorFor = (id: string) => problems.find((problem) => problem.id === id)?.message;
  const updatePin = (key: number, patch: Partial<PinRow>) => set('pins', form.pins.map((pin) => (pin.key === key ? { ...pin, ...patch } : pin)));
  const updateBoost = (key: number, patch: Partial<BoostRow>) => set('boosts', form.boosts.map((row) => (row.key === key ? { ...row, ...patch } : row)));

  const addPin = () => {
    const key = newKey();
    pendingFocus.current = `rule-pin-${key}-product`;
    const used = new Set(form.pins.map((pin) => Number(pin.position)));
    let position = 1;
    while (used.has(position)) position += 1;
    set('pins', [...form.pins, { key, product_id: '', position: String(position) }]);
  };
  const removePin = (key: number) => { pendingFocus.current = 'rule-add-pin'; set('pins', form.pins.filter((pin) => pin.key !== key)); };
  const addBoost = (factor: number) => {
    const key = newKey();
    pendingFocus.current = `rule-boost-${key}-field`;
    set('boosts', [...form.boosts, { key, field: 'product_id', attr: '', values: '', factor: String(factor) }]);
  };
  const removeBoost = (key: number) => { pendingFocus.current = 'rule-add-boost'; set('boosts', form.boosts.filter((row) => row.key !== key)); };

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setServerError(null);
    const result = validate(form);
    setProblems(result.problems);
    if (!result.body) {
      document.getElementById(result.problems[0].id)?.focus();
      return;
    }
    setSaving(true);
    try {
      if (ruleId) await client.replaceRule(ruleId, result.body);
      else await client.createRule(result.body);
      notify(ruleId ? 'Rule saved' : 'Rule created');
      refreshProposals();
      navigate('/admin/rules');
    } catch (failure) {
      setServerError(errorMessage(failure));
      setSaving(false);
    }
  };

  const previewQuery = form.match !== 'always' ? form.query.trim() : '';
  const previewHref = `/admin/rules/preview${previewQuery ? `?query=${encodeURIComponent(previewQuery)}` : ''}`;

  return <form noValidate onSubmit={(event) => { void submit(event); }} aria-label={ruleId ? 'Edit rule' : 'New rule'}>
    {serverError && <ErrorNotice message={serverError} />}
    {problems.length > 0 && <ErrorNotice message={`Fix ${problems.length} ${problems.length === 1 ? 'problem' : 'problems'} before saving: ${problems.map((problem) => problem.message).join(' ')}`} />}

    <section className="admin-panel rules-section" aria-labelledby="rule-basics">
      <h2 id="rule-basics">Rule</h2>
      <Field id="rule-name" label="Name" error={errorFor('rule-name')}>
        {(a11y) => <input {...a11y} type="text" value={form.name} maxLength={200} onChange={(e) => set('name', e.target.value)} />}
      </Field>
      <div className="admin-field">
        <div className="admin-switch-row">
          <Switch.Root className="admin-switch" id="rule-enabled" checked={form.enabled} onCheckedChange={(next) => set('enabled', next)}>
            <Switch.Thumb className="admin-switch-thumb" />
          </Switch.Root>
          <label htmlFor="rule-enabled">Enabled</label>
        </div>
      </div>
      <div className="admin-inline-fields">
        <Field id="rule-match" label="When">
          {(a11y) => <select {...a11y} value={form.match} onChange={(e) => {
            const match = e.target.value as FormState['match'];
            setForm((previous) => ({ ...previous, match, query: match === 'always' ? '' : previous.query }));
          }}>
            <option value="always">Every query</option>
            <option value="is">Query is exactly</option>
            <option value="contains">Query contains</option>
          </select>}
        </Field>
        <Field id="rule-query" label="Query text" error={errorFor('rule-query')}>
          {(a11y) => <input {...a11y} type="text" value={form.query} disabled={form.match === 'always'} onChange={(e) => set('query', e.target.value)} />}
        </Field>
        <Field id="rule-priority" label="Priority" help="0 to 1000. Higher runs first." error={errorFor('rule-priority')}>
          {(a11y) => <input {...a11y} type="number" min={0} max={1000} step={1} value={form.priority} onChange={(e) => set('priority', e.target.value)} />}
        </Field>
      </div>
    </section>

    <section className="admin-panel rules-section" aria-labelledby="rule-schedule">
      <h2 id="rule-schedule">Schedule</h2>
      <p className="admin-help">Optional. Times are in your local time zone. Leave both empty to run all the time.</p>
      <div className="admin-inline-fields">
        <Field id="rule-starts" label="Starts" error={errorFor('rule-starts')}>
          {(a11y) => <input {...a11y} type="datetime-local" value={form.startsAt} onChange={(e) => set('startsAt', e.target.value)} />}
        </Field>
        <Field id="rule-ends" label="Ends" error={errorFor('rule-ends')}>
          {(a11y) => <input {...a11y} type="datetime-local" value={form.endsAt} onChange={(e) => set('endsAt', e.target.value)} />}
        </Field>
      </div>
    </section>

    <section className="admin-panel rules-section" aria-labelledby="rule-pins">
      <h2 id="rule-pins">Pins</h2>
      <p className="admin-help">Put a product at a fixed position in the results (1 = first). Up to {MAX_PINS} pins.</p>
      {form.pins.map((pin, index) => <div className="rules-row" key={pin.key}>
        <Field id={`rule-pin-${pin.key}-product`} label={`Pin ${index + 1} product ID`} error={errorFor(`rule-pin-${pin.key}-product`)}>
          {(a11y) => <input {...a11y} type="text" value={pin.product_id} onChange={(e) => updatePin(pin.key, { product_id: e.target.value })} />}
        </Field>
        <Field id={`rule-pin-${pin.key}-position`} label={`Pin ${index + 1} position`} help="1 = first" error={errorFor(`rule-pin-${pin.key}-position`)}>
          {(a11y) => <input {...a11y} type="number" min={1} max={100} step={1} value={pin.position} onChange={(e) => updatePin(pin.key, { position: e.target.value })} />}
        </Field>
        <button type="button" className="admin-button secondary small" aria-label={`Remove pin ${index + 1}`} onClick={() => removePin(pin.key)}>
          <Trash2 size={14} aria-hidden="true" /> Remove
        </button>
      </div>)}
      <button type="button" id="rule-add-pin" ref={addPinRef} className="admin-button secondary small" onClick={addPin} disabled={form.pins.length >= MAX_PINS}
        aria-invalid={Boolean(errorFor('rule-add-pin'))} aria-describedby={errorFor('rule-add-pin') ? 'rule-add-pin-error' : undefined}>
        <Plus size={14} aria-hidden="true" /> Add pin
      </button>
      {errorFor('rule-add-pin') && <p className="admin-field-error" id="rule-add-pin-error">{errorFor('rule-add-pin')}</p>}
    </section>

    <section className="admin-panel rules-section" aria-labelledby="rule-boosts">
      <h2 id="rule-boosts">Boosts and buries</h2>
      <p className="admin-help">A factor above 1 moves matching products up. A factor below 1 buries them. Separate values with commas. Up to {MAX_BOOSTS} rows.</p>
      {form.boosts.map((row, index) => {
        const factor = Number(row.factor);
        const kind = Number.isFinite(factor) && row.factor.trim() !== '' ? (factor < 1 ? 'Buries' : factor > 1 ? 'Boosts' : 'No change') : '';
        return <div className="rules-row" key={row.key}>
          <Field id={`rule-boost-${row.key}-field`} label={`Row ${index + 1} field`}>
            {(a11y) => <select {...a11y} value={row.field} onChange={(e) => updateBoost(row.key, { field: e.target.value as BoostField })}>
              {FIELDS.map((f) => <option key={f.value} value={f.value}>{f.label}</option>)}
            </select>}
          </Field>
          {row.field === 'attribute' && <Field id={`rule-boost-${row.key}-attr`} label={`Row ${index + 1} attribute key`} error={errorFor(`rule-boost-${row.key}-attr`)}>
            {(a11y) => <input {...a11y} type="text" value={row.attr} onChange={(e) => updateBoost(row.key, { attr: e.target.value })} />}
          </Field>}
          <Field id={`rule-boost-${row.key}-values`} label={`Row ${index + 1} values`} help="Comma-separated" error={errorFor(`rule-boost-${row.key}-values`)}>
            {(a11y) => <input {...a11y} type="text" value={row.values} onChange={(e) => updateBoost(row.key, { values: e.target.value })} />}
          </Field>
          <Field id={`rule-boost-${row.key}-factor`} label={`Row ${index + 1} factor`} help={kind} error={errorFor(`rule-boost-${row.key}-factor`)}>
            {(a11y) => <input {...a11y} type="number" min={0.1} max={100} step={0.1} value={row.factor} onChange={(e) => updateBoost(row.key, { factor: e.target.value })} />}
          </Field>
          <button type="button" className="admin-button secondary small" aria-label={`Remove boost row ${index + 1}`} onClick={() => removeBoost(row.key)}>
            <Trash2 size={14} aria-hidden="true" /> Remove
          </button>
        </div>;
      })}
      <div className="admin-row-actions">
        <button type="button" id="rule-add-boost" ref={addBoostRef} className="admin-button secondary small" onClick={() => addBoost(2)} disabled={form.boosts.length >= MAX_BOOSTS}>
          <Plus size={14} aria-hidden="true" /> Add boost
        </button>
        <button type="button" className="admin-button secondary small" onClick={() => addBoost(0.5)} disabled={form.boosts.length >= MAX_BOOSTS}>
          <Plus size={14} aria-hidden="true" /> Add bury
        </button>
      </div>
    </section>

    <section className="admin-panel rules-section" aria-labelledby="rule-hidden">
      <h2 id="rule-hidden">Hidden products</h2>
      <Field id="rule-hide" label="Product IDs to hide" help="One product ID per line, or separated by commas. Up to 100." error={errorFor('rule-hide')}>
        {(a11y) => <textarea {...a11y} rows={4} value={form.hide} onChange={(e) => set('hide', e.target.value)} />}
      </Field>
    </section>

    <div className="rules-form-actions">
      <button type="submit" className="admin-button" disabled={saving}>{saving ? 'Saving…' : ruleId ? 'Save changes' : 'Create rule'}</button>
      <Link to="/admin/rules" className="admin-button secondary">Cancel</Link>
    </div>
    <p className="admin-help">
      Want to see the effect? <Link to={previewHref}>Preview a query</Link>. The preview uses saved rules, so save first.
    </p>
  </form>;
}

export function RuleEditorPage() {
  const { ruleId } = useParams();
  const [search] = useSearchParams();
  const { data, error, loading, reload } = useLoad<Rule | null>((c) => (ruleId ? c.getRule(ruleId) : Promise.resolve(null)), [ruleId]);
  const prefill = search.get('query');
  const title = ruleId ? 'Edit rule' : 'New rule';
  const ready = ruleId ? data !== null && data.rule_id === ruleId : !loading;

  return <>
    <PageHeader title={title} description="Changes apply to the next search. No re-index is needed." />
    {error && <>
      <ErrorNotice message={error} onRetry={ruleId ? reload : undefined} />
      <p><Link to="/admin/rules">Back to rules</Link></p>
    </>}
    {!ready && !error && <Loading label="Loading rule…" />}
    {ready && !error && <RuleForm key={ruleId ?? 'new'} ruleId={ruleId} initial={data ? fromRule(data) : blank(prefill)} />}
  </>;
}
