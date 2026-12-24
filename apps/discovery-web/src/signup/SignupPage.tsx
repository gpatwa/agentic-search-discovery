import { Compass } from 'lucide-react';
import { useEffect, useRef, useState, type FormEvent } from 'react';
import '../styles.css';
import './signup.css';
import { createAccount, SignupError, type CreatedAccount } from './api';
import { signupConfigFromEnv, type SignupConfig } from './config';
import { beginSignIn, completeSignIn, readCallback } from './oidc';

type Props = {
  config?: SignupConfig;
  fetchFn?: typeof fetch;
  storage?: Storage;
  navigate?: (url: string) => void;
};

const messageOf = (error: unknown): string => (error instanceof SignupError ? error.message : 'Sign-up failed. Try again.');

function NextSteps({ quickstartUrl }: { quickstartUrl: string }) {
  return <section className="signup-panel" aria-label="Next steps">
    <h2>Next steps</h2>
    <ol>
      <li><a href={quickstartUrl} target="_blank" rel="noreferrer">Read the quickstart</a></li>
      <li>Call the API from your server with the <code>X-API-Key</code> header. Never put the key in a web page.</li>
      <li>Try it from a shell:
        <pre>{`curl -H "X-API-Key: $DISCOVERY_API_KEY" ${window.location.origin}/api/discovery/v1/account`}</pre>
      </li>
    </ol>
  </section>;
}

export default function SignupPage(props: Props) {
  const config = props.config ?? signupConfigFromEnv(import.meta.env);
  const fetchFn = props.fetchFn ?? ((...args: Parameters<typeof fetch>) => fetch(...args));
  const [name, setName] = useState('');
  const [busy, setBusy] = useState(false);
  const [finishing, setFinishing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [account, setAccount] = useState<CreatedAccount | null>(null);
  const [done, setDone] = useState(false);
  const [copyStatus, setCopyStatus] = useState<string | null>(null);
  const handled = useRef(false);

  const available = config.mode === 'open' || (config.mode === 'verified' && config.oidc !== null);

  useEffect(() => {
    if (handled.current) return;
    handled.current = true;
    if (config.mode !== 'verified' || !config.oidc) return;
    const callback = readCallback(window.location.href);
    if (!callback) return;
    window.history.replaceState(null, '', window.location.pathname);
    const oidc = config.oidc;
    setFinishing(true);
    void (async () => {
      try {
        const { idToken, accountName } = await completeSignIn(oidc, callback, { fetchFn, storage: props.storage });
        setAccount(await createAccount(config.apiBaseUrl, accountName, idToken, fetchFn));
      } catch (caught) {
        setError(messageOf(caught));
      } finally {
        setFinishing(false);
      }
    })();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    const trimmed = name.trim();
    if (!trimmed || busy) return;
    setBusy(true);
    setError(null);
    try {
      if (config.mode === 'verified' && config.oidc) {
        await beginSignIn(config.oidc, trimmed, { fetchFn, storage: props.storage, navigate: props.navigate });
      } else {
        setAccount(await createAccount(config.apiBaseUrl, trimmed, null, fetchFn));
      }
    } catch (caught) {
      setError(messageOf(caught));
    } finally {
      setBusy(false);
    }
  };

  const copy = async () => {
    if (!account) return;
    try {
      await navigator.clipboard.writeText(account.api_key);
      setCopyStatus('Copied');
    } catch {
      setCopyStatus('Copy failed. Select the key and copy it by hand.');
    }
  };

  const stored = () => { setAccount(null); setCopyStatus(null); setDone(true); };
  const verified = config.mode === 'verified';

  return <main className="shell signup">
    <header className="topbar"><div className="brand"><Compass size={22} /><span>AGENTIC SEARCH DISCOVERY</span></div></header>
    <h1>Create a catalogue API account</h1>
    {!available && <section className="signup-panel" aria-label="Sign-up not available">
      <p>Sign-up is not available on this server.</p>
      <NextSteps quickstartUrl={config.quickstartUrl} />
    </section>}
    {available && finishing && <p role="status" className="signup-status">Finishing sign-in…</p>}
    {error && <p role="alert" className="signup-error">{error}</p>}
    {available && !finishing && !account && !done && <form className="signup-panel" onSubmit={(event) => void submit(event)}>
      <label htmlFor="signup-name">Account name</label>
      <input id="signup-name" value={name} onChange={(event) => setName(event.target.value)} required maxLength={120} autoComplete="off" />
      {verified && <p className="signup-note">You'll sign in with your identity provider, then come back here.</p>}
      <button type="submit" disabled={busy}>{verified ? 'Continue to sign-in' : 'Create account'}</button>
    </form>}
    {account && <>
      <section className="signup-panel" aria-label="New account key">
        <h2>Your API key</h2>
        <p>Account: <strong>{account.name}</strong> <span className="signup-id">{account.account_id}</span></p>
        <input className="signup-key" aria-label="API key" readOnly value={account.api_key} spellCheck={false} autoComplete="off" />
        <div className="signup-actions">
          <button type="button" onClick={() => void copy()}>Copy key</button>
          {copyStatus && <span role="status">{copyStatus}</span>}
        </div>
        <p role="alert" className="signup-warning"><strong>Store it now. It won't be shown again.</strong></p>
        <button type="button" onClick={stored}>I've stored my key</button>
      </section>
      <NextSteps quickstartUrl={config.quickstartUrl} />
    </>}
    {done && <p role="status" className="signup-status">Done. Your key is no longer shown on this page.</p>}
  </main>;
}
