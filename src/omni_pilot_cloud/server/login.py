"""OAuth 2.1 JWT verification against the Authorization Server's JWKS.

Nothing from the rest of `server/` is imported here.
"""
from __future__ import annotations

import hmac
import http.client
import json
import re
import time
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

import jwt

KEYS_VALID_SECONDS = 3600  # cached JWKS stays valid for one hour
LOOK_AGAIN_SECONDS = 10  # an unknown kid causes a JWKS refresh at most this often
JWKS_TIMEOUT_SECONDS = 5
LEEWAY_SECONDS = 30
REQUIRED_SCOPE = "mcp:read"
_ALGORITHMS = ("RS256",)
_CLIENT_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")


class LoginUnavailable(Exception):
    """The signing keys can't be fetched, so the token can't be judged. The cause is the fetch error."""


AuthErrorKind = Literal["invalid", "expired", "wrong_user", "missing_scope"]


class AuthError(Exception):
    """A token was rejected for a fixed reason (`kind`), never holding the token or claim values."""

    def __init__(self, kind: AuthErrorKind):
        super().__init__(kind)
        self.kind = kind


@dataclass(frozen=True)
class VerifiedClient:
    """An authenticated caller of the MCP server, carrying only a log-safe client identifier."""

    name: str


def fetch_jwks(url: str) -> dict:
    """Fetch a JWKS document over HTTPS with a short timeout."""
    if not url.startswith("https://"):
        raise ValueError("JWKS URL must use HTTPS.")
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=JWKS_TIMEOUT_SECONDS) as response:
        data = json.loads(response.read().decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("JWKS payload must be a JSON object.")
    return data


def _parse_jwks(payload: dict) -> dict[str, object]:
    """Return signing keys indexed by `kid` from a JWKS JSON object."""
    if not isinstance(payload, dict) or not isinstance(payload.get("keys"), list):
        raise ValueError("JWKS payload lacks a keys list.")
    signing = [
        item for item in payload["keys"]
        if isinstance(item, dict)
        and isinstance(item.get("kid"), str)
        and item["kid"]
        and item.get("use", "sig") == "sig"
        and item.get("kty") == "RSA"
        and item.get("alg") in (None, "RS256")
    ]
    if not signing:
        return {}
    jwk_set = jwt.PyJWKSet.from_dict({"keys": signing})
    return {jwk.key_id: jwk.key for jwk in jwk_set.keys if jwk.key_id}


def _client_name(claims: dict) -> str:
    raw = claims.get("azp") if "azp" in claims else claims.get("client_id")
    return raw if isinstance(raw, str) and _CLIENT_NAME.fullmatch(raw) else "oauth"


class OAuthVerifier:
    """Verifies Auth0 RS256 JWTs for one resource audience and one allowed subject."""

    def __init__(
        self,
        issuer: str,
        audience: str,
        allowed_subject: str,
        *,
        required_scope: str = REQUIRED_SCOPE,
        fetch: Callable[[str], dict] | None = None,
        now: Callable[[], float] | None = None,
    ):
        # Not time.monotonic: Lambda freezes the process between requests, and that clock may stop with it.
        self.issuer = issuer
        self.audience = audience
        self.required_scope = required_scope
        self._allowed_subject = allowed_subject
        self._jwks_url = f"{issuer.rstrip('/')}/.well-known/jwks.json"
        self._fetch = fetch or fetch_jwks
        self._now = now or time.time
        self._keys: dict[str, object] = {}
        self._read_at: float | None = None
        self._looked_at: float | None = None
        self._failure: BaseException | None = None

    def verify(self, token: str) -> VerifiedClient:
        """Validate `token` and return its client identifier, or raise AuthError / LoginUnavailable."""
        if not token:
            raise AuthError("invalid")
        try:
            header = jwt.get_unverified_header(token)
        except jwt.InvalidTokenError:
            raise AuthError("invalid") from None
        kid = header.get("kid")
        if header.get("alg") not in _ALGORITHMS or not isinstance(kid, str) or not kid:
            raise AuthError("invalid")

        key = self._key_for(kid)
        if key is None:
            raise AuthError("invalid")

        try:
            claims = jwt.decode(
                token,
                key,
                algorithms=list(_ALGORITHMS),
                audience=self.audience,
                issuer=self.issuer,
                leeway=LEEWAY_SECONDS,
                options={"require": ["exp", "iat", "iss", "aud", "sub"]},
            )
        except jwt.ExpiredSignatureError:
            raise AuthError("expired") from None
        except jwt.InvalidTokenError:
            raise AuthError("invalid") from None

        subject = claims.get("sub")
        if not isinstance(subject, str) or not hmac.compare_digest(
            subject.encode("utf-8"), self._allowed_subject.encode("utf-8")
        ):
            raise AuthError("wrong_user")

        scope_claim = claims.get("scope")
        scopes = scope_claim.split() if isinstance(scope_claim, str) else []
        if self.required_scope not in scopes:
            raise AuthError("missing_scope")

        return VerifiedClient(name=_client_name(claims))

    def _key_for(self, kid: str) -> object | None:
        now = self._now()
        valid = self._read_at is not None and 0 <= now - self._read_at < KEYS_VALID_SECONDS
        key = self._keys.get(kid) if valid else None
        if key is not None:
            return key
        looked_recently = self._looked_at is not None and 0 <= now - self._looked_at < LOOK_AGAIN_SECONDS
        if not valid or not looked_recently:
            self._look(now)
        if self._failure is not None:
            raise LoginUnavailable("The login keys can't be checked right now.") from self._failure
        return self._keys.get(kid)

    def _look(self, now: float) -> None:
        keys: dict[str, object] = {}
        failure: BaseException | None = None
        try:
            keys = _parse_jwks(self._fetch(self._jwks_url))
        except (OSError, http.client.HTTPException, ValueError, jwt.PyJWTError) as error:
            failure = error
        self._looked_at = now
        self._failure = failure
        if failure is None:
            self._keys = keys
            self._read_at = now
