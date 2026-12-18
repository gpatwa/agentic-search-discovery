import * as Switch from '@radix-ui/react-switch';
import { useEffect, useState } from 'react';
import { Link } from 'react-router';
import { errorMessage } from '../api/errors';
import type { Rule, RuleBody } from '../api/types';
import { ConfirmDialog, EmptyState, ErrorNotice, formatDateTime, Loading, PageHeader } from '../components';
import { useAdmin, useLoad } from '../context';
import './rules.css';

const plural = (count: number, one: string, many: string) => `${count} ${count === 1 ? one : many}`;

export function ruleBody(rule: Rule, over: Partial<RuleBody> = {}): RuleBody {
  return {
    name: rule.name, enabled: rule.enabled, condition: rule.condition, priority: rule.priority,
    starts_at: rule.starts_at, ends_at: rule.ends_at, pins: rule.pins, boosts: rule.boosts, hide: rule.hide, ...over,
  };
}

export function describeCondition(rule: Rule): string {
  if (rule.condition.match === 'is') return `Query is “${rule.condition.query ?? ''}”`;
  if (rule.condition.match === 'contains') return `Query contains “${rule.condition.query ?? ''}”`;
  return 'Every query';
}

export function describeActions(rule: Rule): string {
  const buries = rule.boosts.filter((boost) => boost.factor < 1).length;
  const boosts = rule.boosts.length - buries;
  const parts: string[] = [];
  if (rule.pins.length) parts.push(plural(rule.pins.length, 'pin', 'pins'));
  if (boosts) parts.push(plural(boosts, 'boost', 'boosts'));
  if (buries) parts.push(plural(buries, 'bury', 'buries'));
  if (rule.hide.length) parts.push(`${rule.hide.length} hidden`);
  return parts.length ? parts.join(' · ') : 'No actions';
}

export function describeSchedule(rule: Rule): string {
  if (rule.starts_at && rule.ends_at) return `${formatDateTime(rule.starts_at)} – ${formatDateTime(rule.ends_at)}`;
  if (rule.starts_at) return `From ${formatDateTime(rule.starts_at)}`;
  if (rule.ends_at) return `Until ${formatDateTime(rule.ends_at)}`;
  return 'Always';
}

/** What turning a rule on will do, in the words the confirmation shows. */
export const turnOnText = (rule: Rule): string =>
  `“${rule.name}” will apply to the next search: ${describeCondition(rule)}; ${describeActions(rule)}; schedule ${describeSchedule(rule)}.`;

export function RulesPage() {
  const { client, notify, refreshProposals } = useAdmin();
  const { data, error, loading, reload } = useLoad((c) => c.listRules());
  const [overrides, setOverrides] = useState<Record<string, Rule>>({});
  const [saving, setSaving] = useState<string | null>(null);
  const [toToggle, setToToggle] = useState<{ rule: Rule; next: boolean } | null>(null);
  const [toggleError, setToggleError] = useState<string | null>(null);
  const [deleting, setDeleting] = useState<Rule | null>(null);
  const [deleteBusy, setDeleteBusy] = useState(false);
  const [deleteError, setDeleteError] = useState<string | null>(null);

  useEffect(() => { setOverrides({}); }, [data]);

  const toggle = async () => {
    if (!toToggle) return;
    const { rule, next: enabled } = toToggle;
    setSaving(rule.rule_id);
    setToggleError(null);
    try {
      const saved = await client.replaceRule(rule.rule_id, ruleBody(rule, { enabled }));
      setOverrides((previous) => ({ ...previous, [rule.rule_id]: saved }));
      notify(enabled ? 'Rule enabled' : 'Rule disabled');
      setToToggle(null);
      refreshProposals();
    } catch (failure) {
      setToggleError(errorMessage(failure));
    } finally {
      setSaving(null);
    }
  };

  const remove = async () => {
    if (!deleting) return;
    setDeleteBusy(true);
    setDeleteError(null);
    try {
      await client.deleteRule(deleting.rule_id);
      notify('Rule deleted');
      setDeleting(null);
      reload();
      refreshProposals();
    } catch (failure) {
      setDeleteError(errorMessage(failure));
    } finally {
      setDeleteBusy(false);
    }
  };

  const rules = (data ?? []).map((rule) => overrides[rule.rule_id] ?? rule);

  return <>
    <PageHeader
      title="Merchandising rules"
      description="Rules apply to the next search, with no re-index. Pin a product to a position, boost or bury products, or hide them."
      actions={<>
        <Link to="/admin/rules/new" className="admin-button">New rule</Link>
        <Link to="/admin/rules/preview" className="admin-button secondary">Preview a query</Link>
      </>}
    />
    {error && <ErrorNotice message={error} onRetry={reload} />}
    {loading && !data && <Loading label="Loading rules…" />}
    {data && rules.length === 0 && <EmptyState>
      No rules yet. <Link to="/admin/rules/new">Create your first rule</Link> to change how search results are ordered.
    </EmptyState>}
    {rules.length > 0 && <div className="admin-table-wrap">
      <table className="admin-table">
        <caption>Rules, highest priority first</caption>
        <thead><tr>
          <th scope="col">Name</th><th scope="col">When</th><th scope="col">Actions</th>
          <th scope="col" className="number">Priority</th><th scope="col">Schedule</th><th scope="col">Enabled</th><th scope="col">Row actions</th>
        </tr></thead>
        <tbody>
          {rules.map((rule) => <tr key={rule.rule_id}>
            <td>{rule.name}</td>
            <td>{describeCondition(rule)}</td>
            <td>{describeActions(rule)}</td>
            <td className="number">{rule.priority}</td>
            <td>{describeSchedule(rule)}</td>
            <td>
              <Switch.Root className="admin-switch" checked={rule.enabled} disabled={saving !== null}
                aria-label={`Enable rule ${rule.name}`} onCheckedChange={(next) => { setToggleError(null); setToToggle({ rule, next }); }}>
                <Switch.Thumb className="admin-switch-thumb" />
              </Switch.Root>
            </td>
            <td><div className="admin-row-actions">
              <Link to={`/admin/rules/${encodeURIComponent(rule.rule_id)}`} className="admin-button secondary small" aria-label={`Edit rule ${rule.name}`}>Edit</Link>
              {rule.condition.query && <Link to={`/admin/rules/preview?query=${encodeURIComponent(rule.condition.query)}`}
                className="admin-button secondary small" aria-label={`Preview rule ${rule.name}`}>Preview</Link>}
              <button type="button" className="admin-button danger small" aria-label={`Delete rule ${rule.name}`}
                onClick={() => { setDeleteError(null); setDeleting(rule); }}>Delete</button>
            </div></td>
          </tr>)}
        </tbody>
      </table>
    </div>}
    <ConfirmDialog open={toToggle !== null} tone={toToggle?.next === false ? 'danger' : 'primary'}
      title={toToggle?.next === false ? 'Turn off this rule?' : 'Turn on this rule?'}
      confirmLabel={toToggle?.next === false ? 'Turn off rule' : 'Turn on rule'}
      busy={saving !== null} error={toggleError} onConfirm={() => { void toggle(); }} onCancel={() => setToToggle(null)}>
      {toToggle && (toToggle.next
        ? <p>{turnOnText(toToggle.rule)}</p>
        : <p>Searches stop using “{toToggle.rule.name}” from the next search. The rule is kept.</p>)}
    </ConfirmDialog>
    <ConfirmDialog open={deleting !== null} title="Delete this rule?" confirmLabel="Delete rule" busy={deleteBusy} error={deleteError}
      onConfirm={() => { void remove(); }} onCancel={() => setDeleting(null)}>
      <p>This deletes the rule “{deleting?.name}”. Searches stop using it straight away. This cannot be undone.</p>
    </ConfirmDialog>
  </>;
}
