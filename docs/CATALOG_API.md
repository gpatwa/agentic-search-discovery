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
| `POST /v1/catalog/search` | Same request and response as `/v1/products/search`, over the account's own products; hybrid when the index holds vectors (below) |

Every route except sign-up needs an `X-API-Key` header. A product has `product_id`, `locale` and `title` (required),
and `description`, `bullets`, `brand` and `color` (optional).

## Hybrid search

With an embedding model configured (`DISCOVERY_EMBEDDING_PROVIDER=local` or `azure_openai`), hybrid search is on by
default (`DISCOVERY_FEATURE_HYBRID`), and customer catalogues use it:

- The first load creates the account's index with a vector field for that model, recorded in the index's `_meta`.
  Each product is embedded from its title (twice), brand, colour, bullets and description, in batches of 16.
  `PUT /v1/catalog/products` answers `"vectors": true`.
- Search embeds the query and takes the top 100 keyword results and the top 100 vector results (vector matches below
  cosine 0.25 are dropped), then merges them by weighted reciprocal rank fusion (k = 60): weight 3 on the model, or 2
  for Japanese and Chinese queries (`DISCOVERY_HYBRID_VECTOR_WEIGHT`, `DISCOVERY_HYBRID_VECTOR_WEIGHT_CJK`). These are
  the weights and depth measured in [retrieval-benchmarks.md](research/retrieval-benchmarks.md); the cosine cut-off
  (taken from experience search) and the keyword side's every-word-first rule were not part of that benchmark, so the
  combination has not been scored on a judged set. The response says
  `"retrieval": "hybrid"`, `score` is the fused score, and `total_matches` counts the fused list, so pages past it
  are empty.
- A product with none of the query's words can still be found by meaning (for example "couch" finds a sofa).

It falls back to keyword search, saying `"retrieval": "lexical"`:

- when the query cannot be embedded (for example the model server is down); the search still answers;
- for an index created before a model was configured, or for a different model. Vectors from different models are not
  comparable, and there is no re-index route yet.

If products cannot be embedded during a load, nothing from that batch is written and the route answers 503.

## Isolation and keys

- The account comes from the key, never from the request body; extra body fields are rejected.
- Each account has its own OpenSearch index, `discovery-products-v2-<account_id>`. An account cannot search, change or
  delete another account's products.
- Keys are 256-bit random values with the prefix `dsk_`. Only their SHA-256 digest is stored.

## Not done yet

These are tracked in [BACKLOG.md](BACKLOG.md).

- No rate limiting, abuse controls or email verification on sign-up. Keep sign-up off anywhere public.
- No re-index route: an index created without vectors, or for another model, stays keyword-only.
- SQLite suits one API process. Several processes or hosts need the Postgres store the `AccountStore` protocol allows.
- No account deletion and no per-account quotas.
