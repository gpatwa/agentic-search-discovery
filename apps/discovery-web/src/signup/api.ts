export class SignupError extends Error {
  constructor(message: string) {
    super(message);
    this.name = 'SignupError';
  }
}

export type CreatedAccount = { account_id: string; name: string; api_key: string; key_hint: string };

type FetchFn = typeof fetch;

function rateLimitMessage(retryAfter: string | null): string {
  const seconds = retryAfter === null ? NaN : Number(retryAfter);
  if (!Number.isFinite(seconds) || seconds <= 0) return 'Too many sign-ups from this address. Try again later.';
  const minutes = Math.max(1, Math.ceil(seconds / 60));
  return `Too many sign-ups from this address. Try again in ${minutes} ${minutes === 1 ? 'minute' : 'minutes'}.`;
}

export async function createAccount(apiBaseUrl: string, name: string, idToken: string | null, fetchFn: FetchFn = fetch): Promise<CreatedAccount> {
  const headers: Record<string, string> = { 'content-type': 'application/json' };
  if (idToken) headers.authorization = `Bearer ${idToken}`;
  let response: Response;
  try {
    response = await fetchFn(`${apiBaseUrl}/api/discovery/v1/accounts`, { method: 'POST', headers, body: JSON.stringify({ name }) });
  } catch {
    throw new SignupError('Could not reach the API. The page must be served from the same origin as the API (see the /api proxy).');
  }
  if (response.status === 201) {
    try {
      const body = await response.json();
      if (typeof body?.api_key === 'string' && typeof body?.account_id === 'string') {
        return { account_id: body.account_id, name: String(body.name ?? name), api_key: body.api_key, key_hint: String(body.key_hint ?? '') };
      }
    } catch { /* fall through */ }
    throw new SignupError('Sign-up failed (status 201).');
  }
  switch (response.status) {
    case 401: throw new SignupError('The API did not accept your sign-in. Sign in again.');
    case 404: throw new SignupError('Sign-up is turned off on this server.');
    case 409: throw new SignupError('An account already exists for this sign-in. Create another key from your existing account with POST /v1/account/keys.');
    case 422: throw new SignupError('Check the account name (1 to 120 characters).');
    case 429: throw new SignupError(rateLimitMessage(response.headers.get('retry-after')));
    case 503: throw new SignupError('The sign-in check is unavailable. Try again shortly.');
    default: throw new SignupError(`Sign-up failed (status ${response.status}).`);
  }
}
