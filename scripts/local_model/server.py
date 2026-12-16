"""Serve an embedding model on this machine through an OpenAI-compatible /v1/embeddings endpoint.

Local development only. It binds to 127.0.0.1 (the self-run embedder container passes --host 0.0.0.0, reachable
only on the Compose network, with no published port), sends nothing off the machine once the model is on disk, and is what
`embedding_provider=local` talks to (point DISCOVERY_LOCAL_EMBEDDING_ENDPOINT at it). Needs numpy and sentence-transformers; the
`scripts/local_model.sh` wrapper installs them into a private virtual environment.

    python server.py --model Snowflake/snowflake-arctic-embed-m-v2.0 --port 11435

The model is downloaded from Hugging Face on first use (about 1.2 GB for Arctic Embed 2.0 medium). Its repository
supplies model code, which `trust_remote_code` runs, so the default model is pinned to one commit (DEFAULT_REVISION):
neither its weights nor its code can change under us. The code lives in the model's own repository, so that one
revision covers both. Pass a local directory as --model to avoid any download.
Vectors are normalised. Each request is capped in size so a mistake cannot exhaust memory.
"""
from __future__ import annotations

import argparse
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DEFAULT_MODEL = "Snowflake/snowflake-arctic-embed-m-v2.0"
# Hugging Face commit of DEFAULT_MODEL. Change it deliberately, after reading the new code the commit ships.
DEFAULT_REVISION = "95c2741480856aa9666782eb4afe11959938017f"
MAX_BODY_BYTES = 4_000_000
MAX_INPUTS = 64


def dimensions_of(model) -> int:  # type: ignore[no-untyped-def]
    """sentence-transformers renamed this method; support both names."""
    method = getattr(model, "get_embedding_dimension", None) or model.get_sentence_embedding_dimension
    return int(method())


def build_handler(model, model_name: str):  # type: ignore[no-untyped-def]
    import threading

    lock = threading.Lock()  # one encode at a time; the model is not thread-safe on every backend

    class Handler(BaseHTTPRequestHandler):
        def _send(self, status: int, payload: dict) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            if self.path in {"/health", "/"}:
                self._send(200, {"status": "ok", "model": model_name, "dimensions": dimensions_of(model)})
            else:
                self._send(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            if self.path != "/v1/embeddings":
                self._send(404, {"error": "not found"})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= MAX_BODY_BYTES:
                    raise ValueError("body size")
                texts = json.loads(self.rfile.read(length))["input"]
                if isinstance(texts, str):
                    texts = [texts]
                if not (isinstance(texts, list) and 0 < len(texts) <= MAX_INPUTS and all(isinstance(t, str) for t in texts)):
                    raise ValueError("input")
            except (ValueError, KeyError, TypeError):
                self._send(400, {"error": "expected JSON with an input string or a list of up to 64 strings"})
                return
            with lock:
                vectors = model.encode(texts, batch_size=16, normalize_embeddings=True, convert_to_numpy=True,
                                       show_progress_bar=False)
            self._send(200, {
                "object": "list",
                "model": model_name,
                "data": [{"object": "embedding", "index": i, "embedding": [float(x) for x in v]} for i, v in enumerate(vectors)],
            })

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002 - never log request text
            return

    return Handler


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="local_model_server")
    parser.add_argument("--model", default=DEFAULT_MODEL, help="hub id or local directory")
    parser.add_argument("--revision", default=None,
                        help=f"hub commit to load; defaults to {DEFAULT_REVISION[:12]} for the default model")
    parser.add_argument("--host", default="127.0.0.1",
                        help="address to bind; keep the default outside a container")
    parser.add_argument("--port", type=int, default=11435)
    parser.add_argument("--max-seq", type=int, default=256)
    args = parser.parse_args(argv)
    revision = args.revision or (DEFAULT_REVISION if args.model == DEFAULT_MODEL else None)

    from sentence_transformers import SentenceTransformer  # noqa: PLC0415

    # The Arctic Embed 2.0 config asks for xformers attention and unpadding, which need CUDA; plain attention gives
    # the same vectors, only slower.
    model = SentenceTransformer(
        args.model, trust_remote_code=True, revision=revision,
        config_kwargs={"use_memory_efficient_attention": False, "unpad_inputs": False},
    )
    model.max_seq_length = args.max_seq
    server = ThreadingHTTPServer((args.host, args.port), build_handler(model, args.model))
    pinned = f" at {revision[:12]}" if revision else ""
    print(f"serving {args.model}{pinned} ({dimensions_of(model)} dimensions) on http://{args.host}:{args.port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
