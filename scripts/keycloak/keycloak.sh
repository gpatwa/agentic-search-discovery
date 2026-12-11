#!/usr/bin/env bash
# Local Keycloak for verified sign-up. Dev only: start-dev, bound to 127.0.0.1, data lives and dies with the container.
#   scripts/keycloak/keycloak.sh up|down|status
# Passwords are generated at runtime and printed once; nothing is written to disk. To choose your own, set
# KEYCLOAK_ADMIN_PASSWORD and/or KEYCLOAK_TEST_PASSWORD (and KEYCLOAK_ADMIN_USER, KEYCLOAK_TEST_EMAIL) in the environment.
set -euo pipefail

IMAGE="quay.io/keycloak/keycloak:26.8.2"
NAME="discovery-keycloak"
PORT="${KEYCLOAK_PORT:-8180}"
REALM="discovery"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ISSUER="http://127.0.0.1:${PORT}/realms/${REALM}"

running() { [ "$(docker inspect -f '{{.State.Running}}' "$NAME" 2>/dev/null || true)" = "true" ]; }
ready() { curl -fsS -o /dev/null --max-time 3 "${ISSUER}/.well-known/openid-configuration" 2>/dev/null; }
genpw() { LC_ALL=C tr -dc 'A-Za-z0-9' </dev/urandom | head -c 24; }

up() {
  if running; then echo "$NAME is already running; run '$0 down' first to get fresh credentials." >&2; exit 1; fi
  if lsof -nP -iTCP:"$PORT" -sTCP:LISTEN >/dev/null 2>&1; then
    echo "Port $PORT is in use. Set KEYCLOAK_PORT to a free port (the web app's VITE_SIGNUP_OIDC_ISSUER must match)." >&2; exit 1
  fi
  docker image inspect "$IMAGE" >/dev/null 2>&1 || { echo "Image $IMAGE is not present. Pull it once: docker pull $IMAGE" >&2; exit 1; }
  local admin_user="${KEYCLOAK_ADMIN_USER:-admin}" admin_pw="${KEYCLOAK_ADMIN_PASSWORD:-$(genpw)}"
  local test_email="${KEYCLOAK_TEST_EMAIL:-dev-user@example.test}" test_pw="${KEYCLOAK_TEST_PASSWORD:-$(genpw)}"
  docker rm -f "$NAME" >/dev/null 2>&1 || true
  docker run -d --name "$NAME" -p "127.0.0.1:${PORT}:8080" \
    -e KC_BOOTSTRAP_ADMIN_USERNAME="$admin_user" -e KC_BOOTSTRAP_ADMIN_PASSWORD="$admin_pw" \
    -v "$HERE/realm-discovery.json:/opt/keycloak/data/import/realm-discovery.json:ro" \
    "$IMAGE" start-dev --import-realm >/dev/null
  printf 'Waiting for Keycloak'
  for _ in $(seq 1 90); do ready && break; printf '.'; sleep 2; done
  echo
  ready || { echo "Keycloak did not become ready; see: docker logs $NAME" >&2; exit 1; }
  # Create the dev test user (email verified, so the API's email_verified check passes).
  docker exec -e KCA_PW="$admin_pw" -e KCT_PW="$test_pw" "$NAME" sh -c '
    set -e
    /opt/keycloak/bin/kcadm.sh config credentials --server http://127.0.0.1:8080 --realm master --user "'"$admin_user"'" --password "$KCA_PW" >/dev/null
    /opt/keycloak/bin/kcadm.sh create users -r '"$REALM"' -s username="'"$test_email"'" -s email="'"$test_email"'" -s firstName=Dev -s lastName=User -s enabled=true -s emailVerified=true >/dev/null
    /opt/keycloak/bin/kcadm.sh set-password -r '"$REALM"' --username "'"$test_email"'" --new-password "$KCT_PW"
  '
  cat <<MSG

Keycloak is up (dev mode, local only).
  Issuer:      $ISSUER
  Admin login: $admin_user / $admin_pw     (http://127.0.0.1:${PORT}/admin)
  Test user:   $test_email / $test_pw
These passwords are shown once and stored nowhere. 'down' discards the whole realm.
MSG
}

down() { docker rm -f "$NAME" >/dev/null 2>&1 && echo "Removed $NAME." || echo "$NAME was not running."; }

status() {
  if running; then
    if ready; then echo "$NAME: running, realm '$REALM' ready at $ISSUER"; else echo "$NAME: running, realm not ready yet"; fi
  else echo "$NAME: not running"; exit 1; fi
}

case "${1:-}" in
  up) up ;; down) down ;; status) status ;;
  *) echo "usage: $0 up|down|status" >&2; exit 2 ;;
esac
