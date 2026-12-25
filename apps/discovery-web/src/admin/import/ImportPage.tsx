import { useEffect, useRef, useState, type ChangeEvent } from 'react';
import { Link } from 'react-router';
import { ErrorNotice, Loading, PageHeader } from '../components';
import type { SearchableAttributes } from '../api/types';
import { useAdmin, useLoad } from '../context';
import { runChunked } from './chunk';
import {
  FILTER_COPIES, PRODUCT_FIELDS, copyClash, guessChoices, mappingProblems, mostlyNumbers, sampleValue,
  type AttributeType, type ColumnChoice, type Target,
} from './mapping';
import { ImportFileError, MAX_FILE_BYTES, parseSteps, tooLargeMessage, type ParsedFile } from './parse';
import { downloadCsv, rejectedCsv } from './report';
import { uploadProducts, type Outcome, type Progress } from './upload';
import { checkSteps, type Checked, type Rejection, type UploadItem } from './validate';
import './import.css';

const DOCS = 'https://github.com/gpatwa/agentic-search-discovery/blob/main/docs/CATALOG_API.md#routes-under-apidiscovery';
const SHOWN_ROWS = 20;
const PREVIEW_ROWS = 5;
const TYPE_LABELS: [AttributeType, string][] = [['text', 'Text'], ['number', 'Number'], ['boolean', 'Yes/no'], ['list', 'List of texts']];

type Step = 'file' | 'map' | 'check' | 'run' | 'done';
type Loaded = { name: string; file: ParsedFile; samples: string[]; mostly: ReturnType<typeof mostlyNumbers>[] };
type Result = { imported: number; rejected: Rejection[]; notSent: UploadItem[]; stop: Outcome['stop'] };

const count = (value: number) => value.toLocaleString('en-GB');
const products = (value: number) => `${count(value)} ${value === 1 ? 'product' : 'products'}`;

function StepHeading({ children }: { children: string }) {
  const ref = useRef<HTMLHeadingElement>(null);
  useEffect(() => { ref.current?.focus(); }, []);
  return <h2 ref={ref} tabIndex={-1} className="import-step-title">{children}</h2>;
}

export function ImportPage() {
  const { client } = useAdmin();
  // Only for a note beside each attribute column; if it cannot be read, there is no note and the import goes on.
  const searchable = useLoad((c) => c.searchableAttributes()).data;
  const [step, setStep] = useState<Step>('file');
  const [busy, setBusy] = useState<string | null>(null);
  const [fileError, setFileError] = useState<string | null>(null);
  const [loaded, setLoaded] = useState<Loaded | null>(null);
  const [choices, setChoices] = useState<ColumnChoice[]>([]);
  const [locale, setLocale] = useState('us');
  const [tried, setTried] = useState(false);
  const [checked, setChecked] = useState<Checked | null>(null);
  const [progress, setProgress] = useState<Progress | null>(null);
  const [cancelling, setCancelling] = useState(false);
  const [result, setResult] = useState<Result | null>(null);
  // The first screen does not take focus from the page title; later visits to it do.
  const [moved, setMoved] = useState(false);
  const work = useRef<AbortController | null>(null);

  // Leaving the screen, including by signing out, stops the work: nothing more is sent.
  useEffect(() => () => work.current?.abort(), []);

  useEffect(() => {
    if (step !== 'run') return;
    const warn = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = ''; };
    window.addEventListener('beforeunload', warn);
    return () => window.removeEventListener('beforeunload', warn);
  }, [step]);

  const go = (next: Step) => { setMoved(true); setStep(next); };
  const newWork = () => {
    work.current?.abort();
    work.current = new AbortController();
    return work.current.signal;
  };

  async function choose(event: ChangeEvent<HTMLInputElement>) {
    const input = event.target;
    const chosen = input.files?.[0];
    if (!chosen) return;
    input.value = ''; // so choosing the same file again, after fixing it, reads it again
    const signal = newWork();
    setFileError(null);
    setBusy('Reading the file…');
    try {
      if (chosen.size > MAX_FILE_BYTES) throw new ImportFileError(tooLargeMessage);
      const bytes = new Uint8Array(await chosen.arrayBuffer());
      const file = await runChunked(parseSteps(bytes, chosen.name), signal);
      if (!file) return;
      setLoaded({ name: chosen.name, file, samples: file.columns.map((_, i) => sampleValue(file, i)), mostly: file.columns.map((_, i) => mostlyNumbers(file, i)) });
      setChoices(guessChoices(file));
      setTried(false);
      go('map');
    } catch (error) {
      if (signal.aborted) return;
      setFileError(error instanceof ImportFileError ? error.message : 'The file could not be read.');
    }
    if (!signal.aborted) setBusy(null);
  }

  async function check() {
    if (!loaded) return;
    setTried(true);
    if (mappingProblems(loaded.file, choices, locale).length) return;
    const signal = newWork();
    setBusy('Checking the rows…');
    const next = await runChunked(checkSteps(loaded.file, choices, locale), signal);
    if (!next) return;
    setBusy(null);
    setChecked(next);
    go('check');
  }

  async function send(items: UploadItem[], before: { imported: number; rejected: Rejection[] }) {
    const signal = newWork();
    setCancelling(false);
    setResult(null);
    const merge = (now: Progress): Progress => ({
      ...now, total: before.imported + before.rejected.length + now.total,
      imported: before.imported + now.imported, rejected: before.rejected.length + now.rejected,
    });
    setProgress(merge({ total: items.length, imported: 0, rejected: 0, waitingSeconds: null }));
    go('run');
    const outcome = await uploadProducts(items, {
      send: (batch) => client.loadProducts(batch),
      signal,
      onProgress: (now) => setProgress(merge(now)),
    });
    if (work.current?.signal !== signal) return;
    setResult({
      imported: before.imported + outcome.imported, rejected: [...before.rejected, ...outcome.rejected],
      notSent: outcome.notSent, stop: outcome.stop,
    });
    go('done');
  }

  function restart() {
    setLoaded(null); setChecked(null); setResult(null); setProgress(null); setFileError(null);
    go('file');
  }

  const download = (rows: Rejection[]) => downloadCsv('rejected-rows.csv', rejectedCsv(rows));

  return <>
    <PageHeader title="Import products" description={<>
      For trials and small catalogues, up to 50,000 products. For regular updates, <a href={DOCS} target="_blank" rel="noreferrer">use the API</a>.
      {' '}Importing the same product ID again replaces that product. Products missing from the file are not removed.
    </>} />

    {step === 'file' && <section className="admin-panel">
      {moved ? <StepHeading>Choose a file</StepHeading> : <h2>Choose a file</h2>}
      <div className="admin-field">
        <label htmlFor="import-file">CSV or JSON file</label>
        <input id="import-file" type="file" accept=".csv,.tsv,.txt,.json,.jsonl,.ndjson" onChange={choose} aria-describedby="import-file-help" />
      </div>
      <p id="import-file-help" className="admin-help">
        Up to 50 MB. A CSV file needs a header row. JSON can be an array of objects, <code>{'{"products": [...]}'}</code> or one object per line.
        The file is read in your browser; the file itself is not uploaded or stored, only the products in the columns you keep.
      </p>
      {busy && <Loading label={busy} />}
      {fileError && <ErrorNotice message={fileError} />}
    </section>}

    {step === 'map' && loaded && <MapStep loaded={loaded} choices={choices} locale={locale} busy={busy} searchable={searchable}
      problems={tried ? mappingProblems(loaded.file, choices, locale) : []}
      onChoices={setChoices} onLocale={setLocale} onCheck={check} onBack={restart} />}

    {step === 'check' && checked && <section className="admin-panel">
      <StepHeading>Check the rows</StepHeading>
      <dl className="import-counts">
        <div><dt>Total rows</dt><dd>{count(checked.total)}</dd></div>
        <div><dt>Ready</dt><dd>{count(checked.items.length)}</dd></div>
        <div><dt>With problems</dt><dd>{count(checked.problems.length)}</dd></div>
        <div><dt>Duplicates</dt><dd>{count(checked.replaced.length)}</dd></div>
      </dl>
      {checked.problems.length > 0 && <ProblemTable caption="Rows with problems, which will not be sent" rows={checked.problems} />}
      {checked.replaced.length > 0 && <>
        <p>{count(checked.replaced.length)} {checked.replaced.length === 1 ? 'row is' : 'rows are'} replaced by a later row with the same product ID. The last one is sent.</p>
        <ul className="import-list">{checked.replaced.slice(0, SHOWN_ROWS).map((item) =>
          <li key={item.row}>Row {item.row} ({item.productId}) is replaced by row {item.by}</li>)}</ul>
        {checked.replaced.length > SHOWN_ROWS && <p className="admin-help">And {count(checked.replaced.length - SHOWN_ROWS)} more.</p>}
      </>}
      {checked.items.length > 0 && <Preview items={checked.items.slice(0, PREVIEW_ROWS)} />}
      <div className="import-actions">
        <button type="button" className="admin-button secondary" onClick={() => go('map')}>Back to columns</button>
        {checked.problems.length > 0 && <button type="button" className="admin-button secondary" onClick={() => download(checked.problems)}>Download rejected rows</button>}
        <button type="button" className="admin-button" disabled={checked.items.length === 0}
          onClick={() => send(checked.items, { imported: 0, rejected: checked.problems })}>Import {products(checked.items.length)}</button>
      </div>
    </section>}

    {step === 'run' && progress && <Running progress={progress} cancelling={cancelling}
      onCancel={() => { setCancelling(true); work.current?.abort(); }} />}

    {step === 'done' && result && <section className="admin-panel">
      <StepHeading>{result.stop ? 'Import stopped' : 'Import finished'}</StepHeading>
      {result.stop && (result.stop.kind === 'cancelled'
        ? <p>{result.stop.message} Products already sent stay loaded.</p>
        : <ErrorNotice message={`${result.stop.message} Products already sent stay loaded.`} />)}
      <dl className="import-counts">
        <div><dt>Imported</dt><dd>{count(result.imported)}</dd></div>
        <div><dt>Rejected</dt><dd>{count(result.rejected.length)}</dd></div>
        <div><dt>Not sent</dt><dd>{count(result.notSent.length)}</dd></div>
      </dl>
      {result.rejected.length > 0 && <ProblemTable caption="Rejected rows" rows={result.rejected} />}
      <div className="import-actions">
        {result.rejected.length > 0 && <button type="button" className="admin-button secondary" onClick={() => download(result.rejected)}>Download rejected rows</button>}
        {result.notSent.length > 0 && result.stop?.kind !== 'quota' && <button type="button" className="admin-button"
          onClick={() => send(result.notSent, result)}>Try the remaining rows again</button>}
        <Link className="admin-button secondary" to="/admin/rules/preview">Preview a search</Link>
        <button type="button" className="admin-button secondary" onClick={restart}>Import another file</button>
      </div>
    </section>}
  </>;
}

type MapProps = {
  loaded: Loaded; choices: ColumnChoice[]; locale: string; busy: string | null; problems: string[];
  searchable: SearchableAttributes | null;
  onChoices(next: ColumnChoice[]): void; onLocale(next: string): void; onCheck(): void; onBack(): void;
};

/** Whether keyword search will look in a text attribute with this key. */
function searchNote(searchable: SearchableAttributes, key: string): string {
  const custom = searchable.mode === 'custom';
  if (!(custom ? searchable.keys : searchable.default_keys).includes(key)) return 'Filter only';
  return custom ? 'Searched' : 'Searched by default';
}

function MapStep({ loaded, choices, locale, busy, searchable, problems, onChoices, onLocale, onCheck, onBack }: MapProps) {
  const { file, name, samples, mostly } = loaded;
  const change = (index: number, next: Partial<ColumnChoice>) =>
    onChoices(choices.map((choice, i) => (i === index ? { ...choice, ...next } : choice)));
  const needsLocale = !choices.some((choice) => choice.target === 'locale');
  return <section className="admin-panel">
    <StepHeading>Match columns</StepHeading>
    <p>{name}: {count(file.rows.length)} {file.rows.length === 1 ? 'row' : 'rows'}.</p>
    {file.notes.map((note) => <p key={note} className="import-note">{note}</p>)}
    <p id="import-type-warning" className="import-note">
      Check the types of attributes. The first load of a key fixes its type; changing it later takes a full catalogue sync
      through the API. A product whose value has another type is refused.
    </p>
    <p className="admin-help">Lists of texts are split on <code>|</code>, for example <code>S|M|L</code>. Empty cells are left out.</p>
    <table className="admin-table import-map">
      <caption>Columns in the file</caption>
      <thead><tr><th scope="col">Column</th><th scope="col">Sample</th><th scope="col">Use as</th><th scope="col">Attribute key and type</th></tr></thead>
      <tbody>{file.columns.map((column, i) => {
        const choice = choices[i];
        const copy = choice.target === 'brand' || choice.target === 'color' ? choice.target : null;
        const clash = copy ? copyClash(choices, copy) : -1;
        return <tr key={column.name}>
          <th scope="row">{column.name}</th>
          <td className="import-sample">{samples[i] || <span className="admin-help">empty</span>}</td>
          <td>
            <select aria-label={`Use column ${column.name} as`} value={choice.target} onChange={(event) => change(i, { target: event.target.value as Target })}>
              {PRODUCT_FIELDS.map((field) => <option key={field} value={field}>{field}</option>)}
              <option value="attribute">Attribute</option>
              <option value="skip">Skip</option>
            </select>
          </td>
          <td>
            {choice.target === 'attribute' && <div className="import-attribute">
              <input aria-label={`Attribute key for ${column.name}`} value={choice.key} maxLength={40} autoComplete="off" spellCheck={false}
                onChange={(event) => change(i, { key: event.target.value })} />
              <select aria-label={`Type for ${column.name}`} aria-describedby="import-type-warning" value={choice.type}
                onChange={(event) => change(i, { type: event.target.value as AttributeType })}>
                {TYPE_LABELS.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
              </select>
              {searchable && (choice.type === 'text' || choice.type === 'list') && <p className="admin-help">{searchNote(searchable, choice.key)}</p>}
              {choice.type === 'number' && choice.currency && <p className="admin-help">The {choice.currency} symbol is removed.</p>}
              {choice.type === 'text' && mostly[i] && <p className="admin-help">
                {count(mostly[i].numbers)} of {count(mostly[i].total)} values are numbers. Choose Number to filter by range; rows with other values will be listed as problems.
              </p>}
            </div>}
            {copy && (clash >= 0
              ? <p className="admin-help">Column {file.columns[clash].name} already provides the filter attribute {FILTER_COPIES[copy]}.</p>
              : <label className="import-check">
                <input type="checkbox" checked={choice.alsoFilter} onChange={(event) => change(i, { alsoFilter: event.target.checked })} />
                <span>Also add as a filter attribute ({FILTER_COPIES[copy]}). The {copy} field itself cannot be filtered.</span>
              </label>)}
          </td>
        </tr>;
      })}</tbody>
    </table>
    {needsLocale && <div className="admin-field import-locale">
      <label htmlFor="import-locale">Locale for all products</label>
      <input id="import-locale" value={locale} onChange={(event) => onLocale(event.target.value)} autoComplete="off" aria-describedby="import-locale-help" />
      <p id="import-locale-help" className="admin-help">A short code of 2 to 16 characters, such as <code>us</code>. A search that asks for a locale finds only products with that code.</p>
    </div>}
    {problems.length > 0 && <div className="admin-error" role="alert"><ul className="import-list">{problems.map((problem) => <li key={problem}>{problem}</li>)}</ul></div>}
    {busy && <Loading label={busy} />}
    <div className="import-actions">
      <button type="button" className="admin-button secondary" onClick={onBack} disabled={busy !== null}>Choose another file</button>
      <button type="button" className="admin-button" onClick={onCheck} disabled={busy !== null}>Check rows</button>
    </div>
  </section>;
}

function ProblemTable({ caption, rows }: { caption: string; rows: Rejection[] }) {
  return <>
    <div className="admin-table-wrap" tabIndex={0} role="region" aria-label={caption}><table className="admin-table">
      <caption>{caption}</caption>
      <thead><tr><th scope="col">Row</th><th scope="col">Product ID</th><th scope="col">Reason</th></tr></thead>
      <tbody>{rows.slice(0, SHOWN_ROWS).map((item) => <tr key={item.row}>
        <td>{item.row}</td><td className="import-sample">{item.productId || '—'}</td><td>{item.reason}</td>
      </tr>)}</tbody>
    </table></div>
    {rows.length > SHOWN_ROWS && <p className="admin-help">And {count(rows.length - SHOWN_ROWS)} more. Download the rejected rows to see them all.</p>}
  </>;
}

const short = (text: string | undefined) => (!text ? '—' : text.length > 80 ? `${text.slice(0, 80)}…` : text);

function Preview({ items }: { items: UploadItem[] }) {
  const caption = `The first ${items.length === 1 ? 'product' : `${items.length} products`} as they will be sent`;
  return <div className="admin-table-wrap" tabIndex={0} role="region" aria-label={caption}><table className="admin-table">
    <caption>{caption}</caption>
    <thead><tr>{['product_id', 'title', 'locale', 'brand', 'color', 'description', 'bullets', 'attributes'].map((name) => <th scope="col" key={name}>{name}</th>)}</tr></thead>
    <tbody>{items.map(({ row, product }) => <tr key={row}>
      <td>{short(product.product_id)}</td><td>{short(product.title)}</td><td>{product.locale}</td><td>{short(product.brand)}</td><td>{short(product.color)}</td>
      <td>{short(product.description)}</td><td>{short(product.bullets)}</td>
      <td>{product.attributes
        ? <ul className="import-list">{Object.entries(product.attributes).map(([key, value]) => <li key={key}><code>{key}</code>: {short(JSON.stringify(value))}</li>)}</ul>
        : '—'}</td>
    </tr>)}</tbody>
  </table></div>;
}

function Running({ progress, cancelling, onCancel }: { progress: Progress; cancelling: boolean; onCancel(): void }) {
  const done = progress.imported + progress.rejected;
  const tenth = progress.total ? Math.floor((done / progress.total) * 10) * 10 : 0;
  // Announced only every 10% and on waiting or cancelling, so a screen reader is not flooded.
  const status = cancelling ? 'Stopping after the current batch.'
    : progress.waitingSeconds !== null ? 'Waiting: the API is busy. Trying again shortly.'
      : `Importing, ${tenth}% done.`;
  return <section className="admin-panel">
    <StepHeading>Importing</StepHeading>
    <label className="admin-label" htmlFor="import-progress">Import progress</label>
    <progress id="import-progress" className="import-progress" max={progress.total} value={done} />
    <p aria-live="polite" className="import-status">{status}</p>
    <p>{count(done)} of {products(progress.total)} processed: {count(progress.imported)} imported, {count(progress.rejected)} rejected.
      {progress.waitingSeconds !== null && ` Waiting ${progress.waitingSeconds} s.`}</p>
    <p className="admin-help">Stay on this screen until it finishes; leaving it or signing out stops the import. Products already sent stay loaded.</p>
    <div className="import-actions">
      <button type="button" className="admin-button secondary" onClick={onCancel} disabled={cancelling}>Cancel</button>
    </div>
  </section>;
}
