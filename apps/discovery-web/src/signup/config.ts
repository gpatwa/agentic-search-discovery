// No identity provider is chosen or hard-coded here. Any OIDC provider that supports the
// authorization code flow with PKCE for a public client works; the API verifies the ID token.
export type OidcConfig = { issuer: string; clientId: string; redirectUri: string; scope: string };
export type SignupConfig = {
  mode: 'off' | 'open' | 'verified';
  apiBaseUrl: string;
  quickstartUrl: string;
  oidc: OidcConfig | null;
};

const DEFAULT_QUICKSTART = 'https://github.com/gpatwa/agentic-search-discovery/blob/main/docs/QUICKSTART.md';

type Env = Record<string, string | boolean | undefined>;

const text = (value: unknown): string => (typeof value === 'string' ? value.trim() : '');

export function signupConfigFromEnv(env: Env, origin: string = window.location.origin): SignupConfig {
  const rawMode = text(env.VITE_SIGNUP_MODE).toLowerCase();
  const mode = rawMode === 'open' || rawMode === 'verified' ? rawMode : 'off';
  const issuer = text(env.VITE_SIGNUP_OIDC_ISSUER);
  const clientId = text(env.VITE_SIGNUP_OIDC_CLIENT_ID);
  const oidc: OidcConfig | null = issuer && clientId
    ? {
        issuer,
        clientId,
        redirectUri: text(env.VITE_SIGNUP_OIDC_REDIRECT_URI) || `${origin}/signup`,
        scope: text(env.VITE_SIGNUP_OIDC_SCOPE) || 'openid email',
      }
    : null;
  return {
    mode,
    apiBaseUrl: text(env.VITE_DISCOVERY_API_URL),
    quickstartUrl: text(env.VITE_SIGNUP_QUICKSTART_URL) || DEFAULT_QUICKSTART,
    oidc,
  };
}

export function isSignupPath(pathname: string): boolean {
  return pathname === '/signup' || pathname === '/signup/';
}
