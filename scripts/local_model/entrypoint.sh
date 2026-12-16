#!/bin/sh
# Entrypoint of the self-run embedder container (deploy/self-run/embedder/Dockerfile). Serves the pinned model on the
# Compose network. Once the pinned revision is in the cache volume, Hugging Face runs offline, so later starts make no
# network call; the first start downloads the model.
set -eu
rev="$(python -c 'import server; print(server.DEFAULT_REVISION)')"
snapshot="${HF_HOME:-/models}/hub/models--Snowflake--snowflake-arctic-embed-m-v2.0/snapshots/$rev"
if [ -d "$snapshot" ] && [ -f "$snapshot/config.json" ]; then
  echo "model revision ${rev%"${rev#????????????}"} is cached; starting offline"
  export HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1
else
  echo "first start: downloading the model (about 1.2 GB) into the cache volume"
fi
exec python /app/server.py --host 0.0.0.0 --port 11435 "$@"
