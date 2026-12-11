import { SignupError } from './api';
import type { OidcConfig } from './config';
import { pkceChallenge, randomUrlSafe } from './pkce';

export const PENDING_KEY = 'discovery.signup.oidc';
const MAX_PENDING_MS = 10 * 60 * 1000;

type FetchFn = typeof fetch;
type Endpoints = { authorization_endpoint: string; token_endpoint: string };
export type Callback = { code: string | null; state: string | null; error: string | null; errorDescription: string | null };

const LOCAL_HOSTS = new Set(['localhost', '127.0.0.1', '[::1]']);

function secureEndpoint(value: string): boolean {
  try {
    const url = new URL(value);
    return url.protocol === 'https:' || (url.protocol === 'http:' && LOCAL_HOSTS.has(url.hostname));
  } catch {
    return false;
  }
}

export async function discover(issuer: string, fetchFn: FetchFn = fetch): Promise<Endpoints> {
  const fail = () => new SignupError('Could not read the identity provider configuration.');
  let doc: Record<string, unknown>;
  try {
    const response = await fetchFn(`${issuer.replace(/\/+$/, '')}/.well-known/openid-configuration`);
    if (!response.ok) throw fail();
    doc = await response.json();
  } catch {
    throw fail();
  }
  if (!doc || doc.issuer !== issuer) throw new SignupError('The identity provider reported a different issuer than configured.');
  const { authorization_endpoint: auth, token_endpoint: token } = doc;
  if (typeof auth !== 'string' || typeof token !== 'string') throw fail();
  if (!secureEndpoint(auth) || !secureEndpoint(token)) throw new SignupError('The identity provider endpoints must use https.');
  return { authorization_endpoint: auth, token_endpoint: token };
}

type BeginOptions = { fetchFn?: FetchFn; storage?: Storage; navigate?: (url: string) => void; now?: () => number };

export async function beginSignIn(oidc: OidcConfig, accountName: string, options: BeginOptions = {}): Promise<void> {
  const fetchFn = options.fetchFn ?? fetch;
  const storage = options.storage ?? sessionStorage;
  const navigate = options.navigate ?? ((u: string) => window.location.assign(u));
  const now = options.now ?? Date.now;
  const endpoints = await discover(oidc.issuer, fetchFn);
  const verifier = randomUrlSafe(32);
  const state = randomUrlSafe(16);
  const nonce = randomUrlSafe(16);
  const challenge = await pkceChallenge(verifier);
  storage.setItem(PENDING_KEY, JSON.stringify({ state, verifier, nonce, accountName, createdAt: now() }));
  const url = new URL(endpoints.authorization_endpoint);
  url.searchParams.set('response_type', 'code');
  url.searchParams.set('client_id', oidc.clientId);
  url.searchParams.set('redirect_uri', oidc.redirectUri);
  url.searchParams.set('scope', oidc.scope);
  url.searchParams.set('state', state);
  url.searchParams.set('nonce', nonce);
  url.searchParams.set('code_challenge', challenge);
  url.searchParams.set('code_challenge_method', 'S256');
  navigate(url.toString());
}

export function readCallback(href: string): Callback | null {
  const params = new URL(href).searchParams;
  const code = params.get('code');
  const error = params.get('error');
  if (code === null && error === null) return null;
  return { code, state: params.get('state'), error, errorDescription: params.get('error_description') };
}

type CompleteOptions = { fetchFn?: FetchFn; storage?: Storage; now?: () => number };
type Pending = { state: string; verifier: string; nonce: string; accountName: string; createdAt: number };

function decodePayload(token: string): Record<string, unknown> | null {
  const part = token.split('.')[1];
  if (!part) return null;
  try {
    const padded = part.replace(/-/g, '+').replace(/_/g, '/');
    const binary = atob(padded + '='.repeat((4 - (padded.length % 4)) % 4));
    const bytes = Uint8Array.from(binary, (c) => c.charCodeAt(0));
    const parsed = JSON.parse(new TextDecoder().decode(bytes));
    return parsed && typeof parsed === 'object' ? parsed : null;
  } catch {
    return null;
  }
}

export async function completeSignIn(oidc: OidcConfig, callback: Callback, options: CompleteOptions = {}): Promise<{ idToken: string; accountName: string }> {
  const fetchFn = options.fetchFn ?? fetch;
  const storage = options.storage ?? sessionStorage;
  const now = options.now ?? Date.now;
  const raw = storage.getItem(PENDING_KEY);
  storage.removeItem(PENDING_KEY);
  let pending: Pending | null = null;
  try { pending = raw ? JSON.parse(raw) : null; } catch { pending = null; }
  if (!pending || typeof pending.createdAt !== 'number') throw new SignupError('No sign-in is in progress. Start again.');
  if (now() - pending.createdAt > MAX_PENDING_MS) throw new SignupError('The sign-in took too long. Start again.');
  if (callback.error) {
    const code = /^[a-z_]{1,64}$/.test(callback.error) ? ` (${callback.error})` : '';
    throw new SignupError(`Sign-in was cancelled or refused${code}.`);
  }
  if (!callback.code || callback.state !== pending.state) throw new SignupError('The sign-in response did not match this browser session. Start again.');
  const endpoints = await discover(oidc.issuer, fetchFn);
  let tokenBody: Record<string, unknown>;
  try {
    const response = await fetchFn(endpoints.token_endpoint, {
      method: 'POST',
      headers: { 'content-type': 'application/x-www-form-urlencoded' },
      body: new URLSearchParams({
        grant_type: 'authorization_code',
        code: callback.code,
        redirect_uri: oidc.redirectUri,
        client_id: oidc.clientId,
        code_verifier: pending.verifier,
      }).toString(),
    });
    if (!response.ok) throw new Error('token');
    tokenBody = await response.json();
  } catch {
    throw new SignupError('The identity provider did not complete the sign-in. Start again.');
  }
  const idToken = tokenBody?.id_token;
  if (typeof idToken !== 'string') throw new SignupError('The identity provider did not return an ID token.');
  const payload = decodePayload(idToken);
  const aud = payload?.aud;
  const audOk = typeof aud === 'string' ? aud === oidc.clientId : Array.isArray(aud) && aud.includes(oidc.clientId);
  if (!payload || payload.nonce !== pending.nonce || payload.iss !== oidc.issuer || !audOk) {
    throw new SignupError('The ID token did not match this sign-in. Start again.');
  }
  return { idToken, accountName: pending.accountName };
}
