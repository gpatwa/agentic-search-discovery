# Local Keycloak for verified sign-up

Keycloak is the identity provider for verified sign-up, run locally for now (no deployment, no domain). It does the
passwords and email verification; the API only checks the ID token (see "Sign-up protection" in
[CATALOG_API.md](CATALOG_API.md)).

`scripts/keycloak/keycloak.sh` runs the official image `quay.io/keycloak/keycloak:26.8.2` in `start-dev` mode, bound to
`127.0.0.1:8180`, and imports `scripts/keycloak/realm-discovery.json`:

- realm `discovery`; email is the username, and it is required and verified (`verifyEmail`). Self-registration is off,
  because verifying a new address needs a mail server this setup does not have;
- public client `discovery-signup`: standard flow only, PKCE `S256` required, no client secret. Redirect URI
  `http://127.0.0.1:5173/signup` (the Vite dev server's address).

The realm file reads `DISCOVERY_WEB_ORIGIN` (default `http://127.0.0.1:5173`) for the client's root URL, redirect URI,
web origin and post-logout URI; the self-run package ([SELF_RUN.md](SELF_RUN.md)) sets it to the web container's address.

Data lives in the container only. `down` discards it, and `up` makes new passwords.

## Run it

1. Once: `docker pull quay.io/keycloak/keycloak:26.8.2` (the script will not pull for you).
2. Start Keycloak. It prints the admin login and the dev test user's password once and stores them nowhere:

   ```bash
   scripts/keycloak/keycloak.sh up
   ```

   Set `KEYCLOAK_ADMIN_PASSWORD`, `KEYCLOAK_TEST_PASSWORD`, `KEYCLOAK_ADMIN_USER`, `KEYCLOAK_TEST_EMAIL` or
   `KEYCLOAK_PORT` in the environment to choose your own. The test user has `emailVerified=true`; the API requires the
   token's `email_verified` claim by default.
3. Start the API in a second terminal. Sign-up needs the catalogue API configured, so the OpenSearch settings are
   required, but sign-up itself does not call OpenSearch, so OpenSearch need not be running:

   ```bash
   cd services/discovery-api
   export DISCOVERY_ACCOUNTS_DB="$PWD/.keycloak-accounts.db"
   export DISCOVERY_SEARCH_BACKEND=opensearch DISCOVERY_OPENSEARCH_URL=http://127.0.0.1:9200
   export DISCOVERY_SIGNUP_MODE=verified
   export DISCOVERY_SIGNUP_OIDC_ISSUER=http://127.0.0.1:8180/realms/discovery
   export DISCOVERY_SIGNUP_OIDC_AUDIENCE=discovery-signup
   export DISCOVERY_SIGNUP_OIDC_JWKS_URL=http://127.0.0.1:8180/realms/discovery/protocol/openid-connect/certs
   PYTHONPATH=. python3 -m uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8110
   ```

   The audience is the client ID, because the API checks the ID token. The issuer must match the token's `iss` exactly,
   so use `127.0.0.1` everywhere, not `localhost`.
4. Start the web app in a third terminal. `DISCOVERY_API_PROXY` makes Vite proxy `/api` to the API (as nginx does):

   ```bash
   cd apps/discovery-web
   export DISCOVERY_API_PROXY=http://127.0.0.1:8110
   export VITE_SIGNUP_MODE=verified
   export VITE_SIGNUP_OIDC_ISSUER=http://127.0.0.1:8180/realms/discovery
   export VITE_SIGNUP_OIDC_CLIENT_ID=discovery-signup
   npx vite --host 127.0.0.1 --port 5173 --strictPort
   ```

   Optional: `VITE_SIGNUP_OIDC_REDIRECT_URI` (default `<origin>/signup`, which must match the client's redirect URI),
   `VITE_SIGNUP_OIDC_SCOPE` (default `openid email`) and `VITE_SIGNUP_QUICKSTART_URL`.
5. Open `http://127.0.0.1:5173/signup`, enter an account name, sign in as the test user and copy the key. It is shown
   once. A second sign-up as the same user gets 409.
6. Stop: `scripts/keycloak/keycloak.sh down`. `scripts/keycloak/keycloak.sh status` says whether it is up.

## Checked locally

Signing in through Keycloak 26.8.2 with the test user created an account and showed the key once; a second sign-up got
409; a callback with a wrong `state`, an expired pending sign-in, or a forged code each failed with a message and no
account. Keycloak's ID token carries `at_hash`; the verifier ignores it, because the API never receives the access token
(`verify_at_hash` is off in `app/security/signup_identity.py`).

## Not for production

This is `start-dev` over http with a throwaway database. Staging and production need an https issuer and key URL (the
API refuses to start otherwise), a real database, a mail server for email verification, and the owner's security review.
