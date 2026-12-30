"""Start the local server: `python -m referral_desk.server`.

Environment:

- `PRIOR_AUTH_BACKEND`  `local` (default) or `lambda`
- `PRIOR_AUTH_PORT`     loopback port, default 8000

Local mode is fully offline: keyword rules, in-memory state, no AWS. It reads
the office token digests from `.secrets/office_tokens.json`, written by
`scripts/make_demo_tokens.py`. That folder is ignored by Git.

Lambda mode needs `AWS_PROFILE=referral-desk-dev AWS_REGION=us-east-1` and a
verified deployment. It reaches the function only through `ops/live.py`: an
invoke-only role, one request per call, and a hard limit on model calls. There
is no mode that calls a model from this laptop.

The server binds to loopback only.
"""

import json
import os
import sys
from pathlib import Path

from referral_desk.api import create_app
from referral_desk.backends import LocalBackend
from referral_desk.extraction import KeywordExtractor
from referral_desk.offices import TOKEN_DIGESTS_ENV, TokenRegistry
from referral_desk.service import Service
from referral_desk.store import InMemoryStore

ROOT = Path(__file__).resolve().parents[1]
TOKENS_FILE = ROOT / ".secrets" / "office_tokens.json"
SAMPLES_DIR = ROOT / "data" / "synthetic"


def load_registry():
    if os.environ.get(TOKEN_DIGESTS_ENV):
        return TokenRegistry.from_env()
    if not TOKENS_FILE.is_file():
        sys.exit("No office tokens yet. Run: python scripts/make_demo_tokens.py")
    return TokenRegistry(json.loads(TOKENS_FILE.read_text(encoding="utf-8"))["digests"])


def build_backend(environ=None):
    environ = os.environ if environ is None else environ
    kind = environ.get("PRIOR_AUTH_BACKEND", "local")

    if kind == "local":
        return LocalBackend(Service(InMemoryStore(), KeywordExtractor(), load_registry()), "keyword rules (no model)")

    if kind == "lambda":
        # Imported here so the offline server never needs the operator tooling.
        from ops.aws import OpsError
        from ops.live import build_live_backend

        try:
            return build_live_backend(environ)
        except OpsError as error:
            # Never fall back to offline data when live mode was asked for.
            sys.exit(f"Live mode refused to start: {error}")

    sys.exit("PRIOR_AUTH_BACKEND must be local or lambda")


def make_app():
    return create_app(build_backend(), SAMPLES_DIR)


if __name__ == "__main__":
    import uvicorn

    port = int(os.environ.get("PRIOR_AUTH_PORT", "8000"))
    uvicorn.run(make_app(), host="127.0.0.1", port=port, log_level="info")
