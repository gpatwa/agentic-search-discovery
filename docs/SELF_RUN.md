# Self-run install

Run the whole stack on one machine with Docker Compose: OpenSearch, the catalogue API, the web app (welcome page and
sign-up), the embedder (a local embedding model, for hybrid search) and, for verified sign-up, a local Keycloak. One script drives it: `scripts/self_run.sh`. The Compose file is
`deploy/self-run/compose.yaml` (project name `discovery-self-run`), plus `deploy/self-run/compose.hybrid.yaml` for the
embedder. The root `docker-compose.yml` is separate and unchanged.

Search is hybrid by default: keyword (BM25) and vector results fused with weighted RRF, with embeddings from Arctic
Embed 2.0 medium. Hybrid scored well above keyword-only search on every benchmark we ran
([retrieval-benchmarks.md](research/retrieval-benchmarks.md)). The model runs on the CPU in the `embedder` container on
this machine: no text leaves it, no key is needed, and it is an embedding model, not an LLM. On a small machine, set
`SEARCH_MODE=keyword` to run without it (see [Search mode](#search-mode)).

## Requirements

- Docker with Compose v2 (`docker compose version`), and the daemon running.
- RAM for Docker: about 4 GB for keyword-only search, about 5 GB with the embedder (hybrid, the default).
  OpenSearch gets a 512 MB heap by default (`OPENSEARCH_HEAP`), and Keycloak, the API and the embedder need memory on
  top of that. See [Search mode](#search-mode) for the figures.
- Disk: about 7 GB for the images and the model cache with hybrid search, 4 GB keyword-only.
- Network on the first `up`: the images, the embedder's Python packages (CPU-only PyTorch, about 200 MB; the PyTorch wheel alone is 171 MB on arm64) and the
  model weights from Hugging Face (about 1.2 GB, once; later starts run offline from the cache).
- Free ports on `127.0.0.1`: 8280 (web), 8110 (API), 8180 (Keycloak) and 9200 (OpenSearch). Each can be changed in
  `deploy/self-run/.env`.
- `curl` and `python3` on the host, for `smoke` only.
- On Linux, `vm.max_map_count` of at least 262144 for OpenSearch (see Troubleshooting).

## Install in three commands

```bash
git clone <this repository> && cd agentic-search-discovery
scripts/self_run.sh up
scripts/self_run.sh smoke
```

`up` creates `deploy/self-run/.env` from `.env.example` (mode 600, git-ignored), generates the two Keycloak passwords,
checks that the ports are free, builds the API, web and embedder images, pulls OpenSearch and Keycloak on first use,
starts the embedder and waits for its model, waits until every service is healthy and prints the addresses. It never
prints a password. The first start downloads the model, so it takes longer (about 4 minutes on the machine below, image builds included); follow it with
`scripts/self_run.sh logs -f embedder`.

Other commands: `status` (containers and health), `logs [-f] [service]`, `down` (stop; data and the model cache are
kept), `reset` (delete the data; asks first, or pass `--yes`; without a terminal it refuses unless `--yes` is given; the
model cache is kept unless you add `--with-model`).

## Configuration

Edit `deploy/self-run/.env`, then run `scripts/self_run.sh up` again (it rebuilds the web image, which has the ports and
sign-up mode built in).

| Key | Default | Meaning |
| --- | --- | --- |
| `WEB_PORT` | `8280` | Web app: sample storefront at `/`, demo at `/demo`, console at `/admin`, welcome page at `/welcome/`, sign-up at `/signup`, and `/api` proxied to the API |
| `API_PORT` | `8110` | The API, directly (health at `/health`, routes under `/api/discovery`) |
| `KEYCLOAK_PORT` | `8180` | Keycloak (verified sign-up only) |
| `OPENSEARCH_PORT` | `9200` | OpenSearch, bound to `127.0.0.1` with its security plugin off |
| `OPENSEARCH_HEAP` | `512m` | OpenSearch JVM heap (`-Xms` and `-Xmx`) |
| `DISCOVERY_SIGNUP_MODE` | `verified` | `verified`: sign-up needs a sign-in through Keycloak. `open`: no identity check, anyone who can reach the API can create an account; for a quick local try only |
| `DISCOVERY_PUBLIC_IP_RATE_LIMIT` | `60/minute` | Requests per client address with a public (`dpk_`) key (see [Client addresses](#client-addresses)) |
| `DISCOVERY_TRUSTED_PROXIES` | empty | Your own reverse proxy in front of the web app, if any (see [Client addresses](#client-addresses)) |
| `SELF_RUN_NET_PREFIX` | `172.30.28` | First three parts of the stack's Docker network, a `/24`. Change it if `up` says the address pool overlaps |
| `DISCOVERY_FREE_MAX_PRODUCTS` | `0` | Most products a free-plan account may hold; `0` is no limit |
| `DISCOVERY_FREE_MAX_SEARCHES_PER_MONTH` | `0` | Most searches a free-plan account may run per calendar month (UTC); `0` is no limit |
| `DISCOVERY_MCP_ENABLED` | `false` | `true` turns on the MCP tools for your own AI agent at `http://127.0.0.1:8110/api/discovery/v1/mcp` (see [CATALOG_API.md](CATALOG_API.md#mcp-tools)). Agents authenticate with the account's secret key |
| `DISCOVERY_SUGGESTION_MINING_SECONDS` | `86400` | How often the API mines each account's query completions from its own searches, in the background (see [CATALOG_API.md](CATALOG_API.md#autocomplete-and-query-suggestions)); `0` turns the schedule off (the console's "Refresh now" still works). No command or cron is needed |
| `DISCOVERY_REWRITE_PROVIDER` | `none` | Model-proposed rewrites for zero-result searches, scheduled per account (see [CATALOG_API.md](CATALOG_API.md#zero-result-rewrites)). `none` keeps them off. The package has no local chat model; `azure_openai_chat` or `claude_cli` send zero-result search text to that provider, and need `DISCOVERY_NO_MODEL=false`. Even then, each merchant opts in from the console |
| `SEARCH_MODE` | `hybrid` | `hybrid`: keyword plus vector search, with the embedder container. `keyword`: no model and no embedder, lexical search only |
| `EMBEDDER_THREADS` | `2` | CPU threads the embedder uses (hybrid only) |
| `KEYCLOAK_ADMIN_USER` | `admin` | Keycloak admin login |
| `KEYCLOAK_ADMIN_PASSWORD` | generated | Keycloak admin password; left blank, `up` fills it in |
| `KEYCLOAK_TEST_EMAIL` | `dev-user@example.test` | Email (and username) of the test user |
| `KEYCLOAK_TEST_PASSWORD` | generated | The test user's password; left blank, `up` fills it in |

The free-plan limits apply to accounts made through verified sign-up. Accounts made in `open` mode have no owner and
are never limited ([CATALOG_API.md](CATALOG_API.md)). No price is set and there is no billing.

## Search mode

`SEARCH_MODE=hybrid` (the default) adds the `embedder` service from `deploy/self-run/compose.hybrid.yaml`. It runs
`scripts/local_model/server.py`, the same server as `scripts/local_model.sh`, in a CPU-only container:

- The model is Snowflake Arctic Embed 2.0 medium (768 dimensions), pinned to one Hugging Face commit
  (`DEFAULT_REVISION` in `server.py`), so neither its weights nor its code can change under you. The Python packages are
  pinned in `scripts/local_model/requirements.txt`; PyTorch comes from its CPU-only index.
- The weights are not in the image. The first start downloads them (about 1.2 GB) into the `embedder_models` volume.
  Later starts find the pinned revision there and run with Hugging Face offline mode on, so they make no network call.
- The embedder publishes no port. Only containers on the Compose network reach it, and the API names it explicitly
  (`DISCOVERY_LOCAL_EMBEDDING_SERVICE_HOST=embedder`, which the API accepts only in the `local` environment; any other
  host still has to be loopback).
- The API waits for the embedder to be healthy. If the embedder cannot start, `up` stops and says so; switch to
  keyword-only below, or see Troubleshooting.

Measured on an Apple-silicon Mac with Docker Desktop (8 CPUs, 7.7 GB for Docker), 2026-12-16:

| | Keyword-only | Hybrid |
| --- | --- | --- |
| RAM in use, whole stack, verified mode | about 1.6 GB | about 2.2 GB (embedder 0.6 to 0.8 GB) |
| Images on disk | about 3.7 GB (OpenSearch 2.2 GB, Keycloak 0.75 GB, API 0.63 GB, web 0.08 GB) | about 5.6 GB (embedder image 1.85 GB) |
| Model cache volume | none | 1.24 GB |
| First start | a few minutes | about 4 minutes with image builds; 72 s with the images built, of which about 30 s is the model download and load (depends on the connection) |
| Later starts | under a minute | under a minute (43 s measured; the embedder loads the cached model in seconds) |

RAM is `docker stats` after start-up and a smoke run; the keyword-only figure is the hybrid stack without the embedder.
Accounts load faster keyword-only: with hybrid, each product is embedded on the CPU as it is loaded.

**Switch to keyword-only** (for small machines, under about 5 GB for Docker): set `SEARCH_MODE=keyword` in
`deploy/self-run/.env` and run `scripts/self_run.sh up`. The embedder container stops; its model cache stays until
`reset --with-model` or `docker volume rm discovery-self-run_embedder_models`. To switch back, set `SEARCH_MODE=hybrid`
and run `up` again.

An account's index keeps what it was built with. Products loaded keyword-only have no vectors, so after switching to
hybrid the account still searches keyword-only until it is re-indexed (`POST /api/discovery/v1/catalog/reindex`, see
[CATALOG_API.md](CATALOG_API.md)); `GET /api/discovery/v1/account` shows `"search": "hybrid"` or `"lexical"`. After
switching to keyword-only, existing hybrid indexes search keyword-only too.

## Sign up with Keycloak (verified mode)

Open `http://127.0.0.1:8280/signup` (use `127.0.0.1`, not `localhost`), enter an account name and sign in as the test
user: the email is `KEYCLOAK_TEST_EMAIL` and the password is the `KEYCLOAK_TEST_PASSWORD` line in
`deploy/self-run/.env`. The page shows the API key once; copy it then. One sign-in gets one account.

Self-registration is off, because verifying a new address needs a mail server this package does not have. To add
another person, open the Keycloak admin console at `http://127.0.0.1:8180/admin` (user `KEYCLOAK_ADMIN_USER`, password
`KEYCLOAK_ADMIN_PASSWORD` from `.env`), choose realm `discovery`, then Users, Add user: set the email, turn on "Email
verified" and set a password under Credentials. The API requires the email to be verified.

The test user's password is set again from `.env` every time `up` runs.

## Open mode

Set `DISCOVERY_SIGNUP_MODE=open` in `deploy/self-run/.env` and run `up`. Keycloak is not started. The sign-up page asks
for an account name only; anyone who can reach the API can create accounts. Sign-up is limited per client address
(5 per hour by default). `smoke` can then create its own account.

## The API key

The key is shown once, in the sign-up response, and the service stores only a hash. If you lose it, create a new one
(`POST /api/discovery/v1/account/keys` with a working key), or sign up again in open mode. Use the key from your server,
never from a browser. For the routes, see [QUICKSTART.md](QUICKSTART.md) and [CATALOG_API.md](CATALOG_API.md).

## Smoke test

`scripts/self_run.sh smoke` prints PASS, FAIL or SKIP for each check and exits non-zero on a FAIL. It never prints a
key. It checks the API health, then (with a key) loads three sample products, searches, sends a click event and reads
`/v1/usage`, then checks that the web app serves `/welcome/` and `/signup` with a Content-Security-Policy header and
reaches the API through `/api`. With `SEARCH_MODE=hybrid` it also requires evidence that the model is in use: the load
reports the products were embedded, and the search response reports `"retrieval": "hybrid"`.

- Open mode: the script creates an account itself. It uses a new account each run, so more than five runs in an hour
  hit the sign-up rate limit.
- Verified mode: the script cannot sign in for you, so the data checks are skipped. Sign up in the browser, then run
  `SMOKE_API_KEY=<key> scripts/self_run.sh smoke`. `SMOKE_API_KEY` also works in open mode.

## Sample storefront

A small shop at `http://127.0.0.1:8280/` over a synthetic catalogue: 153 made-up home goods with made-up brands
(`deploy/self-run/sample-catalog.json`, written by `scripts/generate_storefront_catalog.py`).

```bash
scripts/self_run.sh up
scripts/self_run.sh seed                               # open mode: makes an account itself
SEED_API_KEY=<secret key> scripts/self_run.sh seed     # verified mode: use the key from the sign-up page
```

`seed` loads the catalogue into the account, creates a public key allowed only from `http://127.0.0.1:<WEB_PORT>` and
`http://localhost:<WEB_PORT>`, and writes it to `deploy/self-run/storefront/config.json` (git-ignored, mounted
read-only into the web container). The page reads that file when it opens. No key is printed, and the secret key is
never written to disk. If the stack was started before the storefront existed, run `up` again first.

The page shows type-ahead, search results, filters with counts (category, brand, colour, material, room, price) and
pages, and sends a click event when a result is opened. It cannot list the whole catalogue (search needs a query), so
it starts with suggested searches. A search counts every match and pages through the first 1,000.

Running `seed` again replaces the products by `product_id` and writes a new public key. The older public keys keep
working until you revoke them in the console (`/admin`, Keys). In open mode without `SEED_API_KEY`, each run makes a new
account (sign-up allows 5 per hour). To reset, `scripts/self_run.sh reset` deletes the data and the config file; then
run `up` and `seed` again. To only turn the storefront off, delete the config file.

To load your own products for a trial, open the console at `http://127.0.0.1:<WEB_PORT>/admin/import` and choose a CSV
or JSON file ([CATALOG_API.md](CATALOG_API.md#admin-console)); for regular updates, use the API.

## Client addresses

Sign-up and public-key requests are limited per client address. The web app passes on the address it sees, and the API
believes it only from the web container, which has a fixed address on the stack's network. An `X-Forwarded-For` header
sent by anyone else is ignored.

On one machine there is one client address, so its browsers share the limits: Docker shows them all as the network's
gateway (`172.30.28.1`). With your own reverse proxy in front of the web app, shoppers arrive through that same gateway.
To count each by their own address:

1. Make the proxy set `X-Forwarded-For` to the address it sees.
2. Set `DISCOVERY_TRUSTED_PROXIES` to the address the web container sees for the proxy: `172.30.28.1` for one on this
   machine (`scripts/self_run.sh logs discovery-web` shows it at the start of each line). Run `up` again.

Trusting the gateway also trusts every program on this machine that calls `API_PORT`, so do not route the proxy to that
port. Never set `*`: any client could then choose its own address and avoid the limits.

## Upgrade

```bash
git pull
scripts/self_run.sh up
```

`up` rebuilds the API and web images. The data lives in Docker volumes and survives.

## Backup and restore

Data is in three named volumes: `discovery-self-run_opensearch_data` (the product indexes),
`discovery-self-run_accounts_data` (the SQLite file `/data/accounts.db`: accounts, key hashes, merchandising rules,
the search log, rebuild jobs) and `discovery-self-run_keycloak_data` (verified mode: the realm and users).

Accounts database, using the API image (no other image is pulled). The copy goes through SQLite's backup call, so it is
consistent while the API runs:

```bash
docker run --rm --entrypoint python -v discovery-self-run_accounts_data:/data discovery-self-run-discovery-api \
  -c "import sqlite3, sys; s = sqlite3.connect('/data/accounts.db'); d = sqlite3.connect('/tmp/b.db'); s.backup(d); d.close(); sys.stdout.buffer.write(open('/tmp/b.db', 'rb').read())" \
  > accounts-backup.db
```

To restore, stop the stack (`scripts/self_run.sh down`), then:

```bash
docker run --rm -i --entrypoint python -v discovery-self-run_accounts_data:/data discovery-self-run-discovery-api \
  -c "import sys; open('/data/accounts.db', 'wb').write(sys.stdin.buffer.read())" < accounts-backup.db
```

and start it again. OpenSearch snapshots are out of scope here. The recovery path for the product index is to load the
catalogue again from your own source, or to run an index rebuild from the API (see CATALOG_API.md). Copying the
OpenSearch volume with the stack stopped is possible but is not tested here.

## Use Postgres instead of SQLite

The package does not include Postgres. To use one you run, set this in `deploy/self-run/.env` and run `up`:

```bash
DISCOVERY_DATABASE_URL=postgresql://discovery:PASSWORD@db.example.com/discovery
```

Percent-encode special characters in the password. The address must be reachable from inside the API container (a
server on this machine is `host.docker.internal` with Docker Desktop, not `127.0.0.1`). The Postgres database must exist
and be empty; the API creates its schema and tables when it starts.

That is the whole switch. The package keeps `DISCOVERY_ACCOUNTS_DB=/data/accounts.db` set, so on that first start the API
copies the SQLite file's accounts, keys, rules and logs into Postgres, once, then serves from Postgres. Its log says
`copied the SQLite file /data/accounts.db into Postgres schema discovery: N rows in T tables`. If the copy fails, nothing
is written and the API does not start (`scripts/self_run.sh logs discovery-api` says why), so it never serves an empty
Postgres in place of your accounts. If Postgres already holds data, the API copies nothing, logs a warning and serves
what is there. Product indexes are in OpenSearch and need no copy.

The SQLite file is opened read-only and stays in the `accounts_data` volume, unchanged. Later starts see that the copy
was made and never repeat it. To go back, clear the line and run `up`: the API serves the SQLite file as it was before
the switch (changes made while on Postgres are not in it). To check first without writing anything, run the copy
command with `--dry-run` (it prints a count per table and never the URL):

```bash
docker run --rm --entrypoint python -v discovery-self-run_accounts_data:/data:ro discovery-self-run-discovery-api \
  -m app.accounts.copy_to_postgres --sqlite /data/accounts.db --dry-run --postgres-url 'postgresql://discovery:PASSWORD@db.example.com/discovery'
```

Back up with `pg_dump --schema=discovery` in place of the SQLite commands above. More settings, TLS and several hosts:
[CATALOG_API.md](CATALOG_API.md#postgres-for-several-hosts).

## How much traffic it takes

Measured 2027-01-02 on a 4-core Linux machine running everything, the load generator included, with 43,000 products and
the default settings. Each simulated shopper sends its next request as soon as the last is answered: 30% type-ahead,
the rest searches with six filter counts, some filtered, misspelled or on page 2.

| | Keyword search | Hybrid search |
|---|---|---|
| One search at a time, typical wait | 32 ms | 75 ms |
| 8 at once: requests a second | about 83 | about 40 |
| 8 at once: typical and slow (95%) wait | 110 and 170 ms | 250 and 400 ms |
| 64 at once: requests a second | about 79 | about 41 |
| 64 at once: typical wait | 0.8 s | 1.5 s |

- A real shopper pauses. At one request every ten seconds each, 40 requests a second is about 400 shoppers at once;
  leave at least half of it spare for busy moments.
- No request failed at any level. Past the limit, searches wait longer.
- **What runs out first.** With keyword search, the API: one process uses one core. With hybrid search, the whole
  machine: OpenSearch takes about 1.7 cores, the embedder 1 and the API 0.8. More cores help hybrid search most.
- **The hybrid figures are on the high side.** This test ran a smaller (int8) build of the same embedding model, not the
  packaged container, which is likely slower per search.
- Not measured: larger catalogues, loading products during searches, several accounts, Postgres.

Measure your own machine and products with a test account's secret key:

```bash
DISCOVERY_API_KEY=dsk_... python3 scripts/load_test.py --queries queries.txt --facets category brand price
```

## One process or two roles

The package runs one API process with `DISCOVERY_ROLE=all` (the default), which serves every route. The same image can
also run as a `control` process (accounts, keys, merchandising, product loads, analytics) and several `data` processes
(search and events only, which keep searching while the control process or the database is down). That setup needs
Postgres; an example is in `deploy/planes/compose.yaml`, separate from this package. See [PLANES.md](PLANES.md).

## Limits today

- One host and one API process, as packaged. The API itself can run on several hosts with Postgres (above), but this
  package does not set that up.
- The API runs with the `local` environment settings, over plain http. Staging and production settings need https and
  authentication, which this package does not provide.
- Every port is bound to `127.0.0.1`. A team can reach it only through a reverse proxy with TLS, which is not part of
  this package and not set up.
- Keycloak runs in `start-dev` mode with its embedded database, which is not a production setup.
- No hosted model provider. Hybrid search uses the bundled embedder on the CPU; keyword-only uses no model at all.
- No price is set. The free-plan limits are enforced by the API when they are above zero.

## Troubleshooting

- **A port is in use.** `up` stops and names the variable (for example `WEB_PORT`); set a free port in
  `deploy/self-run/.env` and run `up` again.
- **OpenSearch exits at start-up on Linux.** Run `sudo sysctl -w vm.max_map_count=262144` (add it to `/etc/sysctl.conf` to
  keep it), then `up`.
- **Keycloak is not ready.** The first start imports the realm and can take a minute or two. Check
  `scripts/self_run.sh status` and the logs.
- **Sign-in fails with an issuer or redirect error.** Use `http://127.0.0.1:<port>/signup`, never `localhost`: the token's
  issuer and the redirect address are built from `127.0.0.1`. After changing a port, run `up` again so the web image is
  rebuilt and Keycloak gets the new address; if the realm was already imported under another port, `reset` first, or
  fix the client's redirect URI in the Keycloak admin console.
- **The embedder does not become healthy.** Run `scripts/self_run.sh logs embedder`. On the first start it needs to
  reach `huggingface.co` to download the model; behind a proxy or offline, use `SEARCH_MODE=keyword`. If it is killed
  for memory (exit code 137), give Docker more memory or switch to keyword-only.
- **Search says `"retrieval": "lexical"` with hybrid on.** The account's index was built without vectors (for example
  before switching to hybrid). Re-index it (see Search mode).
- **The key is lost.** Create a new key (see The API key).
- **Logs.** `docker compose -f deploy/self-run/compose.yaml logs -f <service>`, with the service one of `opensearch`,
  `discovery-api`, `discovery-web`, `embedder`, `keycloak`, `keycloak-init`. Add `--profile verified` for the Keycloak
  services and `-f deploy/self-run/compose.hybrid.yaml` for the embedder, or use `scripts/self_run.sh logs -f <service>`,
  which adds both.
