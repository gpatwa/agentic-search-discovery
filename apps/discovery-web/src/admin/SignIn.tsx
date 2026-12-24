import { Compass, KeyRound } from 'lucide-react';
import { useEffect, useRef, useState, type FormEvent } from 'react';
import type { AdminClient } from './api/client';
import { errorMessage } from './api/errors';
import type { KeyStore } from './keyStore';
import { keyRefusal } from './keyStore';

type Props = { client: AdminClient; keyStore: KeyStore; notice: string | null; onSignedIn(): void };

/** Sign-in by pasting the account's secret key. The key is checked with GET /v1/account before it is kept. */
export function SignIn({ client, keyStore, notice, onSignedIn }: Props) {
  const [value, setValue] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const input = useRef<HTMLInputElement>(null);
  useEffect(() => { input.current?.focus(); }, []);

  async function submit(event: FormEvent) {
    event.preventDefault();
    const refusal = keyRefusal(value);
    if (refusal) { setError(refusal); input.current?.focus(); return; }
    setBusy(true); setError(null);
    keyStore.save(value.trim());
    try {
      await client.account();
      setValue('');
      onSignedIn();
    } catch (failure) {
      keyStore.clear();
      setError(errorMessage(failure));
      setBusy(false);
      input.current?.focus();
    }
  }

  return <main className="admin-signin">
    <div className="brand"><Compass size={22} aria-hidden="true" /><span>AGENTIC SEARCH DISCOVERY / ADMIN</span></div>
    <h1>Sign in to the console</h1>
    {notice && <p className="admin-signin-notice" role="status">{notice}</p>}
    <form className="admin-panel" onSubmit={(event) => void submit(event)} noValidate>
      <label htmlFor="admin-api-key">Secret API key</label>
      <input
        ref={input} id="admin-api-key" name="admin-api-key" type="password" autoComplete="off" spellCheck={false}
        autoCapitalize="off" value={value} onChange={(event) => setValue(event.target.value)}
        aria-describedby="admin-api-key-help" aria-invalid={error ? true : undefined}
        aria-errormessage={error ? 'admin-api-key-error' : undefined}
      />
      <p id="admin-api-key-help" className="admin-help">
        Paste the account's secret key (it starts with <code>dsk_</code>). It is kept in this tab only and removed when
        you close the tab or sign out. Public <code>dpk_</code> keys cannot manage the account.
      </p>
      {error && <p id="admin-api-key-error" className="admin-error" role="alert">{error}</p>}
      <button type="submit" className="admin-button" disabled={busy}><KeyRound size={16} aria-hidden="true" />{busy ? 'Checking the key…' : 'Sign in'}</button>
    </form>
    <p className="admin-help">No account yet? <a href="/signup">Sign up</a> to get a key.</p>
  </main>;
}
