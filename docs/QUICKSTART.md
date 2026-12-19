# Quickstart: the catalogue API in five minutes

A local run of the [self-serve catalogue API](CATALOG_API.md) with `curl`: create an account, load three products,
search them, record a click and read the analytics. Everything stays on your machine. No model is used: search is
keyword-only until you configure an embeddings model (see Next).

You need Docker, Python 3.11 or later, `curl`, and the API's packages
(`pip install -r services/discovery-api/requirements.txt`). Run the commands from the repository root.

Prefer one command for the whole stack, with the web sign-up page? See [SELF_RUN.md](SELF_RUN.md).

## 1. Start OpenSearch

```bash
docker run -d --name discovery-opensearch -p 127.0.0.1:9200:9200 -e discovery.type=single-node \
  -e DISABLE_SECURITY_PLUGIN=true -e DISABLE_INSTALL_DEMO_CONFIG=true opensearchproject/opensearch:3.10.1
until curl -s http://127.0.0.1:9200 >/dev/null; do sleep 2; done; echo "OpenSearch is up"
```

The security plugin is off and the port is bound to `127.0.0.1`: fine for a laptop, not for anything shared.

## 2. Run the API

In a second terminal, from the repository root:

```bash
cd services/discovery-api
export DISCOVERY_ACCOUNTS_DB="$PWD/.quickstart-accounts.db"
export DISCOVERY_SEARCH_BACKEND=opensearch
export DISCOVERY_OPENSEARCH_URL=http://127.0.0.1:9200
export DISCOVERY_SIGNUP_MODE=open
PYTHONPATH=. python3 -m uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8110
```

`DISCOVERY_SIGNUP_MODE=open` lets anyone who can reach the API create an account. Use it only locally.

To keep the data in Postgres instead of the SQLite file, set `DISCOVERY_DATABASE_URL=postgresql://...` in place of
`DISCOVERY_ACCOUNTS_DB` (or next to it, to have the API copy the file's accounts into an empty Postgres on its first
start). Nothing else changes. See [CATALOG_API.md](CATALOG_API.md#postgres-for-several-hosts).

## 3. Create an account and key

Back in the first terminal:

```bash
API=http://127.0.0.1:8110/api/discovery
KEY=$(curl -s -X POST "$API/v1/accounts" -H 'Content-Type: application/json' -d '{"name": "Quickstart shop"}' \
  | python3 -c 'import json, sys; print(json.load(sys.stdin)["api_key"])')
curl -s "$API/v1/account" -H "X-API-Key: $KEY"; echo
```

The key is shown only once, in the sign-up response; the command keeps it in `$KEY` without printing it. The second
call confirms the key works.

## 4. Load three products

Each product needs `product_id`, `title` and `locale`; `brand`, `description` and `attributes` are optional.

```bash
curl -s -X PUT "$API/v1/catalog/products" -H "X-API-Key: $KEY" -H 'Content-Type: application/json' -d '{"products": [
  {"product_id": "SKU-1", "locale": "us", "title": "Grey three-seat sofa", "brand": "Acme",
   "attributes": {"category": "Sofas", "price": 499.0}},
  {"product_id": "SKU-2", "locale": "us", "title": "Blue velvet loveseat", "brand": "Acme",
   "attributes": {"category": "Sofas", "price": 349.0}},
  {"product_id": "SKU-3", "locale": "us", "title": "Oak coffee table", "brand": "Zed",
   "attributes": {"category": "Tables", "price": 189.0}}
]}'; echo
```

## 5. Search

```bash
curl -s -X POST "$API/v1/catalog/search" -H "X-API-Key: $KEY" -H 'Content-Type: application/json' \
  -d '{"query": "sofa", "locale": "us", "facets": ["category"]}' | tee search.json; echo
QUERY_ID=$(python3 -c 'import json; print(json.load(open("search.json"))["query_id"])')
echo "$QUERY_ID"
```

The response lists the matching products, the `category` facet counts and a `query_id`, which later events refer to.
Only the sofa comes back: keyword search does not know that a loveseat is a sofa. A synonym set or hybrid search (see
Next) closes that gap.

## 6. Send a click

```bash
curl -s -X POST "$API/v1/catalog/events" -H "X-API-Key: $KEY" -H 'Content-Type: application/json' -d '{"events": [{
  "action_name": "click", "timestamp": "'"$(date -u +%Y-%m-%dT%H:%M:%SZ)"'", "query_id": "'"$QUERY_ID"'",
  "event_attributes": {"object": {"object_id": "SKU-1"}}}]}'; echo
```

Expect `{"accepted":1,"duplicates":0,"rejected":[]}`. Events use the OpenSearch User Behavior Insights (UBI) 1.3.0
shape; send them from your server, never from a browser with the account key.

## 7. Read the analytics

```bash
curl -s "$API/v1/analytics/summary?days=7" -H "X-API-Key: $KEY"; echo
```

The summary shows one search, one clicked search, a click-through rate of 1.0 and the latency.

## Clean up

Stop the API with Ctrl+C, then:

```bash
docker rm -f discovery-opensearch
rm -f services/discovery-api/.quickstart-accounts.db search.json
unset KEY QUERY_ID
```

## Next

- **Hybrid search with the local model.** `scripts/local_model.sh` installs and serves Arctic Embed 2.0 medium on
  `127.0.0.1:11435` (a download of about 1.2 GB). Start the API with `eval "$(scripts/local_model.sh env)"` and the
  catalogue search blends keyword and vector results. See [Hybrid search](CATALOG_API.md#hybrid-search) and the
  [README](../README.md#run-with-the-local-model-hybrid-search).
- **Merchandising.** Pin, boost, bury and hide products, add synonym sets and preview the effect:
  [Merchandising](CATALOG_API.md#merchandising) and [Zero-result rewrites](CATALOG_API.md#zero-result-rewrites).
- **Verified sign-up.** Before anyone else can reach the API, set `DISCOVERY_SIGNUP_MODE=verified` and the
  `DISCOVERY_SIGNUP_OIDC_*` settings so sign-up needs a token from your identity provider:
  [Sign-up protection](CATALOG_API.md#sign-up-protection).
