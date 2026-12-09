# Self-serve catalogue API

The first step toward a hosted product search service: a customer signs up, gets an API key, loads its products and
searches them. Code: `app/routes/catalog.py` and `app/accounts/`. Merchandising, search analytics and an admin console
are planned next and are not built yet.

## Turning it on

| Setting | Default | Meaning |
|---|---|---|
| `DISCOVERY_ACCOUNTS_DB` | unset (API off) | Path of the SQLite file that holds accounts and API keys |
| `DISCOVERY_SIGNUP_ENABLED` | `false` | Allows `POST /v1/accounts`. Off, the route answers 404 |
| `DISCOVERY_SEARCH_BACKEND` | `memory` | Must be `opensearch`; otherwise the catalogue routes answer 503 |

## Routes (under `/api/discovery`)

| Route | What it does |
|---|---|
| `POST /v1/accounts` `{"name"}` | Creates an account and returns its first API key. The key is shown once. |
| `GET /v1/account` | Account name, ID and product count |
| `POST /v1/account/keys` | Adds a key (for rotation) |
| `DELETE /v1/account/keys/{key_hint}` | Revokes the key whose last six characters are `key_hint` |
| `PUT /v1/catalog/products` `{"products": [...]}` | Adds or replaces up to 1000 products by `product_id` |
| `DELETE /v1/catalog/products/{product_id}` | Removes one product |
| `POST /v1/catalog/search` | Same request and response as `/v1/products/search`, over the account's own products |

Every route except sign-up needs an `X-API-Key` header. A product has `product_id`, `locale` and `title` (required),
and `description`, `bullets`, `brand` and `color` (optional).

## Isolation and keys

- The account comes from the key, never from the request body; extra body fields are rejected.
- Each account has its own OpenSearch index, `discovery-products-v2-<account_id>`. An account cannot search, change or
  delete another account's products.
- Keys are 256-bit random values with the prefix `dsk_`. Only their SHA-256 digest is stored.

## Not done yet

These are tracked in [BACKLOG.md](BACKLOG.md).

- No rate limiting, abuse controls or email verification on sign-up. Keep sign-up off anywhere public.
- Search is lexical (BM25) only, like `/v1/products/search`. Hybrid search with the embedding model is not wired in
  for customer catalogues.
- SQLite suits one API process. Several processes or hosts need the Postgres store the `AccountStore` protocol allows.
- No account deletion and no per-account quotas.
