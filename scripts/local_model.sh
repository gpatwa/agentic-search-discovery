#!/usr/bin/env bash
# One command to run the local embedding model that `embedding_provider=local` uses.
#
#   scripts/local_model.sh            install (first run) and serve on http://127.0.0.1:11435
#   scripts/local_model.sh env        print the exports that point the API at it
#   scripts/local_model.sh check      ask a running server for one embedding and verify the size
#
# First run creates a private virtual environment in .local-model/ (ignored by git) and installs numpy and
# the pinned packages in scripts/local_model/requirements.txt (several hundred MB including PyTorch), then downloads Arctic Embed 2.0 medium from Hugging
# Face (about 1.2 GB). Set LOCAL_MODEL to a local directory to skip the download. Nothing is sent off the machine
# while serving. Needs Python 3.10+.
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
home="$root/.local-model"
model="${LOCAL_MODEL:-Snowflake/snowflake-arctic-embed-m-v2.0}"
port="${LOCAL_MODEL_PORT:-11435}"  # not 11434, which Ollama uses

print_env() {
  cat <<ENV
export DISCOVERY_NO_MODEL=false
export DISCOVERY_SEARCH_BACKEND=opensearch
export DISCOVERY_OPENSEARCH_URL=http://localhost:9200
export DISCOVERY_EMBEDDING_PROVIDER=local
export DISCOVERY_LOCAL_EMBEDDING_ENDPOINT=http://localhost:$port
export DISCOVERY_LOCAL_EMBEDDING_MODEL=$model
export DISCOVERY_EMBEDDING_DIMENSIONS=768
ENV
}

case "${1:-up}" in
  env)
    print_env
    ;;
  check)
    curl -fsS "http://127.0.0.1:$port/v1/embeddings" -H 'Content-Type: application/json' \
      -d '{"input":["query: oak dining table"]}' |
      python3 -c 'import json,sys; d=json.load(sys.stdin)["data"][0]["embedding"]; print("ok:", len(d), "dimensions"); sys.exit(0 if len(d)==768 else 1)'
    ;;
  up)
    if lsof -nP -iTCP:"$port" -sTCP:LISTEN >/dev/null 2>&1; then
      echo "port $port is already in use; set LOCAL_MODEL_PORT to a free port" >&2
      exit 1
    fi
    requirements="$root/scripts/local_model/requirements.txt"
    if [ ! -x "$home/venv/bin/python" ]; then
      echo "First run: creating $home/venv and installing the pinned packages (large download)."
      python3 -m venv "$home/venv"
      "$home/venv/bin/pip" install --quiet --upgrade pip
    fi
    if ! cmp -s "$requirements" "$home/installed-requirements.txt"; then
      "$home/venv/bin/pip" install --quiet -r "$requirements"
      cp "$requirements" "$home/installed-requirements.txt"
    fi
    echo "Model: $model (downloaded on first use unless LOCAL_MODEL is a local directory)."
    echo "Point the API at it with:  eval \"\$(scripts/local_model.sh env)\""
    exec "$home/venv/bin/python" "$root/scripts/local_model/server.py" --model "$model" --port "$port"
    ;;
  *)
    echo "usage: scripts/local_model.sh [up|env|check]" >&2
    exit 2
    ;;
esac
