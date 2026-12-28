# Self-serve catalogue API

The first step toward a hosted product search service: a customer signs up, gets an API key, loads its products and
searches them, tunes results with merchandising and reads search analytics. Code: `app/routes/catalog.py`,
`app/accounts/` and `app/merchandising/`. Search runs on OpenSearch. The admin console (`/admin` in `apps/discovery-web`)
covers keys and usage, product import, rules, synonyms, suggestions, proposals and analytics. To try it locally in five minutes, see
[QUICKSTART.md](QUICKSTART.md).

## Turning it on

| Setting | Default | Meaning |
|---|---|---|
| `DISCOVERY_ACCOUNTS_DB` | unset (API off) | Path of the SQLite file that holds accounts, keys, jobs and logs. One host |
| `DISCOVERY_DATABASE_URL` | unset | `postgresql://...`: keep the same data in Postgres instead, for several hosts (below). Wins over `DISCOVERY_ACCOUNTS_DB`, whose file is then copied into an empty Postgres once at start-up |
| `DISCOVERY_DATABASE_SCHEMA` | `discovery` | The Postgres schema that holds the tables; created if missing |
| `DISCOVERY_DATABASE_POOL_SIZE` | `10` | Most Postgres connections per API process (1 to 100) |
| `DISCOVERY_SIGNUP_MODE` | `off` | `off` (route answers 404), `open` (anyone; local use only) or `verified` (needs a sign-in token) |
| `DISCOVERY_SIGNUP_OIDC_ISSUER`, `_AUDIENCE`, `_JWKS_URL` | unset | The identity provider's issuer, the audience of its tokens and its signing-key URL. All three are required for `verified` |
| `DISCOVERY_SIGNUP_OIDC_REQUIRED_SCOPE` | unset | If set, the token's `scp` claim must include it |
| `DISCOVERY_SIGNUP_REQUIRE_EMAIL_VERIFIED` | `true` | Requires the token's `email_verified` claim to be true. Switch off for providers that do not send it (Entra External ID does not by default) |
| `DISCOVERY_SIGNUP_RATE_LIMIT` | `5/hour` | Sign-ups per client IP |
| `DISCOVERY_KEY_CREATE_RATE_LIMIT` | `20/hour` | `POST /v1/account/keys` calls per account |
| `DISCOVERY_EVENTS_RATE_LIMIT` | `600/minute` | `POST /v1/catalog/events` calls per account |
| `DISCOVERY_FREE_MAX_PRODUCTS` | `0` | Most products a `free`-plan account may hold; `0` is unlimited (see Plans and usage) |
| `DISCOVERY_FREE_MAX_SEARCHES_PER_MONTH` | `0` | Most searches a `free`-plan account may run per calendar month (UTC); `0` is unlimited |
| `DISCOVERY_RATE_LIMIT_STORAGE_URI` | `memory://` | Where rate-limit counts live (below) |
| `DISCOVERY_SEARCH_BACKEND` | `memory` | Must be `opensearch`; otherwise the catalogue routes answer 503 |
| `DISCOVERY_QUERY_LOG_ENABLED` | `true` | Logs catalogue searches for search analytics (below) |
| `DISCOVERY_QUERY_LOG_RETENTION_DAYS` | `90` | Log records older than this are deleted (1 to 365) |
| `DISCOVERY_MCP_ENABLED` | `false` | Turns on the MCP tools for AI agents at `POST /v1/mcp` (below). While off, the route answers 404 |
| `DISCOVERY_REBUILD_WORKERS` | `1` | Background rebuild threads per API process (1 to 8) |
| `DISCOVERY_REBUILD_LEASE_SECONDS` | `60` | How long a rebuild's hold on its account lasts without renewal (15 to 3600). A running rebuild renews it every third of this |
| `DISCOVERY_ORPHAN_SWEEP_SECONDS` | `86400` | Control plane: how often each account is checked for unused dated indexes left by failed or interrupted rebuilds (`0` off, else at least 60). See Restarts below |
| `DISCOVERY_ORPHAN_MIN_AGE_SECONDS` | `3600` | The youngest unused dated index the sweep deletes (600 to 604800) |
| `DISCOVERY_ROLE` | `all` | `all` (every route, one process), `control` (everything but search and events) or `data` (search and events only). See [PLANES.md](PLANES.md) |
| `DISCOVERY_CONFIG_POLL_SECONDS` | `2` | `data` only: how often a data process checks for changed rules, synonyms and rewrites (0.2 to 60) |
| `DISCOVERY_CONFIG_MAX_STALE_SECONDS` | `86400` | `data` only: the oldest snapshot or verified key used while the database is unreachable (60 to 604800) |
| `DISCOVERY_WRITE_QUEUE_SIZE` | `10000` | `data` only: search-log and event records waiting to be written; more are dropped and counted |

## Postgres for several hosts

SQLite suits one host. To run the API on several, point every host at the same Postgres (tested on 16 and 17):

```bash
export DISCOVERY_DATABASE_URL='postgresql://discovery@db.example.com/discovery?sslmode=verify-full&sslrootcert=/etc/ssl/db-ca.pem'
```

- **Password:** put it in the URL, or keep it out of the URL with libpq's `PGPASSWORD` or `PGPASSFILE`. The API never logs the URL.
- **TLS:** staging refuses to start without `sslmode=require` or stronger, production without `verify-ca` or
  `verify-full`. A Unix socket (`?host=/path`) is exempt.
- **Tables** are created and upgraded when the API starts; hosts starting together do it once. If the API's role may
  not create tables, run `python -m app.storage.migrate` first with a role that may, then grant the API's role `USAGE`
  on the schema and `SELECT, INSERT, UPDATE, DELETE` on its tables.
- **Use a schema for this service only.** Account deletion removes rows from every table in the schema that has an
  `account_id` column.
- **PgBouncer** must use session pooling. Allow `DISCOVERY_DATABASE_POOL_SIZE` connections per API process.
- **Rate limits** are counted per process unless `DISCOVERY_RATE_LIMIT_STORAGE_URI` is shared (see Sign-up protection).
- **Existing SQLite data** is copied by the API itself: set `DISCOVERY_DATABASE_URL` and keep `DISCOVERY_ACCOUNTS_DB`
  naming the old file. On its first start against an empty schema the API copies the file once, then serves from
  Postgres; a failed copy stops start-up. Unset `DISCOVERY_ACCOUNTS_DB` to start with an empty database instead. See
  [POSTGRES_STORE_DESIGN.md](POSTGRES_STORE_DESIGN.md#moving-from-sqlite-at-start-up). The command
  `python -m app.accounts.copy_to_postgres --sqlite PATH [--dry-run]` remains for checks and copies by hand.

The operator commands (`app.accounts.delete`, `app.accounts.plan`, `app.merchandising.suggest`, `app.suggestions.mine`, `app.accounts.copy_to_postgres`) read the same settings.
Design and reasons: [POSTGRES_STORE_DESIGN.md](POSTGRES_STORE_DESIGN.md).

## Control and data planes

By default one process serves every route below. With `DISCOVERY_ROLE=data` a process serves only
`POST /v1/catalog/search`, `POST /v1/catalog/suggest` and `POST /v1/catalog/events` (every other route answers 404), works from an in-memory snapshot
of each account's rules, synonyms and approved rewrites, and keeps searching while the database is unreachable.
`DISCOVERY_ROLE=control` serves every other route. Data-plane events are queued: the response says `"queued": true`
and reports only the rejections it can decide at once. Bounds, readiness and the reasons:
[PLANES.md](PLANES.md).

## Routes (under `/api/discovery`)

| Route | What it does |
|---|---|
| `POST /v1/accounts` `{"name", "vector_profile"?}` | Creates an account and returns its first API key. The key is shown once. `vector_profile` defaults to `accurate` |
| `GET /v1/account` | Account name, ID, plan and product count, the index state, and `rebuild_in_progress` |
| `GET /v1/account/searchable-attributes` | The attribute keys keyword search looks in, and the text attributes the catalogue has (see Searchable attributes) |
| `PUT /v1/account/searchable-attributes` `{"keys": [...] \| null}` | Chooses those keys (at most 20; an empty list means none); `null` goes back to the defaults. Same answer as the `GET` |
| `GET /v1/usage` | The month's search and event counts, the product count, the plan and its limits (see Plans and usage) |
| `DELETE /v1/account` `{"confirm": "<account_id>"}` | Permanently deletes the account and its data (see Deleting an account) |
| `POST /v1/account/keys` `{"kind"?, "allowed_origins"?}` | Adds a key (for rotation). With no body, a secret key; `{"kind": "public", "allowed_origins": [...]}` makes a browser key (see Public keys and browsers) |
| `GET /v1/account/keys` | The active keys: hint, kind, creation time and allowed origins. Never the keys themselves |
| `DELETE /v1/account/keys/{key_hint}` | Revokes the key whose last six characters are `key_hint` |
| `PUT /v1/catalog/products` `{"products": [...]}` | Adds or replaces up to 1000 products by `product_id` |
| `PATCH /v1/catalog/products` `{"updates": [...]}` | Changes some attributes of up to 1000 existing products (see Changing some attributes) |
| `POST /v1/catalog/products/delete` `{"product_ids": [...]}` | Removes up to 1000 products; answers `deleted` and `not_found` |
| `DELETE /v1/catalog/products/{product_id}` | Removes one product |
| `POST /v1/catalog/syncs` | Starts a full catalogue sync: 201 with the sync; 409 with the open sync, or with the job of an active rebuild (see Full catalogue sync) |
| `PUT /v1/catalog/syncs/{sync_id}/products` `{"products": [...]}` | Adds up to 1000 products to the sync; same body and answer as `PUT /v1/catalog/products` |
| `POST /v1/catalog/syncs/{sync_id}/commit` `{"confirm_large_removal"?}` | Starts the job that replaces the catalogue with the sync: 202 with the sync and its job |
| `POST /v1/catalog/syncs/{sync_id}/cancel` | Drops an open sync: 200. 409 while it is committing, or once it has succeeded or expired |
| `GET /v1/catalog/syncs?limit=10`, `GET /v1/catalog/syncs/{sync_id}` | The account's syncs, latest first (the last 50 are kept), or one; 404 for an ID that is not this account's |
| `PUT /v1/account/vector-profile` `{"vector_profile"}` | Changes the profile and starts a background rebuild to match: 202 with the job (below). 200 with `"job": null` when the index already matches or there is no index or model. 409, changing nothing, while a rebuild is active or a sync is open |
| `POST /v1/catalog/reindex` | Starts a background rebuild for the account's profile and the configured model: 202 with the job, 200 with `"job": null` when there is no index, 409 while a rebuild is active or while a sync is open. Works without a model |
| `GET /v1/catalog/rebuilds?limit=10` | The account's rebuild jobs, latest first (the last 50 are kept; `limit` 1 to 50) |
| `GET /v1/catalog/rebuilds/{job_id}` | One job; 404 for an ID that is not this account's |
| `POST /v1/catalog/rebuilds/{job_id}/cancel` | Cancels a queued or running job (below): 200 when it is `cancelled`, 202 while a running job stops, 409 once it has started the swap or has ended |
| `GET /v1/analytics/summary?days=7` | Searches, distinct queries, zero-result rate, keyword-only searches, p50/p95 latency, and click and conversion figures (below) |
| `GET /v1/analytics/top-queries?days=7&limit=20` | Most searched queries |
| `GET /v1/analytics/zero-result-queries?days=7&limit=20` | Queries that found nothing, most frequent first |
| `POST /v1/catalog/events` `{"events": [...]}` | Records clicks, add-to-carts and purchases (see Click and conversion events) |
| `GET /v1/analytics/low-engagement-queries?days=7&limit=20&min_searches=5` | Queries with results that are rarely clicked |
| `GET /v1/analytics/ubi-export?kind=queries\|events&days=7&limit=10000` | Searches or events as UBI 1.3.0 JSON lines |
| `GET`/`POST /v1/merchandising/rules`, `GET`/`PUT`/`DELETE /v1/merchandising/rules/{rule_id}` | Pinning, boosting, burying and hiding rules (below) |
| `GET`/`POST /v1/merchandising/synonyms`, `GET`/`PUT`/`DELETE /v1/merchandising/synonyms/{synonym_id}` | Synonym sets |
| `POST /v1/merchandising/preview` | The same search with and without merchandising; not logged |
| `GET`/`POST /v1/merchandising/suggestion-blocks`, `DELETE /v1/merchandising/suggestion-blocks/{block_id}` | Terms no query completion may contain (see Autocomplete and query suggestions) |
| `GET`/`PUT /v1/merchandising/rewrite-suggestions`, `POST /v1/merchandising/rewrite-suggestions/run` | The account's opt-in to model-proposed rewrites, their last run, and "Run now" (see Zero-result rewrites) |
| `GET /v1/merchandising/suggestions/status`, `POST /v1/merchandising/suggestions/refresh` | When query completions were last mined, and "Refresh now" (see Autocomplete and query suggestions) |
| `POST /v1/mcp` | MCP tools for a customer's own AI agent, when `DISCOVERY_MCP_ENABLED` is on (see MCP tools) |
| `POST /v1/catalog/search` | Same request and response as `/v1/products/search`, over the account's own products; hybrid when the index holds vectors (below) |
| `POST /v1/catalog/suggest` `{"query", "limit"?, "locale"?}` | Autocomplete: query completions and matching products, brands and categories as the shopper types (see Autocomplete and query suggestions) |

Every route except sign-up needs an `X-API-Key` header. A product has `product_id`, `locale` and `title` (required),
and `description`, `bullets`, `brand`, `color` and `attributes` (optional; see below).

## Attributes and filters

A product can carry customer-defined `attributes` (category, price, stock, size, margin, whatever the catalogue needs).
They are returned with each search result, can narrow a search with `filters`, and can be matched by merchandising
boosts. Keyword search also looks in some text attributes (see Searchable attributes). They are not part of what is
embedded.

```json
{"product_id": "SKU-42", "locale": "us", "title": "Grey three-seat sofa", "brand": "Acme",
 "attributes": {"category": "Sofas", "price": 499.0, "in_stock": true, "stock": 3, "sizes": ["L", "XL"]}}
```

```json
{"query": "sofa", "locale": "us", "filters": {
  "category": ["Sofas", "Loveseats"], "in_stock": true, "price": {"gte": 100, "lt": 600}}}
```

**Attributes.** At most 50 per product. A key is lowercase letters, digits and underscores, starting with a letter, up
to 40 characters (`^[a-z][a-z0-9_]{0,39}$`). A value is one of: text (1 to 255 characters after trimming), a number
(finite; whole numbers and decimals alike), a boolean, or a list of 1 to 20 texts (each 1 to 255 characters). Nested
objects and lists of anything but text are rejected with a 422.

**Typing rule.** The index types each key by the first value it sees: text (and lists of text) as keyword, numbers as
double, booleans as boolean. A later product whose value for that key has another type (`"price": "12"` and then
`"price": 12.0`) is rejected by the index for that product only: its `product_id` appears in `failed` in the load
response, and the rest of the batch is accepted. To change a key's type, send the whole catalogue with the new type in a
full catalogue sync (below): its index starts empty.
An index created before attributes existed gets the mapping added on the next load; no re-index is needed.

**Changing some attributes.** `PUT` replaces the whole product. For price, stock and other attributes that change often,
send only what changed; `null` removes an attribute:

```bash
curl -X PATCH "$API/api/discovery/v1/catalog/products" -H "X-API-Key: $KEY" -H "Content-Type: application/json" -d '{"updates": [
  {"product_id": "SKU-1", "attributes": {"price": 449.0, "in_stock": false}},
  {"product_id": "SKU-2", "attributes": {"sale_label": null}}]}'
```

```json
{"received": 2, "accepted": 1, "not_found": ["SKU-2"], "failed": []}
```

- Attributes you do not name, the title and other fields, and the product's vector stay as they are. Attributes are not
  part of the embedded text, so nothing is embedded again. To change a title or description, send the product with `PUT`.
- An update never creates a product: unknown IDs are listed in `not_found`. Each `product_id` may appear once per request.
- `accepted` counts products that now hold the values, including any that already did. Sending the same update again is
  safe.
- Each product changes completely or not at all. `failed` lists `{"product_id", "reason"}`: `type_conflict` (the typing
  rule above), `too_many_attributes` (more than 50 after the change) or `busy` (send that one again).

**Filters.** `filters` on a search request holds at most 10 entries, keyed by attribute name; every filter must hold.
A filter is one of:

| Filter | Matches products whose attribute |
|---|---|
| `"Sofas"` (text) | equals the text, ignoring case |
| `["Sofas", "Loveseats"]` (1 to 50 texts) | equals any of them, ignoring case; a list-valued attribute matches if any entry does |
| `true` / `false` | equals the boolean |
| `{"gte": 100, "lt": 600}` | is a number within the range; bounds are `gte`, `gt`, `lte`, `lt` (at least one, numbers only) |

Filters apply together with `locale`, to keyword and vector results alike, and to pinned products (a pinned product
that fails a filter is not shown). Filtering on an attribute that no product has matches nothing. Text matching is
case-insensitive at query time (the index has no normalizer, which an existing index cannot add), so `"sofas"` finds
`"Sofas"`. `total_matches` counts only products that pass.

**Boosting.** A merchandising boost can use `attributes.<key>` as its `field`; see Merchandising below.

## Searchable attributes

Besides `title`, `brand`, `color`, `bullets` and `description`, keyword search looks in chosen text attributes (and
lists of text), so a product whose `category` is "Sofas" is found by "sofas". They count below the title and the brand.

**Defaults.** Until the account chooses, these keys are searched, matched by exact name:

- what a product is: `category`, `categories`, `product_category`, `subcategory`, `product_type`, `type`,
  `department`, `collection`
- what it is like: `color`, `colour`, `material`, `fabric`, `style`, `pattern`, `finish`, `shape`, `theme`, `occasion`,
  `room`, `season`, `gender`, `age_group`, `features`, `tags`, `keywords`
- codes shoppers paste: `sku`, `model`, `model_number`, `mpn`, `gtin`, `upc`, `ean`, `barcode`

Everything else (supplier, warehouse, prices kept as text, sizes) is left out because it causes odd matches.

**Choosing your own.** `PUT /v1/account/searchable-attributes` with `{"keys": ["category", "supplier"]}` replaces the
defaults with exactly those keys; `[]` searches no attribute; `{"keys": null}` goes back to the defaults. Keys follow
the attribute key format, at most 20, duplicates dropped. A key the catalogue does not have yet is accepted and searched
once it does. The change applies to the next search, with no rebuild. Merchandising preview, rewrite checks, facet
counts and the keyword side of hybrid search all use the same fields. Autocomplete does not: it matches titles and brands.

**What the answer holds** (both routes):

```json
{"mode": "default", "keys": ["category"], "active": ["category"], "needs_reindex": [],
 "available": [{"key": "category", "default": true, "active": true, "products": 1204, "values": 12,
                "examples": ["Sofas", "Chairs", "Tables"]}],
 "default_keys": ["category", "..."], "products": 1250}
```

- `keys`: the chosen keys; in `default` mode, the default keys the catalogue has. `active`: the ones searched now.
- `available`: the catalogue's text attributes, default keys first, then by number of products, then by name. For each:
  the products that have it, its distinct values (approximate) and up to three of the commonest. Nothing is guessed
  about which fields are worth searching. At most 100 keys are described; with more, defaults and chosen keys come first.
- `needs_reindex`: chosen text keys that cannot be searched yet (below). `GET /v1/account` then reports
  `reindex_needed: true`.

**Catalogues loaded before this existed** keep their ranking: their attributes are not searched until the index is
rebuilt once, with `POST /v1/catalog/reindex` (no model needed) or a full catalogue sync. New indexes need nothing.

**Limits.**

- Numbers and booleans are not searched. Send codes such as barcodes as text to have them searched.
- A key that another API process first saw in a load is searched by this one within 60 seconds.
- An index holds at most 3000 mapped fields. A text attribute key counts as three, a number or boolean as one.

## Keyword matching

This is the keyword search, and the keyword side of hybrid search. It is deterministic; no model is involved.

- **Which products match.** A query of one or two words needs all of them; a longer one about three quarters
  (`2<75%`). The words may be spread over the title, brand, colour, bullets, description and searched attributes, so
  "red sofa" finds colour "red" with category "Sofas". The response says `match: "all"`.
- **Widening.** When that finds fewer than 10 products and the query has more than one word, any word counts and the
  response says `match: "any"`. The count is taken without the request's `filters` (`locale` applies), so adding a
  filter never switches the rule and never raises the count; a narrow filter can leave no results. Words are separated
  by spaces: Japanese or Chinese text written without them is one word and does not widen (the rule already lets a
  quarter of its character pairs be missing).
- **Ranking.** Matches in several fields add up, with the title and brand counting more, and products with every word
  rank higher.
- **Synonyms.** The query and each rewrite are matched and scored by the same rule; a product scores as its best one.
- **Plurals.** A plural and its singular match each other ("sofa", "Sofas"). Only plural endings are folded, by
  OpenSearch's `minimal_english` stemmer, so irregular forms such as "shelves" and "shelf" do not necessarily match,
  and there is no other stemming. Misspellings are corrected first (below).
- **An index made before plural matching** keeps working as it did, and `GET /v1/account` reports
  `reindex_needed: true`. Rebuild it once with `POST /v1/catalog/reindex` (or a full catalogue sync).

### Spelling

`POST /v1/catalog/search` and the merchandising preview first replace misspelled words by words of the catalogue. No
model or dictionary is involved.

- Only a word that **no product contains** is replaced, by a word one edit away (one letter missing, extra, wrong, or
  two swapped) with the same first letter. The replacement must occur in products that also match the rest of the query
  (and the `locale`); the one found in the most products wins.
- Words under 4 letters, words with digits, Japanese and Chinese are not checked, nor are words used in the account's
  synonyms or rules. A query with an approved rewrite is not corrected.
- The response's `corrected_query` holds the text that was searched, or `null`. Synonyms, rules, facets and hybrid
  search all use that text. The query log keeps the text as typed.
- Send `correct_spelling: false` to search for the text exactly as typed, for example from a "search for ... instead"
  link.
- **Limits.** A misspelling that some product text also contains counts as a real word. A brand the catalogue does not
  have can be changed to a similar word. It costs one more small request per search, two when a word is unknown.

### Price limits

"red sofa under $500" is searched as "red sofa" with a filter on `price`, by `POST /v1/catalog/search` and the
merchandising preview. Fixed rules read it, no model.

- **Phrases** (English): `under`, `below`, `less than`, `over`, `above`, `at least`, `between X and Y` and `X to Y`.
- **An amount with a currency** (`$ £ € ¥ ₹`, or "dollars", "usd", "euros", "eur", "gbp") is read anywhere in the query.
  A bare number is read only when it ends the query, so "rug under 8 feet" is not a price; "X to Y" needs a currency
  ("ages 3 to 5").
- It needs a numeric `price` attribute; without one, the words are searched as before. Products without a price are
  left out. A `price` filter in the request wins, and the words are still not searched for.
- The response's `price_limit` holds the range (`gt`, `gte`, `lt`, `lte`), or `null`. The price facet still covers
  every price, as for any filtered key. The query log keeps the text as typed.
- Rules match the query with or without the limit, so a rule for "gifts under $50" still applies. A query with an
  approved rewrite is not read this way.
- Send `read_price_limits: false` to search for the words instead.
- **Limits.** Currencies are not converted: the amount is compared with the catalogue's own prices. A size without a
  unit at the end of the query ("tv stand under 60") is read as a price. "Cheap", "up to", "$1k" and a query that is
  only a limit are not read.

### Product type

If one of `product_type`, `category`, `product_category`, `subcategory`, `type` or `categories` is searched (the first
that is, in that order), the query is read as a product type: the top 30 matches, ignoring `filters`, vote for their
values, higher ranks counting more, and a value named in the query counts more still. Products of the up to three
likeliest values are ranked higher. This only reorders: it never adds, removes or hides a product. It costs one extra
request per search (two when the search widens). The search response and the merchandising preview report it, or
`null`:

```json
"understood": {"attribute": "category", "types": [{"value": "Sofas", "share": 0.82}, {"value": "Chairs", "share": 0.11}]}
```

The shared demo index searches no attributes, so it has no product type. `understood` is not recorded in the query log.

## Full catalogue sync

A sync replaces the whole catalogue. Start one, send every product in batches, then commit. The batches fill a second
index that no search reads. The commit swaps the account's alias to it in one atomic step, so shoppers search the old
catalogue until the new one is complete, and products the sync did not have are gone. A sync that fails, is cancelled or
is abandoned changes nothing. All routes need a secret key.

```bash
SYNC=$(curl -s -X POST "$API/api/discovery/v1/catalog/syncs" -H "X-API-Key: $KEY" | jq -r .sync_id)
curl -X PUT "$API/api/discovery/v1/catalog/syncs/$SYNC/products" -H "X-API-Key: $KEY" \
  -H "Content-Type: application/json" -d @batch-1.json          # {"products": [...]}, then batch-2.json, ...
curl -X POST "$API/api/discovery/v1/catalog/syncs/$SYNC/commit" -H "X-API-Key: $KEY"      # 202
curl "$API/api/discovery/v1/catalog/syncs/$SYNC" -H "X-API-Key: $KEY"                     # poll
```

**States.** `status` is `open`, `committing`, `succeeded`, `cancelled` or `expired`. Poll until it is `succeeded`, or
`open` again: then `job.status` is `failed` or `cancelled`, `job.error` says why, and `problem` is set if the commit was
refused. The sync and its products are still there, so fix the cause and commit again. To stop a commit, cancel its job
(`POST /v1/catalog/rebuilds/{job_id}/cancel`). A commit whose process died is `open` again once its job counts as dead
(Restarts below).

| Field | Meaning |
|---|---|
| `products` | Products received while `open`; the final count once `succeeded`; else null |
| `job` | The rebuild job of the latest commit, or null |
| `problem` | `{"code", "detail", "would_remove", "live_products"}` from the latest commit, or null. `code` is `removal_limit` or `quota_exceeded` |
| `result` | Once `succeeded`: `{"products", "removed", "kept_live", "changes_applied", "changes_refused"}` |

- **Large removals.** A commit that would remove more than 20% of the live products is refused with `removal_limit` and
  both counts. It counts the IDs, so replacing products with others counts too. If it is intended, commit again with
  `{"confirm_large_removal": true}`. A sync with no products cannot be committed at all.
- **Batches.** Send them one after another: a second batch at the same time waits a few seconds, then answers 409 with
  `Retry-After: 1`. Sending a product again replaces it. A batch does not hold up `PUT`, `PATCH` or delete.
- **Refused products.** A product the new index refuses (another attribute type than the sync's first) is listed in
  `failed`. Unless you send it again and it is accepted, its live version is kept at commit, and counted in `kept_live`.
- **Vectors.** A product whose embedded text (title, brand, colour, bullets, description) matches the live product's
  keeps the live vector. Only new or changed text is embedded.
- **Direct writes while a sync is open.** `PUT`, `PATCH` and both delete routes change the live catalogue as usual, and
  are remembered. At commit they are carried into the new index, so they win over the sync, whichever came first: a
  product you put or deleted directly is as the live catalogue has it, and a patched attribute has its live value (the
  rest of the product is the sync's). A patch does not add a product the sync leaves out. A carried write that the new
  types refuse is counted in `changes_refused`. During the commit itself these routes answer 409, as during a rebuild.
  If a write cannot be remembered it answers 503: send it again.
- **One at a time.** An account has one open sync. `POST /v1/catalog/syncs` answers 409 with it, so a caller that lost
  the answer can carry on. While it is open, reindex and a vector profile change answer 409.
- **Abandoned syncs.** A sync with no batch or commit for 24 hours expires when the next one is started, or at the next
  scheduled sweep (below), and its index is deleted. Reading a sync does not keep it alive.
- **Limits.** The cluster needs disk for two copies of the catalogue while a sync is open. On the free plan the sync may
  not hold more than the product limit.

## Facets

Add `facets` to a search to get counts for a search page ("Category: Sofas (12), Tables (3)", "In stock", "Price").
`facets` holds at most 10 unique keys, each an attribute key or the reserved name `brand`; `facet_size` (1 to 50,
default 10) caps the values returned per text facet.

```json
{"query": "sofa", "facets": ["category", "in_stock", "price", "brand"], "facet_size": 5}
```

```json
{
  "total_matches": 15,
  "facets": {
    "category": {"type": "values", "values": [{"value": "Sofas", "count": 12}, {"value": "Tables", "count": 3}]},
    "in_stock": {"type": "values", "values": [{"value": true, "count": 10}, {"value": false, "count": 5}]},
    "price": {"type": "range", "min": 99.0, "max": 1299.0, "count": 15},
    "brand": {"type": "values", "values": [{"value": "Acme", "count": 9}, {"value": "Zed", "count": 6}]}
  }
}
```

- Text, boolean and `brand` facets are `type: "values"`, ordered by count (highest first) then value. A numeric
  attribute is `type: "range"` with its `min`, `max` and `count` (products that have a value). A key no product has
  returns `{"type": "values", "values": []}`. `facets` is `{}` unless requested.
- **Facets count exactly the set `total_matches` counts** (a key that also has a filter is disjunctive; see below).
  For a plain keyword search that is every match: the counts come from OpenSearch aggregations on the same query
  (same filters, locale, synonyms, and the same `match` rule that produced the results). When hybrid search or merchandising rules rank the results here,
  `total_matches` is the ranked list (at most 100), and the facets are counted over that list after hide, boost and
  pin, before paging. So a hybrid facet can count fewer products than the catalogue holds, and a hidden product is not
  counted. When a zero-result rewrite answers, the facets are the rewrite's. The merchandising preview counts each
  side on its own results.
- Case is ignored: "Sofas" and "sofas" are one value, as they are for a filter, so a value's count is what choosing it
  finds. It is labelled with its commonest spelling, so the label can differ between searches; compare values ignoring
  case. Only case is folded: "grey" and "gray" are two values. A catalogue loaded before this existed groups values as
  stored in plain keyword search, and its filters ignore case for A to Z only, until it is rebuilt once
  (`reindex_needed: true`; `POST /v1/catalog/reindex` or a full catalogue sync). A list-valued attribute counts each distinct value once per product. Products without a brand are not counted
  under `brand`.
- **Facets are disjunctive.** A facet key that also has a filter is counted with every filter except its own; the
  other filters, `locale`, the query, synonyms, the `match` rule the results used, and merchandising
  (hidden products stay out, pins and boosts apply) still apply. Keys with no filter count the results, as above.
  So with `filters: {"category": "Sofas", "color": "grey"}` and `facets: ["category", "color", "brand"]`:
  `category` counts grey products of every category ("Sofas (3), Tables (1)"), so the shopper can switch or add one;
  `color` counts sofas of every colour; `brand` counts the grey sofas that are the results. `total_matches` and the
  results always apply every filter, and requesting facets never changes them.
- To select several values of one key, send a list (`"category": ["Sofas", "Tables"]`); a list matches any of its
  values, so the counts of that key's other values tell the shopper what adding one would bring.
- A numeric facet with a range filter on it reports the `min` and `max` without that range, so a price slider keeps
  its full span. The `brand` facet counts the brand field, which has no filter (a filter named `brand` is an
  attribute), so it is never disjunctive. A filter on a key the index has never seen matches nothing, as before.
- How it is counted: for a plain keyword search, in the same OpenSearch request (the filters on faceted keys move to
  `post_filter`, and each facet's aggregation applies the other keys' filters). They are filter clauses, which do not
  score, so the ranking is unchanged. When results are ranked here (hybrid search or merchandising rules), each
  filtered facet key costs one more retrieval of the top 100 (keyword and, for hybrid, vector) without its filter,
  fused and reranked the same way, and the key is counted over that list; at most 10 keys can be filtered. All of them
  go in one `_msearch` request, so an OpenSearch account with limited rights needs `indices:data/read/msearch`. One gap: a
  pinned product from outside that list is checked against every filter, so it adds to a filtered key's counts only
  if it passes that key's filter too.
- If one of those recounts fails, the search still answers: that key is counted over the results instead (its
  ordinary, non-disjunctive count), and the error type is logged.
- Each key's type comes from the index mapping, read once per account and refreshed after every load or rebuild.

### Numeric buckets (price sliders and ranges)

A numeric facet can also return bucket counts, to draw a histogram behind a slider or offer "Under $100" ranges. Add
`facet_buckets`: a key that is also in `facets`, mapped to exactly one of `edges` or `interval`.

```json
{"query": "sofa", "facets": ["price", "category"], "facet_buckets": {"price": {"edges": [0, 100, 500, 1000]}}}
```

```json
{
  "facets": {
    "price": {
      "type": "range", "min": 99.0, "max": 1299.0, "count": 15,
      "buckets": [
        {"from": 0, "to": 100, "count": 2}, {"from": 100, "to": 500, "count": 8},
        {"from": 500, "to": 1000, "count": 3}, {"from": 1000, "to": null, "count": 2}
      ]
    },
    "category": {"type": "values", "values": [{"value": "Sofas", "count": 12}, {"value": "Tables", "count": 3}]}
  }
}
```

- `edges`: 1 to 20 strictly increasing numbers. Each bucket is from an edge up to, not including, the next; the last
  is open-ended (`to: null`). A product below the first edge is in no bucket.
- `interval`: a number above 0. Buckets are that wide and start at multiples of it (`50` gives 0 to 50, 50 to 100, and
  so on), from the bucket holding the smallest value to the one holding the largest. At most 50 buckets: a request that
  would give more is refused with 422 and a message naming the key, the range and the count. The check uses the
  facet's own minimum and maximum, so a narrower search (or a filter) can make an interval fit that a wider one did not.
  For a plain keyword search this costs one extra, cheap query (size 0, minimum and maximum only).
- Empty buckets are included, so the x-axis stays the same from one search to the next (for `edges`, always; for
  `interval`, between the smallest and largest value; a search with no values returns `buckets: []`).
- `facet_buckets` holds at most 5 keys, each also in `facets` (otherwise 422). A key that is not numeric, or that no
  product has, gets no `buckets`, as it would without the field. `min`, `max` and `count` are unchanged, and a facet
  without `facet_buckets` is returned exactly as before (no `buckets` field).
- Buckets count exactly the set the rest of the facet counts, so they are disjunctive too: a filter on the key itself
  does not narrow its buckets (a price filter of 100 and up leaves the price histogram whole, so the slider can be
  dragged back), while every other filter does (a category filter narrows the price buckets). For a plain keyword
  search that is every match; for hybrid search and merchandising rules it is the ranked list of at most 100 results,
  retrieved again without the key's own filter. An interval is checked against the values in that same set, so the
  50-bucket limit is judged with the key's own filter ignored.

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
  comparable; `POST /v1/catalog/reindex` rebuilds the index for the configured model.

If products cannot be embedded during a load, nothing from that batch is written and the route answers 503.

## Vector profiles

Each account chooses how its product vectors are indexed. The choice applies only when a model is configured.

| Profile | Index | For |
|---|---|---|
| `accurate` (default) | Lucene HNSW, full-precision vectors | Most catalogues |
| `compact` | On-disk mode: 32x-compressed vectors in memory, full-precision vectors on disk to rescore the top matches | Large catalogues, where vector memory is the cost |
| `exact` | No ANN graph: every vector is compared (`knn_score` script) | Small catalogues that want perfect recall |

All three report scores as (1 + cosine) / 2, so hybrid fusion and the weak-match cut-off work the same way. These are
named profiles rather than engine names, so the engine underneath can change without breaking customers.

**Measured** on OpenSearch 3.10.1 on this laptop (Apple M3, 1 GB heap), with the 42,994 WANDS products and 480 WANDS
queries embedded by Arctic Embed 2.0 (768 dimensions), each index force-merged to one segment. Recall is against
`exact`, whose top result matched a NumPy brute-force search on 50 of 50 queries.

| Profile | Recall@10 | Recall@100 | p50 | p95 | Size on disk |
|---|---|---|---|---|---|
| `accurate` | 0.946 | 0.901 | 6.9 ms | 17.7 ms | 129 MB |
| `compact` | 0.984 | 0.899 | 6.7 ms | 17.4 ms | 138 MB |
| `exact` | 1.000 | 1.000 | 53.4 ms | 117.9 ms | 647 MB |

- Hybrid search asks for 100 vector results, so recall@100 is the figure that matters for fusion: about 0.90 for both
  approximate profiles.
- `exact` takes about five times the disk: OpenSearch 3.x leaves vectors out of the stored document only on
  k-NN-enabled indexes, and `exact` is not one. Its latency grows with the catalogue.
- **Not measured:** memory. The k-NN plugin's native memory statistic stayed at 0 for every index after the queries,
  and the cause was not found, so this does not show how much memory `compact` saves. One machine, one run; latency
  here includes the HTTP round trip from Python.

**Changing profile or model.** The account's index name is an alias over a dated index. `PUT /v1/account/vector-profile`
and `POST /v1/catalog/reindex` start a background job that builds a new index next to the old one, copies the products,
checks the count, then swaps the alias atomically and deletes the old index. When the model is unchanged the vectors are
copied inside the cluster (an OpenSearch task, polled for progress); otherwise every product is embedded again (this
costs money with Azure OpenAI). With no model configured, `POST /v1/catalog/reindex` still rebuilds: an index with
vectors keeps them, copied as they are with their model and profile, and one without stays keyword-only
(`reused_vectors` is then false). Search keeps using the old index until the swap; if the rebuild fails, the new index is
removed and the old one keeps serving. An index from before aliases (a plain index under the account's name) is
replaced in the same atomic step. `GET /v1/account` reports `index_vector_profile`, `reindex_needed` and
`rebuild_in_progress`. A full catalogue sync uses the same job and swap; while one is open these two routes answer 409.

The request answers 202 with the job:

```json
{"vector_profile": "exact", "job": {"job_id": "rb-3f9a1c0b7d2e", "status": "queued", "vector_profile": "exact",
 "documents_total": null, "documents_done": 0, "reused_vectors": null, "error": null, "cancel_requested": false,
 "created_at": "...", "started_at": null, "finished_at": null, "sync_id": null}}
```

Poll `GET /v1/catalog/rebuilds/{job_id}`. `status` is `queued`, `running`, `succeeded`, `failed` or `cancelled`. While running,
`documents_done` of `documents_total` advances (per batch when products are embedded again, per poll of the cluster task
when vectors are copied). When done, `reused_vectors` says which path ran; on failure `error` holds the exception type
and a short message (at most 300 characters). An account has at most one queued or running job; a second request gets
409 with the active job in the body. A profile change is refused with 409 before it is stored while a rebuild is active,
so retry it after the job ends. A failed job leaves the old index serving and `reindex_needed` true; retry with
`POST /v1/catalog/reindex`. A transient failure while polling the cluster task (unreachable, HTTP 5xx or 429) is retried
three times, after 0.5, 1 and 2 s, before the job fails.

**Cancelling.** `POST /v1/catalog/rebuilds/{job_id}/cancel` with the secret key (control plane). A queued job becomes
`cancelled` at once and nothing runs (200). A running job gets `cancel_requested: true` and the answer is 202; it stops
at its next safe point: the next poll of the cluster task (every second; the task is cancelled in the cluster and
waited for, up to 30 s), the next batch when products are embedded again, or just before the swap. It then deletes the
new index, leaves the alias on the old one, releases the account and ends `cancelled`; poll the job to see that. Search
keeps working throughout. Once a job has started the swap it cannot be cancelled: 409 with the job, as for a job that
has `succeeded` or `failed`. Cancelling a `cancelled` job again is 200. A process that died with a cancel pending has
its job ended `cancelled` by the restart sweep below.

**Loads and deletes during a rebuild or a sync commit.** Copying does not carry over writes made to the old index
meanwhile, so the account is held for the whole job: `PUT /v1/catalog/products`, `PATCH /v1/catalog/products` and both
delete routes answer 409 with `Retry-After: 5` and `X-Rebuild-Job: <job_id>`. Search is not affected. The hold is a
lease row in the accounts database (`account_leases`), so it works across API processes that share the SQLite file on
one host, or across hosts with Postgres. A load or delete takes the same lease for its own duration (60 s at most,
released when it ends); a rebuild that finds one in flight waits up to 30 s for it, and a write that finds another
process's write waits up to 5 s, then answers 409 with `Retry-After: 1`. A running rebuild renews its lease and the
job's heartbeat every third of `DISCOVERY_REBUILD_LEASE_SECONDS`; if it ever loses the lease it stops and the job fails.
A rebuild that cannot get the lease within 30 s fails with `account busy`. Sync batches take a lease of their own (300
s), so they do not hold writes up.

**Restarts.** Jobs live in the accounts database (`rebuild_jobs`) and run in threads of the API process, so stopping the
process stops the job. A sync commit is such a job (it carries the `sync_id`); after its process dies the sync can also
stay busy for up to 300 s, until its lease expires. Each API process has a random owner id and refreshes a heartbeat row
(`rebuild_owners`) every lease period; a queued job records the owner that will run it. A running job counts as dead
when it has no heartbeat for three lease periods. A queued job counts as dead when its owner has not been seen for three
lease periods, or, with no owner row at all (a job from before this table, or an owner already cleaned up), when it was
created that long ago. A queued job's age alone never fails it while its owner is alive. A dead job is failed with error
`interrupted`. Every API process does this for all accounts when it starts, and for one account before each new rebuild
of it, and deletes owner rows older than the same period, so a dead job holds the account for three lease periods at
most (writes are free again once its lease expires, after one). A process that stops cleanly deletes its owner row; jobs
it had still queued are not handed to another process, and are failed after the same three lease periods.

**Unused indexes.** A failed or cancelled rebuild deletes its new index. If that delete fails, or the process dies
mid-copy, or deleting the old index after a swap fails, a dated index (`<account index>-<20 digits>`) is left that no
alias points at. Three things remove it. A rebuild, holding the account, deletes every such index of its account before
it starts and again when it fails or is cancelled (never after it lost the lease, when another holder may own a fresh
index, and never once the swap was sent: if the swap's answer fails, the alias is read again and the index it points at is kept). A scheduled sweep on the control plane (`DISCOVERY_ORPHAN_SWEEP_SECONDS`, daily by default) checks each account:
it first ends a job a dead process left behind (as at a restart), skips an account with a queued or running rebuild, takes the account's lease (a busy account is tried again an hour
later), and deletes dated indexes of that account no alias points at that are older than
`DISCOVERY_ORPHAN_MIN_AGE_SECONDS` (1 hour). Names are matched exactly, never by wildcard, and the index creation time
comes from the cluster. It logs counts only. Deleting the account also removes them (below). None of this deletes the
index of an open sync, which has the same kind of name. The sweep expires a sync idle for 24 hours and deletes its index
at once; with the sweep off, only starting a new sync does that.

**Several processes.** Each API process caches what an account's index holds (model, profile, attribute types). Before
using the cache it compares the time of the account's last successful rebuild, read from the accounts database, so a
rebuild run by one process reaches the others on their next request.

## Merchandising

Rules and synonyms are per account, take effect on the next search with no re-index, and involve no model.
Queries and terms are compared after normalisation (NFKC, case-folded, spaces collapsed). Search responses list
`applied_rules` and `expanded_queries`.

**Synonyms.** A `two_way` set (`{"kind": "two_way", "terms": ["tv", "television"]}`) makes every term stand for the
others; a `one_way` set (`{"kind": "one_way", "input": "couch", "synonyms": ["sofa"]}`) expands `couch` to `sofa` but
not the reverse. A term matches whole words, or characters for Japanese and Chinese (`カウチ` inside `革のカウチ`). Each
match rewrites the query (`grey couch` also searches `grey sofa`, up to 5 rewrites), and a product matching the query
or any rewrite counts. Synonyms widen the keyword side only; the model side embeds the query as typed.

A set takes an optional `enabled` (default `true`). A disabled set is stored and listed but not used in search or in
the preview's with-merchandising side. Enable or disable a set by replacing it with
`PUT /v1/merchandising/synonyms/{synonym_id}` (the whole body, like rules). Synonyms are expanded at query time, not
stored in an OpenSearch analyzer, so enabling, disabling, creating or deleting a set applies to the next search with
no re-index.

**Rules.** A rule has a condition and at least one action:

```json
{
  "name": "Black Friday sofas",
  "condition": {"match": "contains", "query": "sofa"},
  "starts_at": "2026-11-27T00:00:00Z", "ends_at": "2026-12-01T00:00:00Z",
  "priority": 10,
  "pins": [{"product_id": "SKU-42", "position": 1}],
  "boosts": [{"field": "brand", "values": ["Acme"], "factor": 3}, {"field": "color", "values": ["beige"], "factor": 0.5}],
  "hide": ["SKU-OLD"]
}
```

- **Condition:** `is` (the whole query), `contains` (whole words, or characters for Japanese and Chinese) or `always`.
  Optional `starts_at` and `ends_at` (with a time zone) and `enabled`.
- **Order of actions**, on the top 100 results after keyword and vector fusion: hide, then multiply scores by every
  matching boost (`factor` below 1 buries) and re-sort, then pin. Boosts can match `product_id`, `brand`, `color`,
  `locale` or `attributes.<key>` (for example `{"field": "attributes.category", "values": ["Sofas"], "factor": 2}`). An
  attribute boost compares text, case-insensitively, and booleans as `"true"` or `"false"`; a list matches if any entry
  does; numbers are not compared (filter on them instead).
- **Several rules:** up to 10 matching rules apply, highest `priority` first; the higher-priority rule wins a contested
  pin position. A pinned product that search did not find is fetched by ID and placed anyway; one that does not exist,
  or is in another locale than the request, is skipped.
- **Paging:** when a rule matches, the reranked top 100 are paged, and `total_matches` counts that list, as for hybrid
  search.
- **Limits:** 500 rules and 2000 synonym sets per account; 20 pins, 10 boosts and 100 hidden products per rule.

## Autocomplete and query suggestions

`POST /v1/catalog/suggest` answers as the shopper types. **No model runs** and nothing is logged.

```json
{"query": "so", "limit": 5, "locale": "us"}
```

```json
{"query": "so",
 "suggestions": [{"text": "sofa", "kind": "query"}, {"text": "grey sofa", "kind": "query"},
                 {"text": "Sofa Co", "kind": "brand"}, {"text": "Sofas", "kind": "category"}],
 "products": [{"product_id": "SKU-1", "title": "Grey three-seat sofa", "brand": "Acme"}]}
```

`query` is 1 to 100 characters, `limit` 1 to 10 (default 5) and applies to `suggestions` and to `products`
separately; `locale` is optional, as on search. `suggestions` are query completions first, then brands, then
categories, without repeats.

**Where suggestions come from.**

- **Query completions** are the account's own popular searches, mined in the background by the API itself (below)
  and stored per account. A completion is offered when it starts with the typed text, or failing that when one of its words does.
  Order is fixed: whole-text prefix first, then most searched, then alphabetical.
- **Products, brands and categories** come from the account's index at request time: products whose title or brand
  matches every typed word, the last one as a prefix; brands with a word that starts with the typed text; and values
  of the `category` attribute (if the catalogue has one, as text) that start with it, ignoring case. Product,
  brand and category lookups start at 2 characters (1 for Japanese and Chinese).
- **A new account** with no search history gets products, brands and categories only. Completions appear at the
  next mining run after some queries pass the thresholds below (within an hour, see Automatic mining).

**No re-index.** The product part uses OpenSearch's `bool_prefix` matching on the existing `title` and `brand` fields,
so every existing index works as it is. A dedicated `search_as_you_type` or edge n-gram field would be faster on very
large catalogues but needs a mapping change and a rebuild; it is a follow-up, not needed today.

**Merchandising.**

- A completion is stored only if the account's search, with its enabled synonyms and rules but without approved
  rewrites, finds at least one product for it when mining runs. A completion that found products only through a
  synonym is dropped at once when that synonym set is disabled or deleted (it no longer expands).
- Queries whose searches found nothing, including ones an approved rewrite rescued, are never mined.
- On a hybrid index the model side finds products for almost any text, so the at-least-one-product check mostly
  matters for keyword-only indexes; the search-log rules above still apply to both.
- Products hidden by an enabled rule that applies to the typed text (an `always` rule, for example) are not suggested.
  Disabled rules and synonym sets have no effect. Pins and boosts do not reorder suggestions.

**Privacy.**

- Only aggregates are stored: the normalised query text, its count and when it was mined. Counts are never returned
  by the API.
- A query becomes a completion only after at least 5 first-page searches that found products, on at least 2
  different days (UTC), in the window (30 days). The schedule uses these values; the operator command takes them as flags.
- **Known gap: the thresholds count searches and days, not people.** The query log has no end-user identity, by
  design, so nothing can tell five people from one person searching five times. One person who searches, say, their
  own name plus a product word 5 times over 2 days makes it a completion shown to every shopper; the filter below
  catches emails and numbers, not names. The same path lets someone plant an offensive completion, as long as the
  query still finds a product. The control is the **block list** below: a merchant who sees such a completion blocks
  a word of it, and it stops being served on the next request (on a data plane, after its next poll).
- Text is dropped if it contains `@`, `http` or `www.`, has 6 or more digits in a row, has 7 or more digits once
  spaces, dashes, dots, brackets and `+` between them are ignored (phone, card and account numbers), is longer than 64
  characters, or has more than 8 words.
- Each run replaces the account's set, so a query that no longer qualifies disappears. A set mined longer ago than the
  query-log retention (`DISCOVERY_QUERY_LOG_RETENTION_DAYS`) is not served, so suggestions never outlive the searches
  they came from. Account deletion removes them with the other account rows.

**Block list.** Each account keeps up to 1000 blocked terms (a word or phrase, 1 to 100 characters, normalised like
queries). A completion that contains a blocked term, as whole words (or characters for Japanese and Chinese), is
never served, and mining skips it. No re-mining is needed after a block: the next request already hides it. Blocking `jane` removes `jane doe sofa` and `sofa jane`, not `janet`.
It applies to mined query completions only; brands, categories and products come from the catalogue. Secret key
only; changes bump the account's configuration version like any merchandising change.

| Route | What it does |
|---|---|
| `GET /v1/merchandising/suggestion-blocks` | `{"blocks": [{"block_id", "term", "created_at"}]}`, oldest first |
| `POST /v1/merchandising/suggestion-blocks` `{"term"}` | Blocks a term: 201 with the block; 409 if already blocked or past the limit |
| `DELETE /v1/merchandising/suggestion-blocks/{block_id}` | Unblocks: 204, or 404 |

**Automatic mining.** The API keeps every account's completions fresh itself; no operator command or cron is needed,
self-run or hosted. On the control plane (`DISCOVERY_ROLE` `all` or `control`, never `data`), with the OpenSearch
backend and the query log on, a background loop looks for due accounts every `DISCOVERY_JOB_TICK_SECONDS` (default
60) and mines up to `DISCOVERY_JOB_ACCOUNTS_PER_TICK` (default 20) of them, one at a time on one worker thread.

- **Which accounts.** Every account with searches in the last 30 days, and every account whose last run stored
  completions (so a set whose searches stopped is cleared rather than left to age out).
- **How often.** Each account every `DISCOVERY_SUGGESTION_MINING_SECONDS` (default 86400, one day; at least 60, or
  `0` to turn the schedule off). An account whose last run stored nothing is checked again after an hour, so a new
  account's first completions appear soon after its searches qualify; that check is one query-log count when nothing
  qualifies, and writes nothing. A failed run is retried after an hour.
- **One run per account.** The last run of each account is a row in the accounts database (`job_runs`, SQLite or
  Postgres), and that row is the lease: a run takes it in one atomic statement and renews it while it works, so with
  several control-plane hosts only one mines a given account per period. A run whose process died stops renewing and
  is taken over once its lease (5 minutes) expires.
- **Never slows search.** Mining runs off the request path, one search at a time, through its own OpenSearch
  client with a 3-second timeout (or the request timeout, if shorter). A run stops after 10 minutes. When more than a
  tenth of its checks (and more than two) fail, a run stops and writes nothing (`CatalogueUnavailable`), so a cluster
  outage never empties a set; the data plane keeps serving the last set either way. Failures are logged by exception
  type only, never with query text.
- Same thresholds, privacy filter and block list as above; no model runs. The zero-result rewrite job
  (`app.merchandising.suggest`) is not scheduled: it stays an operator command.

**Status and "Refresh now".** Secret key only; the admin console's Query suggestions screen shows both, with the
block list.

| Route | What it does |
|---|---|
| `GET /v1/merchandising/suggestions/status` | `state` (`never`, `running`, `succeeded`, `failed`, `interrupted`), `available`, `automatic`, `interval_seconds`, `completions`, `last_mined_at`, `last_run_started_at`, `last_run_finished_at`, `last_run_trigger` (`schedule` or `manual`), `next_run_at`, `last_error` (an exception type) and `counts` of the last successful run (`candidates`, `private_dropped`, `blocked`, `zero_now`, `search_failures`, `stored`). Never query text |
| `POST /v1/merchandising/suggestions/refresh` | Mines the account now, in the background: 202 with the status. While a run holds the account (here or on another host) it starts nothing and reports that run. 10 an hour per account (429 beyond); 503 where mining cannot run (no OpenSearch backend or query log). Works with the schedule off |

**The mining command.** Operators can still run a pass by hand, from the service directory with the API's
environment (for example with the schedule off):

```bash
PYTHONPATH=. python3 -m app.suggestions.mine --account-id ACCOUNT          # or --all-accounts
PYTHONPATH=. python3 -m app.suggestions.mine --all-accounts --days 30 --min-searches 5 --min-days 2 --limit 1000
```

It prints a JSON report per account (`candidates`, `private_dropped`, `blocked`, `zero_now`, `search_failures`, `stored`) and
never prints query text. Up to 1000 completions per account. Storing a new set bumps the account's configuration
version, so a data plane picks it up on its next poll.

**Keys, quotas and limits.**

- Secret keys and public `dpk_` keys, with the same origin check and CORS as search (it is a `POST`, so the existing
  preflight rules apply unchanged).
- A suggest request is not counted as a search and is not metered, like the merchandising preview: typing must not
  use up the monthly search quota. When a `free` account has reached its monthly search limit, suggest answers the
  same 429 `quota_exceeded`, since the searches it leads to would be refused.
- Public-key requests count toward `DISCOVERY_PUBLIC_KEY_RATE_LIMIT` and `DISCOVERY_PUBLIC_IP_RATE_LIMIT`, shared
  with search and events. Debounce in the page (the demo waits 150 ms and needs 2 characters).
- 503 when OpenSearch cannot be reached.

The demo search box in the web app uses `POST /v1/products/suggest`, the same product matching over the shared demo
index (no completions, no merchandising), with keyboard support and ARIA combobox roles.

## Search analytics

Every catalogue search is logged for the account that made it, and the response carries a `query_id` so later
events (such as clicks) can refer to it.

- **Stored:** the account, `query_id`, time, the normalised query (NFKC, case-folded, spaces collapsed, so `Sofa` and
  `ＳＯＦＡ` count as one), locale, page, total matches, results returned, `retrieval` (hybrid or keyword-only), the
  product IDs of the page (up to 50), the page size and the latency.
- **Not stored:** anything about who searched. The API has no end-user identity, and no IP address or header is kept.
  A query can still contain personal data if a shopper types it, which is why records expire.
- **Retention:** 90 days by default (`DISCOVERY_QUERY_LOG_RETENTION_DAYS`), the owner's choice on 2026-12-09: a full quarter, so seasonal trends and before-and-after comparisons are visible. Old records are deleted when the API starts
  and every 1000 searches.
- **Counting:** reports count first pages only, so paging through results does not count as another search. Searches
  that failed (cluster unavailable) are not logged. A failure to log never fails the search.
- **Storage:** the accounts database (SQLite or Postgres), in a `query_log` table. Field names follow OpenSearch User Behavior Insights where they overlap (`query_id`, `user_query`,
  `query_response_hit_ids`) so the log can be exported in that shape.

`GET /v1/analytics/summary` also reports `rescued_searches`: first-page searches answered by an approved rewrite (see
below). A rescued search is logged with its final counts, so it leaves the zero-result list; the log keeps the rewrite
in `rewritten_query`.

The zero-result list is the input for synonyms and for the rewrites below.

## Click and conversion events

`POST /v1/catalog/events` records what shoppers did with a search's results. The body is `{"events": [...]}` with 1 to
100 events, each in the OpenSearch User Behavior Insights (UBI) 1.3.0 event shape:

```json
{"events": [{
  "action_name": "click",
  "timestamp": "2026-12-10T09:30:00Z",
  "query_id": "<query_id from the search response>",
  "event_attributes": {"object": {"object_id": "P1"}}
}]}
```

The answer is `{"accepted": n, "duplicates": n, "rejected": [{"index": i, "reason": "..."}]}`. The request fails as a
whole (422) only when it is malformed, for example over 100 events or a missing `action_name`; a bad single event is
listed in `rejected` and does not stop the others.

- **Accepted actions:** `click`, `add_to_cart`, `purchase`. Anything else is rejected as `unsupported_action`.
- **Validation:** `unknown_query` when `query_id` is missing or is not one of this account's searches (the same answer
  whether it never existed or belongs to another account); `not_in_results` when `object_id` is missing or is not among
  the product IDs that search returned; `bad_timestamp` when `timestamp` has no offset (`Z` or `+02:00`), is more than 5
  minutes in the future, or is more than 5 minutes before the search. The same event sent twice (same query, action,
  product and timestamp) counts once and is reported in `duplicates`.
- **Position:** the server derives it as the product's rank in the search (across pages). A `position` sent by the
  client is accepted and ignored.
- **Not stored:** `client_id`, `session_id`, `user_id`, `message`, `message_type`, `application`, `user_query` and the
  IP address are accepted, so UBI clients work unchanged, and dropped. An event holds only the account, `query_id`,
  action, product, position and times. Events expire with the searches (`DISCOVERY_QUERY_LOG_RETENTION_DAYS`) and are
  deleted with the account.
- **Rate limit:** per account, `DISCOVERY_EVENTS_RATE_LIMIT` (default `600/minute`); over it the API answers 429.
- **Needs the log:** 503 when search analytics is off.
- **Where to send them from:** your server with a secret key, or a shopper's browser with a public key (see Public
  keys and browsers). Never put a secret key in a page.

Reports (first-page searches in the window, like the other figures): `GET /v1/analytics/summary` adds
`clicked_searches`, `click_through_rate`, `add_to_cart_searches`, `purchase_searches`, `conversion_rate`
(purchase searches over searches), `mean_click_position` (null with no clicks) and `rescued_clicked_searches`.
`GET /v1/analytics/low-engagement-queries` lists queries that returned results, have at least `min_searches` searches
(default 5) and a low click-through, lowest first, with `query`, `searches`, `clicked_searches` and
`click_through_rate`.

`GET /v1/analytics/ubi-export?kind=queries` or `kind=events` returns `application/x-ndjson`: one UBI 1.3.0 object per
line, the newest `limit` records of the window, oldest first.

## Zero-result rewrites

For a query that finds nothing, an approved rewrite is searched instead. **No model runs at query time.** The flow:

1. Shoppers search; queries that found nothing are in the search log.
2. An offline job asks a model for alternative wordings of those queries, checks each against the account's catalogue
   (it must return at least one product) and stores the survivors as `suggested`.
3. A person reviews them and approves or rejects each one. Only `approved` rewrites ever affect search.
4. When a search returns no matches and its query has an approved rewrite, the same search runs again with the rewrite
   (same filters, locale and paging, with the account's synonyms and rules for the rewrite text). The response carries
   `rewritten_query`, and results are for that text. The rewrite is tried once; if it finds nothing either, the original
   empty answer is returned. A query that finds results is never rewritten, and `/v1/merchandising/preview` applies
   rewrites only in its `with_merchandising` half.

Rewrites are matched on the normalised query (see Search analytics). Several approved rewrites for one query: the one
that returned the most products when checked wins, then the newest. An account holds up to 2000.

Routes (`X-API-Key`):

- `GET /v1/merchandising/rewrites?status=suggested|approved|rejected`: `{"rewrites": [...]}` with the query, rewrite,
  `status`, `source` (`manual`, `mcp` for an MCP proposal, or `llm:<provider>`), `products_found` and up to 3 `sample_product_ids`.
- `POST /v1/merchandising/rewrites` with `{"query", "rewrite"}`: adds one by hand. It is searched against the catalogue
  first (422 if it finds nothing), then stored as `approved` with source `manual`. 409 for a duplicate or past the limit.
- `POST /v1/merchandising/rewrites/{id}/approve` and `/reject`: 404 if the rewrite is not the account's. A rejected
  rewrite is kept, so the job does not suggest that query again.
- `DELETE /v1/merchandising/rewrites/{id}`: 204, or 404.

**Scheduled, behind two gates, both off by default.** The API can run the suggestion job itself, on the control
plane, once a day per account (`DISCOVERY_REWRITE_SECONDS`, default 86400; `0` turns the schedule off):

1. **The operator names a provider:** `DISCOVERY_REWRITE_PROVIDER` is `none` (the default: the job is not registered,
   and nothing can start a model call), `azure_openai_chat` (uses the `DISCOVERY_INTENT_PROVIDER=azure_openai_chat`
   settings), `claude_cli` (model `DISCOVERY_REWRITE_CLAUDE_MODEL`, default `haiku`), or `scripted` (fixed replies from
   `DISCOVERY_REWRITE_SCRIPTED_TEXT`, comma-separated, and no model; the `local` and `test` environments only). The live
   providers need `DISCOVERY_NO_MODEL=false`. The repository has no local chat model, so self-run has none to offer.
2. **The merchant opts the account in** on the console's Proposals screen, which says plainly that the text of the
   shop's zero-result searches is sent to the configured model. The setting is per account, stored with the
   merchandising settings on the control plane; the data plane never reads it.

Each run takes at most 50 zero-result queries and tries 3 candidates for each. It stops once 50 suggestions wait for
review, so the queue cannot flood. A query that looks private (as for query completions: `@`, `http`, `www.`, long
digit runs) is never sent. Every proposal is stored as `suggested` and changes nothing until a person approves it.
The run uses the same lease and time budget as suggestion mining (15 minutes here), and stops early, as failed, when
more than a tenth of its model calls or catalogue checks fail. A run that proposed nothing waits the full interval,
since every check can call the model. Failures are logged by type only; query text and model replies are never logged.

| Route | What it does |
|---|---|
| `GET /v1/merchandising/rewrite-suggestions` | `available` (a provider is configured), `provider`, `enabled` (the account's opt-in), `automatic`, `interval_seconds`, `state`, the last run's times, trigger and error type, `next_run_at`, `pending` and `max_pending` (suggestions waiting for review), and `counts` of the last run. Never query text |
| `PUT /v1/merchandising/rewrite-suggestions` `{"enabled"}` | Opts in or out. 409 when turning it on without a provider. Turning it off stops runs; proposals already made stay for review |
| `POST /v1/merchandising/rewrite-suggestions/run` | Runs now, in the background: 202 with the status. 409 unless opted in, 503 without a provider, 4 an hour per account (429). Starts nothing while a run holds the account |

**The command.** Operators can still run it by hand. Run it from the service
directory with the same environment as the API (`DISCOVERY_ACCOUNTS_DB` or `DISCOVERY_DATABASE_URL`, OpenSearch and embedding settings):

```bash
# No model: the scripted provider proposes the texts you give it, to try the flow end to end.
PYTHONPATH=. python3 -m app.merchandising.suggest --account-id ACCOUNT --provider scripted --scripted-rewrite sofa

# Live models send query text to the provider and need --confirm-live.
PYTHONPATH=. python3 -m app.merchandising.suggest --account-id ACCOUNT --provider claude_cli --model haiku --confirm-live
PYTHONPATH=. python3 -m app.merchandising.suggest --account-id ACCOUNT --provider azure_openai_chat --confirm-live
```

`--days` (default 30) and `--limit` (default 50) pick the zero-result queries; `--max-per-query` (default 3) caps the
candidates tried for each. Queries that already have a rewrite in any status, and queries that now find products, are
skipped. A model failure for one query is counted and skipped without stopping the run, and the query text is not
printed with it. The job prints a JSON report: `queries_seen`, `private_dropped`, `skipped_existing`, `skipped_now_found`,
`provider_failures`, `candidates`, `suggested`, `search_failures` and `queue_full`. `azure_openai_chat` uses the existing
`DISCOVERY_INTENT_PROVIDER=azure_openai_chat` settings.

## MCP tools

A customer's own AI agent (Claude Code, Claude Desktop, an IDE agent and so on) can read the account's search
analytics and work with its merchandising through the [Model Context Protocol](https://modelcontextprotocol.io). **No
model runs on our side**: the agent and its model are the customer's, and the API only answers tool calls. Nothing
here changes how search runs. Code: `app/routes/mcp.py`.

Off by default. Set `DISCOVERY_MCP_ENABLED=true` to turn it on; while off, `/v1/mcp` answers 404.

**Endpoint:** `POST /api/discovery/v1/mcp`, the MCP Streamable HTTP transport, protocol revision 2025-11-25 (2025-06-18
and 2025-03-26 are accepted too). One JSON-RPC 2.0 message per request; the answer is always `application/json`. The
server is stateless: no session ID and no event stream, and `GET` answers 405. Batches are refused. A client that asks
for a newer revision in the `MCP-Protocol-Version` header gets 400, which tells it to fall back to `initialize`.

**Authentication:** the account's secret API key, as `X-API-Key: <key>` or `Authorization: Bearer <key>`. Public
(`dpk_`) keys are refused (403, `key_scope`). Every tool sees only the key's account, exactly as the REST routes do. A
request that carries an `Origin` header is refused (403): this endpoint is for agents, not web pages. Monthly search
limits apply (below).

| Tool | Reads or writes | Same as |
|---|---|---|
| `analytics_summary` `{days?}` | Reads | `GET /v1/analytics/summary` |
| `top_queries` `{days?, limit?}` | Reads | `GET /v1/analytics/top-queries` |
| `zero_result_queries` `{days?, limit?}` | Reads | `GET /v1/analytics/zero-result-queries` |
| `low_engagement_queries` `{days?, limit?, min_searches?}` | Reads | `GET /v1/analytics/low-engagement-queries` |
| `list_rules`, `get_rule` `{rule_id}` | Reads | `GET /v1/merchandising/rules`, `.../rules/{rule_id}` |
| `list_synonyms` | Reads | `GET /v1/merchandising/synonyms` |
| `list_rewrites` `{status?}` | Reads | `GET /v1/merchandising/rewrites` |
| `search_preview` (a search request) | Reads | `POST /v1/merchandising/preview`: results with and without merchandising. Not logged for analytics, but counts as one search toward the plan's monthly limit |
| `propose_rewrite` `{query, rewrite}` | Proposes | Like `POST /v1/merchandising/rewrites`, but stored as `suggested` with source `mcp` |
| `create_rule` (a rule body) | Proposes | Like `POST /v1/merchandising/rules`, but always created with `enabled: false` |
| `create_synonym_set` (a synonym set body) | Proposes | Like `POST /v1/merchandising/synonyms`, but always created with `enabled: false` |

Arguments are validated by the same models as the REST routes, and each tool's input schema comes from them.

**Writes are proposals only.** `propose_rewrite` checks the rewrite against the catalogue (it must find at least one
product) and stores it as `suggested`, like the offline suggestion job; search ignores it until a person approves it
with `POST /v1/merchandising/rewrites/{id}/approve`. `create_rule` stores a disabled rule; it changes no search until a
person enables it with `PUT /v1/merchandising/rules/{rule_id}`. `create_synonym_set` stores a disabled synonym set;
search ignores it until a person enables it with `PUT /v1/merchandising/synonyms/{synonym_id}`. No tool approves,
rejects, enables, replaces or deletes anything. Proposed rewrites carry `source: "mcp"`, so a reviewer can tell them
apart, and each write is logged by the API with the account and the ID it created.

A tool that cannot do what was asked (bad arguments, an unknown rule ID, a duplicate rewrite, the monthly limit) answers
with a normal result marked `isError: true` and a message the agent can read. An unknown method is JSON-RPC error
-32601; an unknown tool or malformed `params` is -32602.

Connect Claude Code (replace the URL with your API's address and the key with a secret key of the account):

```bash
claude mcp add --transport http catalogue http://127.0.0.1:8110/api/discovery/v1/mcp --header "Authorization: Bearer $DISCOVERY_API_KEY"
```

Or in a client's JSON configuration (the `mcpServers` form that Claude Code's `.mcp.json` and many IDE agents read):

```json
{
  "mcpServers": {
    "catalogue": {
      "type": "http",
      "url": "http://127.0.0.1:8110/api/discovery/v1/mcp",
      "headers": {"Authorization": "Bearer ${DISCOVERY_API_KEY}"}
    }
  }
}
```

Try it by hand with `curl` (the handshake, then a tool call):

```bash
MCP=http://127.0.0.1:8110/api/discovery/v1/mcp
curl -s "$MCP" -H "Authorization: Bearer $DISCOVERY_API_KEY" -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25","capabilities":{},"clientInfo":{"name":"curl","version":"1"}}}'
curl -s "$MCP" -H "Authorization: Bearer $DISCOVERY_API_KEY" -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"zero_result_queries","arguments":{"days":30}}}'
```

A remote client run by a hosted service (for example a connector added in the Claude apps) calls the API from that
service's servers, so the API must be reachable from the internet over https. The self-run package binds to
`127.0.0.1` and does not set that up.

## Deleting an account

`DELETE /v1/account` with body `{"confirm": "<account_id>"}` deletes the account for good. A missing body or a wrong ID
is 422 and nothing is touched. Success is 200 with `account_id`, `deleted_indexes` and `deleted_rows` (rows per table).
Afterwards every key answers 401 and the sign-in that owned the account can sign up again.

**Removed:** the account's OpenSearch index (the alias target, an old plain index of the same name, and any orphaned
`<alias>-<20 digits>` index, from an open sync or left by a killed rebuild), and every database row with that
`account_id`: the account, keys, rebuild jobs and leases, syncs and their recorded writes, merchandising rules,
synonyms, rewrites and the search log. The table list is read from the database, so tables added later are covered.
Indexes are deleted by exact name, never by wildcard.

**Order, and why a retry is safe:** the account lease is taken first (purpose `delete`), then the sync lease, then the
indexes are deleted, then the rows are purged in one transaction. If OpenSearch fails the answer is 503 and no row has
changed, so the key still works and the same request can be repeated. An index that is already gone is not an error.

**409** (with `Retry-After: 5`) when a rebuild or sync commit is queued or running (the job is in `X-Rebuild-Job`) or
another load, delete, sync batch or deletion holds the account. Loads and deletes that arrive during a deletion also get
409.

**Requests in flight.** A request that authenticated just before the deletion cannot leave data behind: a load or
delete that waited for the lease re-checks the account and answers 401 rather than recreate the index, and database
triggers on every account table (except `accounts`, `api_keys`, which has a foreign key, and `account_leases`) drop any
insert for an account that no longer exists, such as a search being logged or a rule being saved.

**Operator command**, for an account whose key is lost, or to sweep leftovers (repeating it is safe; an unknown ID
still removes orphaned indexes and stray rows and reports `account_row_found: false`):

```bash
python -m app.accounts.delete --account-id acct-... --confirm
```

It reads the same `DISCOVERY_*` settings as the API and prints a JSON report. Exit 0 on success, 2 when refused (no
`--confirm`, missing settings) or the account is busy, 1 on any other failure.

**Not removed:** OpenSearch query-insights `top_queries-*` indexes, if that plugin is on (cluster-wide; they expire on
their own schedule), server logs, and backups or snapshots of the cluster or the database.

## Isolation and keys

- The account comes from the key, never from the request body; extra body fields are rejected.
- Each account has its own OpenSearch index, `discovery-products-v2-<account_id>`. An account cannot search, change or
  delete another account's products.
- Keys are 256-bit random values. Secret keys have the prefix `dsk_` (full power); public keys have the prefix `dpk_`
  (search and events only, from allowed origins). Only their SHA-256 digest is stored.
- Every route that is not search, suggest or events refuses a public key with 403 `key_scope`, without looking the key up.

## Public keys and browsers

**Key kinds.** A secret key (`dsk_`) has full power and must never be in a web page. A public key (`dpk_`) can only
call `POST /v1/catalog/search`, `POST /v1/catalog/suggest` and `POST /v1/catalog/events`, and only from a browser page whose origin the key lists.
Every other route refuses it.

**Creating one** (with a secret key):

```bash
curl -X POST "$API/api/discovery/v1/account/keys" -H "X-API-Key: $SECRET_KEY" -H "Content-Type: application/json" \
  -d '{"kind": "public", "allowed_origins": ["https://shop.example.com", "http://localhost:5173"]}'
```

The answer has the key (shown once), `"kind": "public"` and the normalised `allowed_origins`. Origin rules: 1 to 20
exact origins; scheme, host and optional port only; no wildcards, paths, query, fragment or user info; `http` only for
`localhost` and `127.0.0.1`; no other IP addresses; default ports (`:443` for https, `:80` for http) are dropped
because browsers leave them out of `Origin`. Bad origins answer 422 with the reason.

**Listing and revoking.** `GET /v1/account/keys` shows each active key's hint, kind and origins.
`DELETE /v1/account/keys/{key_hint}` revokes either kind; a revoked public key answers 401 at once.

**CORS.** Only `POST /v1/catalog/search`, `POST /v1/catalog/suggest` and `POST /v1/catalog/events` answer a preflight, and only for an origin that
some active public key lists. The answer is 204 with the exact origin in `Access-Control-Allow-Origin` (never `*`),
`Vary: Origin`, `Access-Control-Allow-Methods: POST`, `Access-Control-Allow-Headers: Content-Type, X-API-Key` and
`Access-Control-Max-Age: 600`. A preflight asking for another method or header, or from another origin, gets 403 with
no CORS headers. Real responses carry `Access-Control-Allow-Origin` only when the request used a public key whose own
list holds that `Origin`. There is no `Access-Control-Allow-Credentials`. Secret-key routes never get CORS headers, and
a secret key used on search gets none either.

| Status | Code | Meaning |
|---|---|---|
| 401 | none | No key, an unknown key or a revoked key |
| 403 | `key_scope` | A public key on a route other than search and events |
| 403 | `origin_not_allowed` | A public key with no `Origin` header or one the key does not list |
| 429 | none (`rate limit exceeded`, with `Retry-After`) | A public-key, per-IP or account events rate limit |
| 429 | `quota_exceeded` | The free plan's monthly search limit |

**Rate limits for public-key requests.** `DISCOVERY_PUBLIC_KEY_RATE_LIMIT` (default `600/minute`, per public key) and
`DISCOVERY_PUBLIC_IP_RATE_LIMIT` (default `60/minute`, per client IP). Both are counted on every public-key request.
The account's events limit and monthly search quota still apply on top.

**Example (browser).**

```js
const headers = { "Content-Type": "application/json", "X-API-Key": PUBLIC_KEY };
const found = await (await fetch(`${API}/api/discovery/v1/catalog/search`, {
  method: "POST", headers, body: JSON.stringify({ query: "sofa" }),
})).json();
await fetch(`${API}/api/discovery/v1/catalog/events`, {
  method: "POST", headers,
  body: JSON.stringify({ events: [{
    action_name: "click", query_id: found.query_id, timestamp: new Date().toISOString(),
    event_attributes: { object: { object_id: found.results[0].product_id } },
  }] }),
});
```

**Threat notes.**

- A public key is visible to anyone who loads the page.
- The `Origin` check stops other websites' browsers, not scripts: `curl` can send any `Origin`. The real limits are
  the key's scope, the rate limits and the quotas.
- A shopper or script can send fake clicks and purchases within the rules (the `query_id` must be one of this
  account's own searches and the product must be in its results), so analytics can be skewed. Treat browser events as
  signals. Revoke and rotate a leaked or abused key.
- Searches with a public key use the account's monthly quota, so an abuser can burn it. Events from a public key
  also count against the account's events limit, so abuse can crowd out events your server sends.
- Behind a proxy, set `FORWARDED_ALLOW_IPS` for the API to that proxy's address, or every client shares the proxy's IP
  and its per-IP limit. Never set `*`: a client could then pick its own IP. The self-run stack sets it
  ([SELF_RUN.md](SELF_RUN.md#client-addresses)).
- With the default `memory://` storage, rate limits count per process.

## Sign-up protection

`DISCOVERY_SIGNUP_MODE` has three values.

- `off`: `POST /v1/accounts` answers 404.
- `open`: anyone can create accounts. This is for local use. Staging and production refuse to start with it.
- `verified`: the request needs `Authorization: Bearer <token>`, a token from an OpenID Connect identity provider that
  signs with RS256 (Entra External ID, Keycloak or Ory Kratos all do). A missing or invalid token gets 401
  `authentication required`; if the provider's keys cannot be fetched, 503. In staging and production the issuer and
  key URL must be https.

The identity provider does the sign-up work: passwords, email verification and bot checks. The API checks the token
(signature, issuer, audience, expiry, optional scope, and by default `email_verified`) and nothing else. It does not
log or store the token or the email. It stores `issuer|subject` against the account, and never returns it.

To run Keycloak locally as the provider, see [KEYCLOAK.md](KEYCLOAK.md).

One sign-in gets one account. A second sign-up with the same sign-in answers 409 `an account already exists for this
sign-in`. Extra keys come from `POST /v1/account/keys`. Accounts made in `open` mode have no owner and are not limited.

### Rate limits

Sign-up is limited per client IP (`DISCOVERY_SIGNUP_RATE_LIMIT`) and key creation per account
(`DISCOVERY_KEY_CREATE_RATE_LIMIT`). Every sign-up attempt counts, including refused ones and, when sign-up is off,
the 404s. Key creation counts only requests with a valid key. A request over the limit gets 429
`{"detail": "rate limit exceeded"}` with a `Retry-After` header in seconds. Key creation is counted against the
account ID, so all of an account's keys share one count and a new key does not start a fresh one.

- The default `memory://` storage counts per process. With more than one API process, set
  `DISCOVERY_RATE_LIMIT_STORAGE_URI` to a Redis URL such as `redis://host:6379` (this needs the `redis` package,
  which is not in requirements.txt yet).
- Behind a proxy or load balancer, set `FORWARDED_ALLOW_IPS` for the API to the proxy's address, or every client
  appears to have the proxy's IP.

## Plans and usage

Every account has a plan, `free` by default:

- `free`: subject to the two limits above when they are set (above `0`).
- `usage`: metered and never capped.

Only the operator changes a plan, with a command that needs just the accounts database setting (no OpenSearch). It prints
`{"account_id", "plan", "previous_plan"}` and exits 0, or exits 2 for an unknown account or a missing setting:

```bash
python -m app.accounts.plan --account-id acct-0123456789abcdef --plan usage
```

No HTTP route changes a plan, and there is no billing. With both limits at `0` (the default) nothing is refused, and
searches and events are still counted.

`GET /v1/usage` (needs the key) answers:

```json
{"plan": "free", "month": "2026-12", "searches": 42, "events": 7, "products": 120,
 "limits": {"max_products": 500, "max_searches_per_month": 1000}, "resets_at": "2027-01-01T00:00:00Z"}
```

`limits` values are `null` for the `usage` plan and for a limit set to `0`. It answers 503 when metering is not
available (no accounts database) or OpenSearch cannot be reached.

What counts:

- The month is the calendar month in UTC. `resets_at` is the start of the next one.
- `POST /v1/catalog/search` counts one search. A search the cap blocks is not run and not counted. A search that is
  accepted and later fails upstream (for example a 503 from OpenSearch) is counted. Merchandising previews are not
  counted.
- Events count only when accepted (not rejected, not duplicates) and are never capped.
- `products` is a live count of the account's index, not a stored counter.
- Counters live in the accounts database table `usage_counters`, apart from the query log, so they do not expire with
  its retention. Deleting the account deletes them.

Limit errors are separate from the rate-limit 429s above and have a `code`:

```json
{"detail": "The monthly search limit for this plan is reached; it resets at the start of next month (UTC).",
 "code": "quota_exceeded", "limit": 1000, "resets_at": "2027-01-01T00:00:00+00:00"}
```

This is a 429 from `POST /v1/catalog/search`. A load that would take a `free` account past the product limit is a
409 from `PUT /v1/catalog/products`, checked before anything is written, with no `resets_at`:

```json
{"detail": "This load would take the account past the free plan's limit of 500 products.",
 "code": "quota_exceeded", "limit": 500}
```

The check counts the distinct product IDs in the request that the index does not hold yet, so re-sending an existing
product (an update) is allowed at the limit. Delete products to make room.

## Admin console

The web app serves a merchandiser console at `/admin`, next to the sample storefront at `/`
([SELF_RUN.md](SELF_RUN.md#sample-storefront)), the demo at `/demo`, sign-up at `/signup` and the landing page at
`/welcome/`. It is a front end only: every screen calls the routes on this page with the account's key.

- **Open it:** with the self-run stack, `http://127.0.0.1:8280/admin` ([SELF_RUN.md](SELF_RUN.md)); in development,
  `DISCOVERY_API_PROXY=http://127.0.0.1:8110 npm run dev` in `apps/discovery-web`, then `http://localhost:5173/admin`.
- **Sign in:** paste the account's secret key (`dsk_`). The console checks it with `GET /v1/account` and sends it in
  `X-API-Key`. It is kept in the tab's `sessionStorage` only, so closing the tab or **Sign out** removes it; it is never
  put in `localStorage`, a URL, logs or error messages. Public `dpk_` keys are refused. Any 401 (a revoked key, for
  example) signs the tab out.
- **Proposals:** one screen for what is waiting for a person: suggested zero-result rewrites (including those an AI
  agent proposed through MCP), disabled rules and disabled synonym sets, with a count in the navigation. Rules and
  synonym sets do not record who created them, so the lists show every disabled item, including ones a person turned
  off; an item an agent creates is always disabled. Every approve, reject or turn on opens a confirmation that says
  what will change, and nothing is sent until you confirm. "Preview" opens the preview page, which runs the query
  with and without the saved, enabled rules and synonyms: it cannot simulate a disabled item or a suggested rewrite,
  so it shows today's live results, not what the item would do.
- **Merchandising rules:** list, create, edit, enable or disable, and delete pin, boost, bury and hide rules, and a
  before/after preview of a query (`POST /v1/merchandising/preview`, which uses the saved rules and synonyms). The
  enable switch asks for confirmation before it turns a rule on or off.
- **Synonyms and rewrites:** add and delete synonym sets; approve, reject or delete zero-result rewrites, with where
  each came from (added by a person, the offline suggestion job, or an AI agent through MCP); add a rewrite by hand
  (approved at once). Approving or rejecting a rewrite asks for confirmation first. Each synonym set has an on/off switch (its `enabled` state); changing it asks for confirmation
  and then replaces the set with `PUT /v1/merchandising/synonyms/{id}`. A disabled set is marked "Off".
- **Search analytics:** the summary, top queries, zero-result queries and low-engagement queries over 7, 30 or 90 days.
  Each query links to "Create a rule" or "Suggest a rewrite" with the query filled in.
- **Import products** (`/admin/import`): reads a CSV (comma, semicolon or tab) or JSON file (an array,
  `{"products": [...]}` or one object per line) in the browser, matches its columns to product fields and filter
  attributes, checks every row against the limits above and sends the rest with `PUT /v1/catalog/products`. For trials
  and small catalogues: at most 50,000 products and 50 MB; use the API for regular updates. The file itself is not
  uploaded or stored.
  - Importing a `product_id` again replaces that product. Products missing from the file are not removed. When an ID
    repeats within a file, the last row that passes the checks is sent.
  - `brand` and `color` cannot be used as filters, so the screen offers to add them as the attributes `brand_name` and
    `colour` too. Attribute types are guessed and can be changed before the first load fixes them (the typing rule above).
    Text is UTF-8 or UTF-16; anything else is read as Windows-1252, with a note.
  - Batches go one at a time: 50 products first, then up to 500 when the account does not embed them, each request
    under 900,000 bytes. A busy answer (409, 429, 502, 503 or 504) or a network error is retried a few times; a batch refused with
    422 is split to find the bad rows; a `quota_exceeded` refusal stops the import. Cancelling, leaving the screen or
    signing out stops after the request in flight; products already sent stay loaded. Rejected rows can be downloaded
    as CSV.
- **Keys and usage:** the plan's usage and limits; list and revoke keys; create secret keys and public keys with their
  allowed origins. A new key is shown once, with a copy button, and never again. Revoking a key and deleting a rule
  or synonym set ask for confirmation.
- **Searchable attributes** (`/admin/attributes`): the text attributes found in the catalogue, each with its coverage
  and example values, a tick for each one searched, Save and Use defaults. When a ticked attribute needs a rebuild, a
  button starts it and follows it. The import screen notes beside each text attribute whether it will be searched.
- **Not in the console:** account deletion (use `DELETE /v1/account` above), vector profiles, other rebuilds, removing
  products, and Keycloak sign-in (a later item).

The console uses only plain CSS files and the native `<dialog>`, so the web app's Content-Security-Policy
(`style-src 'self'`) stays unchanged. Radix Dialog and Select were not used because they add `<style>` elements at
run time, which that policy blocks.

## Not done yet

These are tracked in [BACKLOG.md](BACKLOG.md).

- Sign-up runs locally only: the web app's `/signup` page with Keycloak as the provider ([KEYCLOAK.md](KEYCLOAK.md)).
  No hosted identity provider is connected. Per-key search limits do not exist.
- With SQLite everything holds on one host only; several hosts need Postgres (above). Moving to Postgres copies the
  SQLite file once (above); there is no way back from Postgres to SQLite.
- A queued rebuild job is not handed to another process: if its process stops or is killed,
  the job is failed as `interrupted` after three lease periods and must be started again. A rolling restart no longer
  fails jobs that other live processes hold.
- No index-size or storage quotas, no usage export or billing.
- MCP tools: no OAuth (the secret key is the credential), no per-key rate limit on tool calls, and no MCP revision
  newer than 2025-11-25.
