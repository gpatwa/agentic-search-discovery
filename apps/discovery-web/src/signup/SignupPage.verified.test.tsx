import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import SignupPage from './SignupPage';
import type { SignupConfig } from './config';
import { PENDING_KEY } from './oidc';
import { base64UrlEncode, pkceChallenge } from './pkce';

const ISSUER = 'http://127.0.0.1:9999/realm';
const CLIENT = 'client-1';
const REDIRECT = 'http://localhost:3000/signup';
const API_KEY = 'sk_verified_SECRET987654';
const config: SignupConfig = {
  mode: 'verified', apiBaseUrl: '', quickstartUrl: 'https://docs.example/q',
  oidc: { issuer: ISSUER, clientId: CLIENT, redirectUri: REDIRECT, scope: 'openid email' },
};

const enc = new TextEncoder();
const b64json = (value: unknown) => base64UrlEncode(enc.encode(JSON.stringify(value)));
let keyPair: CryptoKeyPair;
let jwk: JsonWebKey;

async function signToken(claims: Record<string, unknown>): Promise<string> {
  const signingInput = `${b64json({ alg: 'RS256', typ: 'JWT', kid: 'k1' })}.${b64json(claims)}`;
  const sig = await crypto.subtle.sign('RSASSA-PKCS1-v1_5', keyPair.privateKey, enc.encode(signingInput));
  return `${signingInput}.${base64UrlEncode(new Uint8Array(sig))}`;
}

beforeAll(async () => {
  keyPair = await crypto.subtle.generateKey({ name: 'RSASSA-PKCS1-v1_5', modulusLength: 2048, publicExponent: new Uint8Array([1, 0, 1]), hash: 'SHA-256' }, true, ['sign', 'verify']);
  jwk = await crypto.subtle.exportKey('jwk', keyPair.publicKey);
});

type Opts = { wrongNonce?: boolean; issuerInDoc?: string };

function fakeWorld(opts: Opts = {}) {
  const state = { authorizeUrl: null as URL | null, tokenCalls: 0, apiCalls: 0, apiAuth: '', idToken: '', apiVerified: false };
  const fetchFn = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url === `${ISSUER}/.well-known/openid-configuration`) {
      return new Response(JSON.stringify({
        issuer: opts.issuerInDoc ?? ISSUER,
        authorization_endpoint: `${ISSUER}/auth`, token_endpoint: `${ISSUER}/token`, jwks_uri: `${ISSUER}/jwks`,
      }), { status: 200 });
    }
    if (url === `${ISSUER}/token`) {
      state.tokenCalls += 1;
      const form = new URLSearchParams(String(init?.body));
      const authz = state.authorizeUrl!;
      const ok = form.get('grant_type') === 'authorization_code' && form.get('code') === 'fake-code' && form.get('client_id') === CLIENT
        && form.get('redirect_uri') === REDIRECT && (await pkceChallenge(form.get('code_verifier') ?? '')) === authz.searchParams.get('code_challenge');
      if (!ok) return new Response('{"error":"invalid_grant"}', { status: 400 });
      const now = Math.floor(Date.now() / 1000);
      state.idToken = await signToken({
        iss: ISSUER, aud: CLIENT, sub: 'user-1', email_verified: true, exp: now + 300, iat: now,
        nonce: opts.wrongNonce ? 'wrong-nonce' : authz.searchParams.get('nonce'),
      });
      return new Response(JSON.stringify({ id_token: state.idToken }), { status: 200 });
    }
    if (url === '/api/discovery/v1/accounts') {
      state.apiCalls += 1;
      const auth = new Headers(init?.headers).get('authorization') ?? '';
      state.apiAuth = auth;
      const token = auth.replace(/^Bearer /, '');
      const [h, p, s] = token.split('.');
      const pad = (v: string) => { const x = v.replace(/-/g, '+').replace(/_/g, '/'); return x + '='.repeat((4 - (x.length % 4)) % 4); };
      const sig = Uint8Array.from(atob(pad(s)), (c) => c.charCodeAt(0));
      const pub = await crypto.subtle.importKey('jwk', jwk, { name: 'RSASSA-PKCS1-v1_5', hash: 'SHA-256' }, false, ['verify']);
      const valid = await crypto.subtle.verify('RSASSA-PKCS1-v1_5', pub, sig, enc.encode(`${h}.${p}`));
      const claims = JSON.parse(atob(pad(p)));
      state.apiVerified = valid;
      if (!valid || claims.aud !== CLIENT || claims.iss !== ISSUER || claims.email_verified !== true) return new Response('{}', { status: 401 });
      return new Response(JSON.stringify({ account_id: 'acc_9', name: JSON.parse(String(init?.body)).name, api_key: API_KEY, key_hint: '4321' }), { status: 201 });
    }
    return new Response('{}', { status: 404 });
  });
  return { state, fetchFn: fetchFn as unknown as typeof fetch };
}

async function startSignIn(world: ReturnType<typeof fakeWorld>) {
  const navigate = vi.fn((u: string) => { world.state.authorizeUrl = new URL(u); });
  const view = render(<SignupPage config={config} fetchFn={world.fetchFn} navigate={navigate} />);
  fireEvent.change(screen.getByLabelText('Account name'), { target: { value: 'Acme' } });
  expect(screen.getByText("You'll sign in with your identity provider, then come back here.")).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Continue to sign-in' }));
  await waitFor(() => expect(navigate).toHaveBeenCalled());
  view.unmount();
  return world.state.authorizeUrl!;
}

function comeBack(world: ReturnType<typeof fakeWorld>, state: string) {
  window.history.pushState({}, '', `/signup?code=fake-code&state=${encodeURIComponent(state)}`);
  render(<SignupPage config={config} fetchFn={world.fetchFn} />);
}

describe('verified sign-up with a fake OIDC issuer', () => {
  beforeEach(() => { window.history.pushState({}, '', '/'); sessionStorage.clear(); });
  afterEach(() => { window.history.pushState({}, '', '/'); sessionStorage.clear(); vi.restoreAllMocks(); });

  it('completes the authorization code + PKCE flow', async () => {
    const world = fakeWorld();
    const authz = await startSignIn(world);
    expect(authz.origin + authz.pathname).toBe(`${ISSUER}/auth`);
    const p = authz.searchParams;
    expect(p.get('response_type')).toBe('code');
    expect(p.get('client_id')).toBe(CLIENT);
    expect(p.get('redirect_uri')).toBe(REDIRECT);
    expect(p.get('scope')).toContain('openid');
    expect(p.get('code_challenge_method')).toBe('S256');
    expect(p.get('code_challenge')).toBeTruthy();
    expect(sessionStorage.getItem(PENDING_KEY)).not.toBeNull();

    comeBack(world, p.get('state')!);
    expect(await screen.findByLabelText('API key')).toHaveValue(API_KEY);
    expect(window.location.search).toBe('');
    expect(sessionStorage.getItem(PENDING_KEY)).toBeNull();
    expect(world.state.apiAuth).toBe(`Bearer ${world.state.idToken}`);
    expect(world.state.apiVerified).toBe(true);
    expect(sessionStorage.length).toBe(0);
  });

  it('rejects a state mismatch without calling the token endpoint', async () => {
    const world = fakeWorld();
    await startSignIn(world);
    comeBack(world, 'other-state');
    expect(await screen.findByRole('alert')).toBeInTheDocument();
    expect(world.state.tokenCalls).toBe(0);
    expect(world.state.apiCalls).toBe(0);
  });

  it('rejects a nonce mismatch before calling the API', async () => {
    const world = fakeWorld({ wrongNonce: true });
    const authz = await startSignIn(world);
    comeBack(world, authz.searchParams.get('state')!);
    expect(await screen.findByRole('alert')).toBeInTheDocument();
    expect(world.state.tokenCalls).toBe(1);
    expect(world.state.apiCalls).toBe(0);
  });

  it('shows the cancelled message for an error callback', async () => {
    const world = fakeWorld();
    await startSignIn(world);
    window.history.pushState({}, '', '/signup?error=access_denied&state=x');
    render(<SignupPage config={config} fetchFn={world.fetchFn} />);
    expect(await screen.findByRole('alert')).toHaveTextContent('Sign-in was cancelled or refused (access_denied)');
    expect(world.state.tokenCalls).toBe(0);
  });

  it('rejects a discovery document with a different issuer', async () => {
    const world = fakeWorld({ issuerInDoc: 'http://127.0.0.1:9999/other' });
    const navigate = vi.fn();
    render(<SignupPage config={config} fetchFn={world.fetchFn} navigate={navigate} />);
    fireEvent.change(screen.getByLabelText('Account name'), { target: { value: 'Acme' } });
    fireEvent.click(screen.getByRole('button', { name: 'Continue to sign-in' }));
    expect(await screen.findByRole('alert')).toBeInTheDocument();
    expect(navigate).not.toHaveBeenCalled();
  });
});
