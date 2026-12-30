"""Resolve an office from its token.

Only SHA-256 digests of the tokens are configured, never the tokens themselves.
The digests arrive through the environment, so no token appears in source code,
in the deployed function's configuration, or in logs.
"""

import hashlib
import hmac
import json
import os

OFFICES = {
    "office-a": {"office": "office-a", "name": "Fictional Office A"},
    "office-b": {"office": "office-b", "name": "Fictional Office B"},
}

TOKEN_DIGESTS_ENV = "OFFICE_TOKEN_SHA256"
MIN_TOKEN_LENGTH = 16
MAX_TOKEN_LENGTH = 200


def digest_token(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class TokenRegistry:
    """Maps token digests to office identifiers."""

    def __init__(self, digest_to_office):
        for digest, office in digest_to_office.items():
            if office not in OFFICES:
                raise ValueError(f"unknown office in token configuration: {office}")
            if len(digest) != 64:
                raise ValueError("token digests must be SHA-256 hex strings")
        self._digest_to_office = dict(digest_to_office)

    @classmethod
    def from_tokens(cls, token_to_office):
        """Build a registry from plain tokens. For tests and local setup only."""
        return cls({digest_token(token): office for token, office in token_to_office.items()})

    @classmethod
    def from_env(cls, environ=None):
        environ = os.environ if environ is None else environ
        raw = environ.get(TOKEN_DIGESTS_ENV, "")
        if not raw:
            raise RuntimeError(f"{TOKEN_DIGESTS_ENV} is not set; no office can sign in")
        return cls(json.loads(raw))

    def resolve(self, token):
        """Return the office for `token`, or None. Compares every digest in constant time."""
        if not isinstance(token, str):
            return None
        if not MIN_TOKEN_LENGTH <= len(token) <= MAX_TOKEN_LENGTH:
            return None
        candidate = digest_token(token)
        found = None
        for digest, office in self._digest_to_office.items():
            if hmac.compare_digest(candidate, digest):
                found = office
        return found
