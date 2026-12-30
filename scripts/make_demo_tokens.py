"""Create one random token per fictional office for the local demo.

Writes `.secrets/office_tokens.json` (ignored by Git, readable only by you).
The file holds the tokens, so you can paste one into the sign-in field, and
their SHA-256 digests, which are all the server and the Lambda ever need.

Nothing is printed except the file location. Run again with --force to rotate.
"""

import hashlib
import json
import os
import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / ".secrets" / "office_tokens.json"
OFFICES = ("office-a", "office-b")


def main():
    if TARGET.exists() and "--force" not in sys.argv:
        print(f"Tokens already exist at {TARGET}. Use --force to replace them.")
        return
    tokens = {office: secrets.token_urlsafe(24) for office in OFFICES}
    digests = {hashlib.sha256(token.encode("utf-8")).hexdigest(): office for office, token in tokens.items()}
    TARGET.parent.mkdir(mode=0o700, exist_ok=True)
    descriptor = os.open(TARGET, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        json.dump({"tokens": tokens, "digests": digests}, handle, indent=2)
    print(f"Wrote two office tokens to {TARGET}. Open that file to copy one. Do not share or record it.")


if __name__ == "__main__":
    main()
