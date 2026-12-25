import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Navigate, Route, Routes } from 'react-router';
import '../styles.css';
import './admin.css';
import { createAdminClient } from './api/client';
import { messageFor } from './api/errors';
import { AdminContext, type AdminContextValue } from './context';
import { createKeyStore, hintOf, type KeyStore } from './keyStore';
import { AdminLayout } from './AdminLayout';
import { SignIn } from './SignIn';
import { RulesPage } from './rules/RulesPage';
import { RuleEditorPage } from './rules/RuleEditorPage';
import { PreviewPage } from './rules/PreviewPage';
import { SynonymsPage } from './synonyms/SynonymsPage';
import { SuggestionsPage } from './suggestions/SuggestionsPage';
import { AnalyticsPage } from './analytics/AnalyticsPage';
import { KeysPage } from './keys/KeysPage';
import { ProposalsPage } from './proposals/ProposalsPage';
import { ImportPage } from './import/ImportPage';
import { AttributesPage } from './attributes/AttributesPage';

type Props = { keyStore?: KeyStore; fetchFn?: typeof fetch; baseUrl?: string };

const apiBaseUrl = (): string => {
  const value = import.meta.env.VITE_DISCOVERY_API_URL;
  return typeof value === 'string' ? value.trim() : '';
};

/** The merchandiser console at /admin. Every screen calls the existing catalogue API with the pasted secret key. */
export default function AdminConsole(props: Props) {
  const [keyStore] = useState<KeyStore>(() => props.keyStore ?? createKeyStore());
  const [signedIn, setSignedIn] = useState(() => keyStore.read() !== null);
  const [notice, setNotice] = useState<string | null>(null);
  const signedInRef = useRef(signedIn);
  signedInRef.current = signedIn;

  const signOut = useCallback((reason?: string) => {
    keyStore.clear();
    if (signedInRef.current) setNotice(reason ?? 'You are signed out. The key was removed from this tab.');
    setSignedIn(false);
  }, [keyStore]);

  const client = useMemo(() => createAdminClient({
    baseUrl: props.baseUrl ?? apiBaseUrl(),
    fetchFn: props.fetchFn,
    getKey: () => keyStore.read(),
    onUnauthorized: () => signOut(messageFor(401, null, null)),
  }), [keyStore, props.baseUrl, props.fetchFn, signOut]);

  const [toasts, setToasts] = useState<{ id: number; message: string }[]>([]);
  const nextToast = useRef(0);
  const notify = useCallback((message: string) => {
    nextToast.current += 1;
    const id = nextToast.current;
    setToasts((list) => [...list.slice(-2), { id, message }]);
  }, []);
  const dismissToast = useCallback((id: number) => setToasts((list) => list.filter((toast) => toast.id !== id)), []);

  const [proposalCount, setProposalCount] = useState<number | null>(null);
  const [proposalTick, setProposalTick] = useState(0);
  const refreshProposals = useCallback(() => setProposalTick((tick) => tick + 1), []);
  const key = signedIn ? keyStore.read() : null;
  const hasKey = key !== null;
  useEffect(() => {
    if (!hasKey) { setProposalCount(null); return; }
    let current = true;
    Promise.all([client.listRewrites('suggested'), client.listRules(), client.listSynonyms()]).then(
      ([rewrites, rules, sets]) => {
        if (current) setProposalCount(rewrites.length + rules.filter((rule) => !rule.enabled).length + sets.filter((set) => !set.enabled).length);
      },
      () => { if (current) setProposalCount(null); },
    );
    return () => { current = false; };
  }, [client, hasKey, proposalTick]);

  const value = useMemo<AdminContextValue | null>(
    () => (key ? { client, keyHint: hintOf(key), signOut, notify, proposalCount, refreshProposals } : null),
    [client, key, signOut, notify, proposalCount, refreshProposals],
  );

  if (!value) {
    return <SignIn client={client} keyStore={keyStore} notice={notice} onSignedIn={() => { setNotice(null); setSignedIn(true); }} />;
  }

  return <AdminContext.Provider value={value}>
    <Routes>
      <Route element={<AdminLayout toasts={toasts} onToastClosed={dismissToast} />}>
        <Route index element={<Navigate to="/admin/rules" replace />} />
        <Route path="proposals" element={<ProposalsPage />} />
        <Route path="rules" element={<RulesPage />} />
        <Route path="rules/new" element={<RuleEditorPage />} />
        <Route path="rules/preview" element={<PreviewPage />} />
        <Route path="rules/:ruleId" element={<RuleEditorPage />} />
        <Route path="synonyms" element={<SynonymsPage />} />
        <Route path="suggestions" element={<SuggestionsPage />} />
        <Route path="analytics" element={<AnalyticsPage />} />
        <Route path="import" element={<ImportPage />} />
        <Route path="attributes" element={<AttributesPage />} />
        <Route path="keys" element={<KeysPage />} />
        <Route path="*" element={<Navigate to="/admin/rules" replace />} />
      </Route>
    </Routes>
  </AdminContext.Provider>;
}
