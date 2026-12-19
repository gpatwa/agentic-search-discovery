# Control and data planes

One image, three roles, chosen with `DISCOVERY_ROLE`. Self-run and on-premises keep the default, `all`: one process
that does everything, exactly as before. The hosted service ([gtm/HOSTED_PLAN.md](gtm/HOSTED_PLAN.md), section 3,
item 1) runs one `control` process and several `data` processes against one Postgres and one OpenSearch. Search keeps
working while the control plane is down, as with Elastic Cloud Serverless and Amazon OpenSearch Serverless.

| Role | Routes (under `/api/discovery`) | Background work |
|---|---|---|
| `all` (default) | Every route | Rebuilds, stale-job sweep, suggestion mining, rewrite suggestions (when a provider is named) |
| `control` | Accounts and keys, sign-up, merchandising (rules, synonyms, rewrites, preview), product loads, vector profile and rebuilds, usage, analytics and the UBI export, MCP, and the demo routes | Rebuilds, stale-job sweep, suggestion mining, rewrite suggestions (when a provider is named) |
| `data` | `POST /v1/catalog/search` and `POST /v1/catalog/events` only | Config poller, query-log and event writer |

Every role also serves `GET /health` (liveness) and `GET /ready` (readiness). A route outside the process's role
answers 404. The table of routes is `ROUTE_PLANES` in `services/discovery-api/app/planes.py`. A test fails when a route
is missing from it, and a `control` or `data` process refuses to start with one missing, so a new route cannot reach
the data plane unnoticed. Public keys and CORS work on the data plane exactly as in `all`.

**Demo routes and MCP go to the control plane.** The demo routes (`/v1/search`, `/v1/products/search`, `/v1/home`,
`/interactions`, `/feedback`, `/explanations/...`) serve the console's fictional demo catalogue, not shop traffic. MCP
is a secret-key tool surface for a customer's agent that also edits merchandising. The data plane keeps only what a
storefront calls, so it stays small and can be deployed per region.

## Config snapshot

A data process keeps each account's rules, synonym sets and approved rewrites in memory, with the account's config
version. Search reads only this snapshot; it never reads merchandising tables on the request path.

- **Version.** `config_versions` holds one number per account. Every change to rules, synonyms or rewrites bumps it in
  the same database transaction as the change, in SQLite and Postgres. Deleting the account removes the row (version
  back to 0), which counts as a change.
- **Polling.** Every `DISCOVERY_CONFIG_POLL_SECONDS` (default 2) a data process reads the versions of the accounts it
  holds, in one query, and reloads the accounts whose version changed. An account is loaded on its first search. The
  load reads the version and the config in one consistent read.
- **Freshness bound.** While the database is reachable, a change made through the control plane is used by every data
  process within one poll interval plus one reload: about 2 seconds by default (2.05 s at most in the local
  check).
- **Database unreachable.** The data process keeps serving every account it holds from its last snapshot, logs one
  warning, and `/ready` reports `degraded`. A key it has verified before keeps working; the usage counter is skipped
  (search is not refused); finished rebuilds are noticed again when the database is back. An account it has never
  served, or a key it has never verified, gets 503.
- **A database that stops answering** (a network partition, a frozen host) is treated like one that refuses: every
  database call a data process makes for a search, and every poll, is given up after 2 seconds. The first search after
  the database stops answering can take up to that long; later searches make no database call until a poll finds the
  database again.
- **Outage bound.** A snapshot, or a verified key, older than `DISCOVERY_CONFIG_MAX_STALE_SECONDS` (default 86400,
  one day) is not used: that account's searches get 503 until the database is back. Rules with dates still start and
  end on time from a snapshot, since dates are checked at search time.
- **Isolation.** Snapshots are keyed by the account the key belongs to. A data process never serves another account's
  config, and never an empty config in place of one it could not load.

In `all` and `control`, search reads the merchandising tables directly, as before, so a change is used at once. The
same config gives the same search results in every role; tests compare `all` with `data`.

## Readiness

`GET /ready` answers 200 in every role. On a data process it also reports:

```json
{"service": "discovery-api", "role": "data", "status": "degraded", "database": "ok",
 "control_plane": "not_seen", "config_snapshot": {"accounts": 12, "age_seconds": 1.4},
 "writes": {"queued": 0, "dropped": 0, "failed": 0, "written": 230, "rejected": 1}}
```

- `database`: `ok` or `unreachable`.
- `control_plane`: `ok` when a control (or `all`) process has recorded itself in the database within three rebuild
  lease periods (`DISCOVERY_REBUILD_LEASE_SECONDS`, so 3 minutes by default). A control process that stops cleanly
  removes its record, so a stop is seen at the next poll.
- `status`: `degraded` when either is not `ok`. A degraded data process still serves search, so keep it in the load
  balancer.

## Query-log and event writes

On a data process, search-log records and click events are written by one background thread from a bounded queue
(`DISCOVERY_WRITE_QUEUE_SIZE`, default 10000), so the database never slows or fails a search.

- `writes` in `/ready`: `queued` waiting now; `dropped` because the queue was full or the process was stopping;
  `failed` after three attempts; `written`; `rejected` events (unknown query, not in the results, bad timestamp or
  duplicate) found by the writer.
- When the queue is full, the record is dropped and counted. Search answers without a
  `query_id` for a search that was not logged, as when logging fails in `all`.
- One writer keeps the order, so a search's record is written before events for it from the same process.
- Events: the response says `"queued": true`. Actions other than `click`, `add_to_cart` and `purchase`, and events
  without a `query_id`, are rejected at once. Unknown queries, products that were not in the results, bad timestamps
  and duplicates are decided by the writer and are not in the response. When the queue is full, events get 503 with
  `code: events_overloaded` and `Retry-After`.
- An event sent to one data process right after the search on another can arrive before that search is written; it is
  then dropped as an unknown query. Shoppers rarely click that fast, so this is accepted for now.
- On shutdown the queue is written out before the process ends (up to a few seconds).
- Retention (90 days by default) and "no identity is stored" are unchanged: the same code writes the rows.

In `all` and `control`, writes happen during the request, as before.

## Running both roles

`deploy/planes/compose.yaml` runs Postgres, OpenSearch, one control process and two data processes. It is an example
for trying the split locally and is separate from the self-run package in `deploy/self-run`, which stays one process.
The control process must start first, because it creates the tables.

Not here yet (later items of the hosted plan): Redis for rate limits and the version signal, region pinning, a job queue
for rebuilds, and billing.
