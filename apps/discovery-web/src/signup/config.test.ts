import { describe, expect, it } from 'vitest';
import { isSignupPath, signupConfigFromEnv } from './config';

const origin = 'https://app.example';

describe('signupConfigFromEnv', () => {
  it('has safe defaults', () => {
    const config = signupConfigFromEnv({}, origin);
    expect(config.mode).toBe('off');
    expect(config.apiBaseUrl).toBe('');
    expect(config.quickstartUrl).toBe('https://github.com/gpatwa/agentic-search-discovery/blob/main/docs/QUICKSTART.md');
    expect(config.oidc).toBeNull();
  });
  it('normalises the mode and treats unknown values as off', () => {
    expect(signupConfigFromEnv({ VITE_SIGNUP_MODE: ' Open ' }, origin).mode).toBe('open');
    expect(signupConfigFromEnv({ VITE_SIGNUP_MODE: 'VERIFIED' }, origin).mode).toBe('verified');
    expect(signupConfigFromEnv({ VITE_SIGNUP_MODE: 'yes' }, origin).mode).toBe('off');
  });
  it('needs both issuer and client id for oidc', () => {
    expect(signupConfigFromEnv({ VITE_SIGNUP_OIDC_ISSUER: 'https://idp.example' }, origin).oidc).toBeNull();
    expect(signupConfigFromEnv({ VITE_SIGNUP_OIDC_CLIENT_ID: 'abc' }, origin).oidc).toBeNull();
  });
  it('defaults redirect uri and scope', () => {
    const { oidc } = signupConfigFromEnv({ VITE_SIGNUP_OIDC_ISSUER: 'https://idp.example', VITE_SIGNUP_OIDC_CLIENT_ID: 'abc' }, origin);
    expect(oidc).toEqual({ issuer: 'https://idp.example', clientId: 'abc', redirectUri: `${origin}/signup`, scope: 'openid email' });
  });
});

describe('isSignupPath', () => {
  it('matches only /signup and /signup/', () => {
    expect(isSignupPath('/signup')).toBe(true);
    expect(isSignupPath('/signup/')).toBe(true);
    expect(isSignupPath('/')).toBe(false);
    expect(isSignupPath('/signup/x')).toBe(false);
  });
});
