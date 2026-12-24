import { useState, type ReactNode } from 'react';
import { Link } from 'react-router';
import { errorMessage } from '../api/errors';
import type { QueryRewrite, Rule, SynonymSet } from '../api/types';
import { ConfirmDialog, EmptyState, ErrorNotice, formatDateTime, Loading, PageHeader } from '../components';
import { useAdmin, useLoad, type Loaded } from '../context';
import { describeActions, describeCondition, describeSchedule, ruleBody, turnOnText } from '../rules/RulesPage';
import { sourceLabel, summarySynonym, synonymBody } from '../synonyms/SynonymsPage';
import { RewriteSuggestionsPanel } from './RewriteSuggestionsPanel';
import './proposals.css';

const previewNote = (noun: 'rule' | 'set') =>
  `Preview shows today's live results. A disabled ${noun} is not applied in the preview, so it shows what shoppers see now, not what this ${noun} would do.`;
const previewHref = (query: string) => `/admin/rules/preview?query=${encodeURIComponent(query)}`;

type Pending =
  | { kind: 'approve'; rewrite: QueryRewrite }
  | { kind: 'reject'; rewrite: QueryRewrite }
  | { kind: 'rule'; rule: Rule }
  | { kind: 'set'; set: SynonymSet };

function Section<T>({ id, title, count, load, loadingLabel, emptyText, children }: {
  id: string; title: string; count: number | null; load: Loaded<T[]>; loadingLabel: string; emptyText: string; children: ReactNode;
}) {
  return <section className="proposals-section" aria-labelledby={id}>
    <h2 id={id}>{title}{count !== null && <span className="proposals-count"> ({count})</span>}</h2>
    {load.error && <ErrorNotice message={load.error} onRetry={load.reload} />}
    {load.loading && !load.data && <Loading label={loadingLabel} />}
    {load.data && count === 0 && <EmptyState>{emptyText}</EmptyState>}
    {load.data && count !== 0 && children}
  </section>;
}

export function ProposalsPage() {
  const { client, notify, refreshProposals } = useAdmin();
  const rewrites = useLoad((c) => c.listRewrites('suggested'));
  const rules = useLoad((c) => c.listRules());
  const sets = useLoad((c) => c.listSynonyms());
  const [pending, setPending] = useState<Pending | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const disabledRules = rules.data ? rules.data.filter((rule) => !rule.enabled) : null;
  const disabledSets = sets.data ? sets.data.filter((set) => !set.enabled) : null;
  const allEmpty = rewrites.data?.length === 0 && disabledRules?.length === 0 && disabledSets?.length === 0;

  const open = (next: Pending) => { setError(null); setPending(next); };

  async function confirm() {
    if (!pending) return;
    setBusy(true); setError(null);
    try {
      if (pending.kind === 'approve') {
        await client.approveRewrite(pending.rewrite.rewrite_id);
        notify('Rewrite approved');
        rewrites.reload();
      } else if (pending.kind === 'reject') {
        await client.rejectRewrite(pending.rewrite.rewrite_id);
        notify('Rewrite rejected');
        rewrites.reload();
      } else if (pending.kind === 'rule') {
        await client.replaceRule(pending.rule.rule_id, ruleBody(pending.rule, { enabled: true }));
        notify('Rule turned on');
        rules.reload();
      } else {
        await client.replaceSynonyms(pending.set.synonym_id, synonymBody(pending.set, true));
        notify('Synonym set turned on');
        sets.reload();
      }
      setPending(null);
      refreshProposals();
    } catch (failure) {
      setError(errorMessage(failure));
    } finally { setBusy(false); }
  }

  const dialog = (() => {
    if (!pending) return { title: '', label: '', tone: 'primary' as const, body: null as ReactNode };
    switch (pending.kind) {
      case 'approve': return {
        title: 'Approve this rewrite?', label: 'Approve rewrite', tone: 'primary' as const,
        body: <p>When a search for “{pending.rewrite.query}” finds nothing, search will use “{pending.rewrite.rewrite}” instead. It found {pending.rewrite.products_found} {pending.rewrite.products_found === 1 ? 'product' : 'products'} when checked.</p>,
      };
      case 'reject': return {
        title: 'Reject this rewrite?', label: 'Reject rewrite', tone: 'danger' as const,
        body: <p>The rewrite from “{pending.rewrite.query}” to “{pending.rewrite.rewrite}” is kept as rejected and never used in search.</p>,
      };
      case 'rule': return {
        title: 'Turn on this rule?', label: 'Turn on rule', tone: 'primary' as const, body: <p>{turnOnText(pending.rule)}</p>,
      };
      default: return {
        title: 'Turn on this synonym set?', label: 'Turn on synonym set', tone: 'primary' as const,
        body: <p>Searches will use {summarySynonym(pending.set)} from the next search.</p>,
      };
    }
  })();

  return <>
    <PageHeader title="Proposals"
      description="What AI agents proposed through MCP, and other items waiting for a person. Nothing here changes search until you approve it or turn it on." />
    <RewriteSuggestionsPanel onRunFinished={() => { rewrites.reload(); refreshProposals(); }} />
    {allEmpty && <EmptyState>Nothing is waiting for review. Proposals from AI agents, turned-off rules and synonym sets will appear here.</EmptyState>}

    <Section id="proposals-rewrites" title="Rewrites waiting for review" count={rewrites.data?.length ?? null} load={rewrites}
      loadingLabel="Loading rewrites…" emptyText="No rewrites are waiting for review.">
      <p className="admin-help">Preview shows today's results for the rewrite text, which is what a shopper would see after approval when their query finds nothing.</p>
      <div className="admin-table-wrap"><table className="admin-table">
        <caption>Suggested rewrites</caption>
        <thead><tr>
          <th scope="col">Query</th><th scope="col">Rewrite</th><th scope="col">Products found</th><th scope="col">Source</th><th scope="col">Actions</th>
        </tr></thead>
        <tbody>{(rewrites.data ?? []).map((item) => <tr key={item.rewrite_id}>
          <td>{item.query}</td>
          <td>{item.rewrite}</td>
          <td>{item.products_found}{item.sample_product_ids.length > 0 && <div className="admin-sample-ids">{item.sample_product_ids.join(', ')}</div>}</td>
          <td className="admin-source">{sourceLabel(item.source)}<code>{item.source}</code></td>
          <td><div className="admin-row-actions">
            <Link to={previewHref(item.rewrite)} className="admin-button secondary small" aria-label={`Preview rewrite for ${item.query}`}>Preview</Link>
            <button type="button" className="admin-button small" aria-label={`Approve rewrite for ${item.query}`} onClick={() => open({ kind: 'approve', rewrite: item })}>Approve…</button>
            <button type="button" className="admin-button secondary small" aria-label={`Reject rewrite for ${item.query}`} onClick={() => open({ kind: 'reject', rewrite: item })}>Reject…</button>
          </div></td>
        </tr>)}</tbody>
      </table></div>
    </Section>

    <Section id="proposals-rules" title="Disabled rules" count={disabledRules?.length ?? null} load={{ ...rules, data: disabledRules }}
      loadingLabel="Loading rules…" emptyText="No rules are turned off.">
      <p className="admin-help">Rules do not record who created them, so this lists every disabled rule, including ones a person turned off. A rule an AI agent creates is always disabled.</p>
      <p className="admin-help">{previewNote('rule')}</p>
      <div className="admin-table-wrap"><table className="admin-table">
        <caption>Disabled rules</caption>
        <thead><tr>
          <th scope="col">Name</th><th scope="col">When</th><th scope="col">Actions</th><th scope="col">Schedule</th><th scope="col">Row actions</th>
        </tr></thead>
        <tbody>{(disabledRules ?? []).map((rule) => <tr key={rule.rule_id}>
          <td><Link to={`/admin/rules/${encodeURIComponent(rule.rule_id)}`}>{rule.name}</Link></td>
          <td>{describeCondition(rule)}</td>
          <td>{describeActions(rule)}</td>
          <td>{describeSchedule(rule)}</td>
          <td><div className="admin-row-actions">
            {rule.condition.query && <Link to={previewHref(rule.condition.query)} className="admin-button secondary small"
              aria-label={`Preview live results for rule ${rule.name}`}>Preview</Link>}
            <button type="button" className="admin-button small" aria-label={`Turn on rule ${rule.name}`} onClick={() => open({ kind: 'rule', rule })}>Turn on…</button>
          </div></td>
        </tr>)}</tbody>
      </table></div>
    </Section>

    <Section id="proposals-sets" title="Disabled synonym sets" count={disabledSets?.length ?? null} load={{ ...sets, data: disabledSets }}
      loadingLabel="Loading synonym sets…" emptyText="No synonym sets are turned off.">
      <p className="admin-help">Synonym sets do not record who created them, so this lists every disabled set, including ones a person turned off. A set an AI agent creates is always disabled.</p>
      <p className="admin-help">{previewNote('set')}</p>
      <div className="admin-table-wrap"><table className="admin-table">
        <caption>Disabled synonym sets</caption>
        <thead><tr><th scope="col">Kind</th><th scope="col">Terms</th><th scope="col">Added</th><th scope="col">Row actions</th></tr></thead>
        <tbody>{(disabledSets ?? []).map((set) => {
          const summary = summarySynonym(set);
          const first = set.kind === 'one_way' ? set.input : set.terms[0];
          return <tr key={set.synonym_id}>
            <td>{set.kind === 'two_way' ? 'Both ways' : 'One way'}</td>
            <td>{summary}</td>
            <td>{formatDateTime(set.created_at)}</td>
            <td><div className="admin-row-actions">
              {first && <Link to={previewHref(first)} className="admin-button secondary small" aria-label={`Preview live results for synonym set ${summary}`}>Preview</Link>}
              <button type="button" className="admin-button small" aria-label={`Turn on synonym set ${summary}`} onClick={() => open({ kind: 'set', set })}>Turn on…</button>
            </div></td>
          </tr>;
        })}</tbody>
      </table></div>
    </Section>

    <ConfirmDialog open={pending !== null} title={dialog.title} confirmLabel={dialog.label} tone={dialog.tone}
      busy={busy} error={error} onConfirm={() => { void confirm(); }} onCancel={() => setPending(null)}>
      {dialog.body}
    </ConfirmDialog>
  </>;
}
