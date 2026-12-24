#!/usr/bin/env bash
# One-command self-run install: OpenSearch, the API, the web app, the embedder (hybrid search) and (verified sign-up)
# Keycloak, with Docker Compose.
#   scripts/self_run.sh up|down|status|smoke|seed|reset [--yes] [--with-model]
# `seed` loads the synthetic sample catalogue and writes the public key the storefront at / uses.
# Settings live in deploy/self-run/.env (created from .env.example on the first `up`, with generated passwords).
# See docs/SELF_RUN.md. Local use only: http, ports bound to 127.0.0.1.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"
DIR="$ROOT/deploy/self-run"
COMPOSE_FILE="$DIR/compose.yaml"
HYBRID_FILE="$DIR/compose.hybrid.yaml"
ENV_FILE="$DIR/.env"
ENV_EXAMPLE="$DIR/.env.example"
PROJECT="discovery-self-run"
STOREFRONT_DIR="$DIR/storefront" # mounted read-only into the web container
SAMPLE_CATALOG="$DIR/sample-catalog.json"

die() { echo "error: $*" >&2; exit 1; }

# env_get KEY DEFAULT: the last KEY=value in .env, else DEFAULT (also when the value is blank).
env_get() {
  local v=""
  if [ -f "$ENV_FILE" ]; then
    v="$(grep -E "^$1=" "$ENV_FILE" | tail -n 1 | cut -d= -f2- || true)"
  fi
  if [ -n "$v" ]; then printf '%s' "$v"; else printf '%s' "$2"; fi
}

# dc [args]: docker compose for this package. Keycloak's profile is on unless sign-up is open, and the embedder overlay
# is on unless search is keyword-only (down, status and reset always include both, so nothing is left behind after a
# mode change).
dc() {
  local files=(-f "$COMPOSE_FILE")
  [ "${HYBRID-1}" != "1" ] || files+=(-f "$HYBRID_FILE")
  COMPOSE_PROFILES="${PROFILES-verified}" docker compose "${files[@]}" --env-file "$ENV_FILE" "$@"
}

need_docker() {
  command -v docker >/dev/null 2>&1 || die "docker is not installed or not on PATH."
  docker compose version >/dev/null 2>&1 || die "Docker Compose v2 is required ('docker compose version' failed)."
  docker info >/dev/null 2>&1 || die "the Docker daemon is not running."
}

need_env() { [ -f "$ENV_FILE" ] || die "deploy/self-run/.env does not exist yet; run '$0 up' first."; }

genpw() {
  local pw
  # head closes the pipe early and tr gets SIGPIPE; under pipefail that would abort, so ignore the status.
  pw="$(LC_ALL=C tr -dc 'A-Za-z0-9' </dev/urandom | head -c 24 || true)"
  [ "${#pw}" -eq 24 ] || die "could not generate a password."
  printf '%s' "$pw"
}

# set_blank KEY: if KEY= is blank (or missing) in .env, fill it with a generated password. Never prints the value.
set_blank() {
  local key="$1" current tmp line pw
  current="$(grep -E "^$key=" "$ENV_FILE" | tail -n 1 | cut -d= -f2- || true)"
  [ -z "$current" ] || return 0
  pw="$(genpw)"
  tmp="$(mktemp "$DIR/.env.XXXXXX")"
  chmod 600 "$tmp"
  if grep -qE "^$key=" "$ENV_FILE"; then
    while IFS= read -r line || [ -n "$line" ]; do
      case "$line" in
        "$key="*) printf '%s=%s\n' "$key" "$pw" ;;
        *) printf '%s\n' "$line" ;;
      esac
    done <"$ENV_FILE" >"$tmp"
  else
    { cat "$ENV_FILE"; printf '%s=%s\n' "$key" "$pw"; } >"$tmp"
  fi
  mv "$tmp" "$ENV_FILE"
  chmod 600 "$ENV_FILE"
}

# port_check VAR: fail when the port in VAR is taken by something other than this package's own containers.
port_check() {
  local var="$1" default="$2" port
  port="$(env_get "$var" "$default")"
  if lsof -nP -iTCP:"$port" -sTCP:LISTEN >/dev/null 2>&1; then
    if docker ps --filter "label=com.docker.compose.project=$PROJECT" --format '{{.Ports}}' | grep -q ":${port}->"; then
      return 0
    fi
    die "port $port is in use. Set $var to a free port in deploy/self-run/.env."
  fi
}

mode() {
  local m
  m="$(env_get DISCOVERY_SIGNUP_MODE verified | tr 'A-Z' 'a-z')"
  case "$m" in
    verified|open) printf '%s' "$m" ;;
    *) die "DISCOVERY_SIGNUP_MODE must be 'verified' or 'open' in deploy/self-run/.env (got '$m')." ;;
  esac
}

# search_mode: hybrid (default; keyword plus vector, with the embedder) or keyword (no model).
search_mode() {
  local m
  m="$(env_get SEARCH_MODE hybrid | tr 'A-Z' 'a-z')"
  case "$m" in
    hybrid|keyword) printf '%s' "$m" ;;
    *) die "SEARCH_MODE must be 'hybrid' or 'keyword' in deploy/self-run/.env (got '$m')." ;;
  esac
}

cid() { dc ps -a -q "$1" 2>/dev/null | head -n 1; }

# wait_healthy SERVICE SECONDS
wait_healthy() {
  local svc="$1" limit="$2" waited=0 id state
  printf 'Waiting for %s' "$svc"
  while [ "$waited" -lt "$limit" ]; do
    id="$(cid "$svc")"
    if [ -n "$id" ]; then
      state="$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$id" 2>/dev/null || true)"
      case "$state" in
        healthy) echo " ok"; return 0 ;;
        exited|dead) echo " failed"; die "$svc stopped; see: $0 logs $svc" ;;
      esac
    fi
    printf '.'; sleep 3; waited=$((waited + 3))
  done
  echo " timed out"
  die "$svc did not become healthy in ${limit}s; see: $0 logs $svc"
}

wait_init() {
  local limit=300 waited=0 id state
  printf 'Waiting for keycloak-init'
  while [ "$waited" -lt "$limit" ]; do
    id="$(cid keycloak-init)"
    if [ -n "$id" ]; then
      state="$(docker inspect -f '{{.State.Status}} {{.State.ExitCode}}' "$id" 2>/dev/null || true)"
      case "$state" in
        "exited 0") echo " ok"; return 0 ;;
        exited*) echo " failed"; die "keycloak-init failed; see: docker compose -f deploy/self-run/compose.yaml logs keycloak-init" ;;
      esac
    fi
    printf '.'; sleep 3; waited=$((waited + 3))
  done
  echo " timed out"
  die "keycloak-init did not finish in ${limit}s."
}

cmd_up() {
  need_docker
  [ -f "$COMPOSE_FILE" ] || die "missing $COMPOSE_FILE"
  if [ ! -f "$ENV_FILE" ]; then
    cp "$ENV_EXAMPLE" "$ENV_FILE"
    chmod 600 "$ENV_FILE"
    echo "Created deploy/self-run/.env from .env.example."
  fi
  # The passwords are generated once and kept; the compose file requires them even in open mode.
  set_blank KEYCLOAK_ADMIN_PASSWORD
  set_blank KEYCLOAK_TEST_PASSWORD
  local m sm; m="$(mode)"; sm="$(search_mode)"
  port_check WEB_PORT 8280
  port_check API_PORT 8110
  port_check OPENSEARCH_PORT 9200
  [ "$m" = "open" ] || port_check KEYCLOAK_PORT 8180
  if [ "$m" = "open" ]; then PROFILES=""; else PROFILES="verified"; fi
  if [ "$sm" = "hybrid" ]; then HYBRID=1; else HYBRID=0; fi
  export PROFILES HYBRID
  if [ "$sm" = "hybrid" ]; then
    echo "Starting (sign-up mode: $m, search: hybrid). The first run builds three images (the embedder installs CPU-only"
    echo "PyTorch) and pulls OpenSearch${PROFILES:+ and Keycloak}; the embedder then downloads its model (about 1.2 GB)"
    echo "once. Later starts reuse the cache. For keyword-only search on a small machine, set SEARCH_MODE=keyword."
  else
    echo "Starting (sign-up mode: $m, search: keyword-only). The first run builds two images and pulls OpenSearch${PROFILES:+ and Keycloak}; this takes a few minutes."
  fi
  # Made here, as this user: if Docker creates the bind-mounted directory, `seed` cannot write into it on Linux.
  mkdir -p "$STOREFRONT_DIR"
  chmod 755 "$STOREFRONT_DIR"
  # Build every image once, then start without building, so no image is rebuilt (or container recreated) mid-start.
  dc build
  if [ "$sm" = "hybrid" ]; then
    # The embedder first, so its model download is visible here; the API waits for it to be healthy.
    dc up -d --no-build embedder
    printf '(model download and load: %s logs -f embedder)\n' "$0"
    wait_healthy embedder 1800
  fi
  dc up -d --no-build --remove-orphans
  wait_healthy opensearch 300
  wait_healthy discovery-api 300
  wait_healthy discovery-web 120
  if [ "$m" = "verified" ]; then
    wait_healthy keycloak 300
    wait_init
  fi
  local web api kc
  web="$(env_get WEB_PORT 8280)"; api="$(env_get API_PORT 8110)"; kc="$(env_get KEYCLOAK_PORT 8180)"
  echo
  echo "Ready (search: $sm)."
  echo "  Welcome page: http://127.0.0.1:$web/welcome/"
  echo "  Sign up:      http://127.0.0.1:$web/signup"
  echo "  API:          http://127.0.0.1:$api/health"
  if [ "$m" = "verified" ]; then
    echo "  Test user:    $(env_get KEYCLOAK_TEST_EMAIL dev-user@example.test)  (password: KEYCLOAK_TEST_PASSWORD in deploy/self-run/.env)"
    echo "  Keycloak:     http://127.0.0.1:$kc/admin  (user $(env_get KEYCLOAK_ADMIN_USER admin), password: KEYCLOAK_ADMIN_PASSWORD in the same file)"
  else
    echo "  Open sign-up: anyone who can reach the API can create an account. Local use only."
  fi
  echo "Next: $0 smoke, then $0 seed for the sample storefront at http://127.0.0.1:$web/"
}

cmd_down() {
  need_docker
  need_env
  dc down
  echo "Stopped. Data volumes and the model cache are kept; '$0 reset' deletes the data."
}

cmd_status() {
  need_docker
  need_env
  dc ps -a
  echo
  local svc id state
  for svc in opensearch embedder discovery-api discovery-web keycloak keycloak-init; do
    id="$(cid "$svc")"
    if [ -z "$id" ]; then printf '%-15s %s\n' "$svc" "not created"; continue; fi
    state="$(docker inspect -f '{{.State.Status}}{{if .State.Health}} / {{.State.Health.Status}}{{end}}' "$id" 2>/dev/null || echo unknown)"
    printf '%-15s %s\n' "$svc" "$state"
  done
}

cmd_reset() {
  need_docker
  need_env
  local yes=0 model=0 a
  for a in "$@"; do
    case "$a" in
      --yes|-y) yes=1 ;;
      --with-model) model=1 ;;
      *) die "unknown option '$a' (use --yes, --with-model)." ;;
    esac
  done
  if [ "$yes" -ne 1 ]; then
    [ -t 0 ] || die "refusing to delete data without a terminal; pass --yes to confirm."
    local answer=""
    printf 'Delete all self-run data volumes (OpenSearch index, accounts database, Keycloak realm%s)? [y/N] ' \
      "$([ "$model" -eq 1 ] && echo ', model cache')"
    read -r answer || answer=""
    case "$answer" in y|Y) ;; *) echo "Cancelled."; return 0 ;; esac
  fi
  dc down --remove-orphans
  # Named volumes, not `down -v`, so the model cache (a 1.2 GB download) survives unless --with-model is given.
  local vol vols=(opensearch_data accounts_data keycloak_data)
  [ "$model" -eq 0 ] || vols+=(embedder_models)
  for vol in "${vols[@]}"; do
    docker volume rm "${PROJECT}_$vol" >/dev/null 2>&1 || true
  done
  rm -f "$STOREFRONT_DIR/config.json" # its key went with the accounts database
  if [ "$model" -eq 1 ]; then echo "Removed the containers, the data volumes and the model cache."
  else echo "Removed the containers and the data volumes. The model cache is kept ('reset --with-model' removes it)."; fi
}

# ---- smoke ----------------------------------------------------------------------------------------------------------

FAILS=0
pass() { echo "PASS  $*"; }
fail() { echo "FAIL  $*"; FAILS=$((FAILS + 1)); }
skip() { echo "SKIP  $*"; }

KEY=""
HTTP_CODE=""
HTTP_BODY=""

# call METHOD URL [JSON_BODY]: sets HTTP_CODE and HTTP_BODY. The key (when set) goes to curl on stdin as a config
# line, so it never appears in the process arguments or the output.
call() {
  local method="$1" url="$2" body="${3-}" out
  local args=(-sS --max-time 60 -X "$method" -w '\n%{http_code}' -K -)
  [ -z "$body" ] || args+=(-H 'Content-Type: application/json' --data-binary "$body")
  if [ -n "$KEY" ]; then
    out="$(printf 'header = "X-API-Key: %s"\n' "$KEY" | curl "${args[@]}" "$url" 2>/dev/null)" || out=$'\n000'
  else
    out="$(printf '' | curl "${args[@]}" "$url" 2>/dev/null)" || out=$'\n000'
  fi
  HTTP_CODE="${out##*$'\n'}"
  HTTP_BODY="${out%$'\n'*}"
}

# jget EXPR: evaluate a Python expression on the parsed JSON in HTTP_BODY (as d); prints the result or nothing.
jget() {
  printf '%s' "$HTTP_BODY" | python3 -c 'import json, sys
try:
    d = json.load(sys.stdin)
    print(eval(sys.argv[1]))
except Exception:
    pass' "$1"
}

cmd_smoke() {
  need_env
  command -v curl >/dev/null 2>&1 || die "curl is required."
  command -v python3 >/dev/null 2>&1 || die "python3 is required."
  local m sm web_port api_port api web
  m="$(mode)"; sm="$(search_mode)"; web_port="$(env_get WEB_PORT 8280)"; api_port="$(env_get API_PORT 8110)"
  api="http://127.0.0.1:$api_port"; web="http://127.0.0.1:$web_port"
  local base="$api/api/discovery"

  # 1. API health
  call GET "$api/health"
  if [ "$HTTP_CODE" = "200" ]; then pass "API /health on port $api_port"; else fail "API /health on port $api_port (HTTP $HTTP_CODE); is it running? Try: $0 up"; fi

  # 2. A key
  local have_key=0
  if [ -n "${SMOKE_API_KEY:-}" ]; then
    KEY="$SMOKE_API_KEY"; have_key=1; pass "using the key from SMOKE_API_KEY"
  elif [ "$m" = "open" ]; then
    call POST "$base/v1/accounts" "{\"name\": \"smoke-$(date -u +%Y%m%d%H%M%S)\"}"
    if [ "$HTTP_CODE" = "201" ]; then
      KEY="$(jget 'd["api_key"]')"
      if [ -n "$KEY" ]; then have_key=1; pass "created an account through the API (open sign-up)"; else fail "sign-up answered 201 without a key"; fi
    elif [ "$HTTP_CODE" = "429" ]; then
      fail "sign-up is rate limited (5 per hour per address by default); wait, or export SMOKE_API_KEY from an existing account"
    else
      fail "sign-up answered HTTP $HTTP_CODE"
    fi
  else
    skip "account, load, search, events and usage: sign-up is verified, so the script cannot sign in for you. Open http://127.0.0.1:$web_port/signup, sign in, then run: SMOKE_API_KEY=<the key shown once> $0 smoke"
  fi

  # 3. Load, search, event, usage
  if [ "$have_key" -eq 1 ]; then
    local products='{"products": [
      {"product_id": "SMOKE-1", "locale": "us", "title": "Grey three-seat sofa", "brand": "Acme", "attributes": {"category": "Sofas", "price": 499.0}},
      {"product_id": "SMOKE-2", "locale": "us", "title": "Blue velvet sofa", "brand": "Acme", "attributes": {"category": "Sofas", "price": 349.0}},
      {"product_id": "SMOKE-3", "locale": "us", "title": "Oak coffee table", "brand": "Zed", "attributes": {"category": "Tables", "price": 189.0}}]}'
    call GET "$base/v1/usage"
    local s0=0 e0=0
    if [ "$HTTP_CODE" = "200" ]; then s0="$(jget 'd["searches"]')"; e0="$(jget 'd["events"]')"; fi
    case "$s0" in ''|*[!0-9]*) s0=0 ;; esac
    case "$e0" in ''|*[!0-9]*) e0=0 ;; esac

    call PUT "$base/v1/catalog/products" "$products"
    if [ "$HTTP_CODE" = "200" ]; then
      if [ "$sm" = "hybrid" ]; then
        if [ "$(jget 'd["vectors"]')" = "True" ]; then pass "loaded 3 sample products, embedded by the model for hybrid search"
        else fail "loaded 3 sample products without vectors; the account's index was made without them (reindex it, or check the embedder)"; fi
      else
        pass "loaded 3 sample products"
      fi
    else
      fail "product load answered HTTP $HTTP_CODE: $(jget 'd.get("detail")')"
    fi

    local qid=""
    call POST "$base/v1/catalog/search" '{"query": "sofa", "locale": "us"}'
    if [ "$HTTP_CODE" = "200" ]; then
      local total retrieval; total="$(jget 'd["total_matches"]')"; qid="$(jget 'd.get("query_id") or ""')"
      retrieval="$(jget 'd.get("retrieval")')"
      if [ "${total:-0}" -ge 1 ] 2>/dev/null; then pass "search for 'sofa' found $total product(s)"; else fail "search for 'sofa' found nothing (index may still be refreshing; run smoke again)"; fi
      if [ "$sm" = "hybrid" ]; then
        if [ "$retrieval" = "hybrid" ]; then pass "search retrieval is hybrid (keyword plus vector)"
        else fail "search retrieval is '$retrieval', expected hybrid (SEARCH_MODE=hybrid)"; fi
      else
        pass "search retrieval is '$retrieval' (SEARCH_MODE=keyword)"
      fi
    else
      fail "search answered HTTP $HTTP_CODE: $(jget 'd.get("detail")')"
    fi

    if [ -n "$qid" ]; then
      call POST "$base/v1/catalog/events" "{\"events\": [{\"action_name\": \"click\", \"timestamp\": \"$(date -u +%Y-%m-%dT%H:%M:%SZ)\", \"query_id\": \"$qid\", \"event_attributes\": {\"object\": {\"object_id\": \"SMOKE-1\"}}}]}"
      if [ "$HTTP_CODE" = "200" ] && [ "$(jget 'd["accepted"]')" = "1" ]; then pass "click event accepted"; else fail "click event answered HTTP $HTTP_CODE (accepted: $(jget 'd.get("accepted")'))"; fi
    else
      fail "no query_id from the search, so no click event was sent"
    fi

    call GET "$base/v1/usage"
    if [ "$HTTP_CODE" = "200" ]; then
      local s1 e1 p1
      s1="$(jget 'd["searches"]')"; e1="$(jget 'd["events"]')"; p1="$(jget 'd["products"]')"
      if [ "${s1:-0}" -ge $((s0 + 1)) ] && [ "${e1:-0}" -ge $((e0 + 1)) ] && [ "${p1:-0}" -ge 3 ] 2>/dev/null; then
        pass "usage shows $s1 search(es), $e1 event(s), $p1 product(s)"
      else
        fail "usage does not reflect the run (searches $s1, events $e1, products $p1)"
      fi
    else
      fail "usage answered HTTP $HTTP_CODE"
    fi
    KEY=""
  fi

  # 4. Web
  local path headers
  for path in /welcome/ /signup; do
    headers="$(curl -sS --max-time 30 -D - -o /dev/null "$web$path" 2>/dev/null || true)"
    if printf '%s' "$headers" | head -n 1 | grep -q ' 200'; then
      if printf '%s' "$headers" | grep -qi '^content-security-policy:'; then pass "web $path: 200 with a Content-Security-Policy header"
      else fail "web $path: 200 but no Content-Security-Policy header"; fi
    else
      fail "web $path did not answer 200 on port $web_port"
    fi
  done
  call GET "$web/health"
  if [ "$HTTP_CODE" = "200" ]; then pass "web proxies /health to the API"; else fail "web /health answered HTTP $HTTP_CODE"; fi
  call GET "$web/api/discovery/v1/account"
  if [ "$HTTP_CODE" = "401" ]; then pass "web proxies /api to the API (a request without a key gets 401)"; else fail "web /api answered HTTP $HTTP_CODE, expected 401 from the API"; fi

  echo
  if [ "$FAILS" -eq 0 ]; then echo "Smoke test: all checks passed."; else echo "Smoke test: $FAILS check(s) failed."; exit 1; fi
}

# ---- seed -----------------------------------------------------------------------------------------------------------

cmd_seed() {
  need_env
  command -v curl >/dev/null 2>&1 || die "curl is required."
  command -v python3 >/dev/null 2>&1 || die "python3 is required."
  local m web_port api_port api web
  m="$(mode)"; web_port="$(env_get WEB_PORT 8280)"; api_port="$(env_get API_PORT 8110)"
  api="http://127.0.0.1:$api_port"; web="http://127.0.0.1:$web_port"
  local base="$api/api/discovery"

  call GET "$api/health"
  [ "$HTTP_CODE" = "200" ] || die "the API does not answer on port $api_port (HTTP $HTTP_CODE); run '$0 up' first."
  call GET "$web/health"
  [ "$HTTP_CODE" = "200" ] || die "the web app does not answer on port $web_port (HTTP $HTTP_CODE); run '$0 up' first."

  local key=""
  if [ -n "${SEED_API_KEY:-}" ]; then
    key="$SEED_API_KEY"
  elif [ "$m" = "open" ]; then
    call POST "$base/v1/accounts" "{\"name\": \"storefront-$(date -u +%Y%m%d%H%M%S)\"}"
    [ "$HTTP_CODE" != "429" ] || die "sign-up is rate limited (5 per hour per address by default); wait, or export SEED_API_KEY from an existing account."
    [ "$HTTP_CODE" = "201" ] || die "sign-up answered HTTP $HTTP_CODE."
    key="$(jget 'd["api_key"]')"
    [ -n "$key" ] || die "sign-up answered 201 without a key."
    echo "Created an account through the API (open sign-up)."
  else
    die "sign-up is verified, so the script cannot sign in for you. Open $web/signup, sign in, then run: SEED_API_KEY=<the key shown once> $0 seed"
  fi

  echo "Loading the sample catalogue (with hybrid search each product is embedded on this machine)."
  SEED_KEY="$key" python3 "$HERE/storefront_seed.py" --api "$base" --catalog "$SAMPLE_CATALOG" \
    --config "$STOREFRONT_DIR/config.json" --origin "$web" --origin "http://localhost:$web_port" || exit 1

  # A web container started before the storefront folder was mounted does not see the file.
  call GET "$web/storefront/config.json"
  if [ -z "$(jget '"ok" if d["api_key"] else ""')" ]; then
    die "the web app does not serve /storefront/config.json (HTTP $HTTP_CODE); run '$0 up' again to mount it."
  fi
  HTTP_BODY="" # it holds the public key
  echo "Storefront: $web/"
}

cmd_logs() {
  need_docker
  need_env
  dc logs "$@"
}

usage() { echo "usage: $0 up|down|status|smoke|seed|logs [-f] [service]|reset [--yes] [--with-model]" >&2; exit 2; }

case "${1:-}" in
  up) shift; cmd_up "$@" ;;
  down) shift; cmd_down "$@" ;;
  status) shift; cmd_status "$@" ;;
  smoke) shift; cmd_smoke "$@" ;;
  seed) shift; cmd_seed "$@" ;;
  reset) shift; cmd_reset "$@" ;;
  logs) shift; cmd_logs "$@" ;;
  *) usage ;;
esac
