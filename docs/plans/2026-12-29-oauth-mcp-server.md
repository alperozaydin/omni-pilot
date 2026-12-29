# OAuth 2.1 for the Remote MCP Server Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace static SSM Bearer tokens on `omni-pilot-server` with OAuth 2.1 (Auth0 as Authorization Server, Lambda as stateless Resource Server with RFC 9728 discovery and RS256 JWKS verification).

**Architecture:** The server Lambda exposes public `GET`/`OPTIONS` Protected Resource Metadata at `/.well-known/oauth-protected-resource` and `/.well-known/oauth-protected-resource/mcp`, and protects `/mcp` with an `OAuthVerifier` that validates Auth0 RS256 JWTs against a wall-clock-cached JWKS (1 h TTL, 10 s refresh throttle on unknown `kid`, `503` on JWKS outage). Private Auth0 configuration (`OMNI_PILOT_OAUTH_ISSUER`, `OMNI_PILOT_OAUTH_SUBJECT`) flows from `infra/deploy.env` into Lambda environment variables; all static SSM token code, commands, and IAM permissions are removed.

**Tech Stack:** Python 3.14, Starlette/Mangum, `PyJWT[crypto]` (`jwt` + `cryptography`), AWS CDK (`aws_apigatewayv2`), `uv`, `pytest`.

## Global Constraints

- Spec source of truth: `docs/specs/2026-12-29-oauth-mcp-server-design.md`.
- Public repo: never put a real Auth0 domain, user `sub`, hostname, email, zone ID, or token in code, tests, or docs. Use made-up examples (`mcp.example.com`, `https://tenant.eu.auth0.com/`, `auth0|test-user`).
- Server logging privacy: one JSON log line per request; never log a raw JWT, `Authorization` header, `sub`, `email`, `OAUTH_ISSUER`, JWKS URL, or raw library error text.
- Wall-clock caching: `login.py` MUST use `time.time` (never `time.monotonic`), because Lambda freezes the process between requests.
- Metadata & challenge URLs MUST be built from the configured `MCP_HOSTNAME`, never from the incoming `Host` header.
- Static tokens are removed completely (OAuth only): no dual auth, no `TOKEN_PATH`, no `mcp_tokens.py`, no `make mcp-token` / `make mcp-token-remove`, no `ssm:GetParametersByPath` on the server Lambda role.
- No relative imports inside `src/omni_pilot_cloud/` (`infra/tests/test_build.py` fails on relative imports).
- Line length 120, ruff lint (`make lint`) clean, git commit messages concise single-line summaries.

---

### Task 1: Dependencies, OAuth test helper, and `OAuthVerifier` (`login.py`)

**Files:**
- Modify: `pyproject.toml:39-41`
- Modify: `uv.lock` (via `uv lock`)
- Modify: `tests_cloud/helpers.py` (append `TestOAuth` helper at end of file)
- Replace: `src/omni_pilot_cloud/server/login.py`
- Replace: `tests_cloud/test_server_login.py`

**Interfaces:**
- Consumes: `jwt` (`PyJWT[crypto]`), `cryptography` (in tests for RSA keypair generation).
- Produces:
  - `src/omni_pilot_cloud/server/login.py`:
    - `KEYS_VALID_SECONDS = 3600`
    - `LOOK_AGAIN_SECONDS = 10`
    - `REQUIRED_SCOPE = "mcp:read"`
    - `JWKS_TIMEOUT_SECONDS = 5`
    - `class LoginUnavailable(Exception)` (chains underlying fetch error as `__cause__`)
    - `class AuthError(Exception)` with attribute `kind: Literal["invalid", "expired", "wrong_user", "missing_scope"]`
    - `@dataclass(frozen=True) class VerifiedClient` with attribute `name: str`
    - `class OAuthVerifier`:
      - `__init__(self, issuer: str, audience: str, allowed_subject: str, *, required_scope: str = REQUIRED_SCOPE, fetch: Callable[[str], dict] | None = None, now: Callable[[], float] | None = None)`
      - Properties/attributes: `issuer: str`, `audience: str`, `required_scope: str`
      - `verify(self, token: str) -> VerifiedClient`
    - `def fetch_jwks(url: str) -> dict`
  - `tests_cloud/helpers.py`:
    - `class TestOAuth`: reusable RSA keypair + JWKS builder + signed JWT minting + `verifier(...)` factory for Tasks 1, 2, and 3.

- [ ] **Step 1: Add `pyjwt[crypto]>=2.10.0` to `pyproject.toml` and update `uv.lock`**

Edit `pyproject.toml` lines 39-41:
```toml
# Packed into the server function (infra/build.sh).
server = ["mcp>=2.4.0", "mangum>=0.22.0", "pyjwt[crypto]>=2.10.0", "tzdata>=2026.1"]
```

Run:
```bash
uv lock && uv sync --group cloud
```
Expected: lockfile resolves cleanly with `pyjwt` and `cryptography` in the `server` group.

- [ ] **Step 2: Add `TestOAuth` helper to `tests_cloud/helpers.py`**

Append to `tests_cloud/helpers.py` (with imports `time` and `jwt`, `rsa` from `cryptography.hazmat.primitives.asymmetric`, `OAuthVerifier` imported inside `verifier()` or at module level once `login.py` exists — keep `helpers.py` importing `OAuthVerifier` lazily inside `TestOAuth.verifier` so Task 1 stays clean):

```python
class TestOAuth:
    """In-memory RSA keypair, JWKS and JWT minting for OAuth server tests."""

    ISSUER = "https://tenant.eu.auth0.com/"
    AUDIENCE = "https://mcp.example.com/mcp"
    SUBJECT = "auth0|test-owner"
    CLIENT_ID = "test-client-1"

    def __init__(self, *, issuer: str = ISSUER, audience: str = AUDIENCE, subject: str = SUBJECT,
                 kid: str = "key-1"):
        from cryptography.hazmat.primitives.asymmetric import rsa

        self.issuer = issuer
        self.audience = audience
        self.subject = subject
        self.kid = kid
        self._keys: dict[str, object] = {}
        self.add_key(kid)

    def add_key(self, kid: str) -> None:
        from cryptography.hazmat.primitives.asymmetric import rsa

        self._keys[kid] = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    def remove_key(self, kid: str) -> None:
        self._keys.pop(kid, None)

    def jwks(self, *, include_use: bool = True) -> dict:
        import jwt as pyjwt

        keys = []
        for kid, private in self._keys.items():
            jwk = json.loads(pyjwt.algorithms.RSAAlgorithm.to_jwk(private.public_key()))
            jwk["kid"] = kid
            jwk["alg"] = "RS256"
            if include_use:
                jwk["use"] = "sig"
            keys.append(jwk)
        return {"keys": keys}

    def token(self, *, kid: str | None = None, now: float | None = None, exp_offset: int = 3600,
              iat_offset: int = 0, iss: object = ..., aud: object = ..., sub: object = ...,
              scope: object = "mcp:read", azp: object = ..., extra: dict | None = None,
              drop: tuple[str, ...] = ()) -> str:
        import time as time_mod

        import jwt as pyjwt

        chosen_kid = self.kid if kid is None else kid
        issued = int(time_mod.time() if now is None else now)
        claims: dict[str, object] = {
            "iss": self.issuer if iss is ... else iss,
            "aud": self.audience if aud is ... else aud,
            "sub": self.subject if sub is ... else sub,
            "iat": issued + iat_offset,
            "exp": issued + exp_offset,
            "scope": scope,
            "azp": self.CLIENT_ID if azp is ... else azp,
        }
        if extra:
            claims.update(extra)
        for key in drop:
            claims.pop(key, None)
        headers = {"kid": chosen_kid} if chosen_kid else {}
        return pyjwt.encode(claims, self._keys[chosen_kid], algorithm="RS256", headers=headers)

    def verifier(self, *, fetch=None, now=None):
        from omni_pilot_cloud.server.login import OAuthVerifier

        return OAuthVerifier(
            self.issuer,
            self.audience,
            self.subject,
            fetch=fetch or (lambda _url: self.jwks()),
            now=now,
        )
```

- [ ] **Step 3: Write the failing unit tests in `tests_cloud/test_server_login.py`**

Replace `tests_cloud/test_server_login.py` with comprehensive tests for `OAuthVerifier`:

```python
"""OAuth 2.1 JWT verification and wall-clock JWKS caching."""
import io
import json
import time
import urllib.error
import urllib.request

import jwt
import pytest

from omni_pilot_cloud.server.login import (
    KEYS_VALID_SECONDS,
    LOOK_AGAIN_SECONDS,
    AuthError,
    LoginUnavailable,
    OAuthVerifier,
    VerifiedClient,
    fetch_jwks,
)
from tests_cloud.helpers import TestOAuth


class Clock:
    def __init__(self, seconds: float | None = None):
        self.seconds = time.time() if seconds is None else seconds

    def __call__(self) -> float:
        return self.seconds


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def oauth():
    return TestOAuth()


def test_accepts_valid_token_and_reads_client_name(oauth, clock):
    calls = []

    def fetch(url: str) -> dict:
        calls.append(url)
        return oauth.jwks()

    verifier = oauth.verifier(fetch=fetch, now=clock)
    token = oauth.token(now=clock())
    assert verifier.verify(token) == VerifiedClient(name=oauth.CLIENT_ID)
    assert calls == [f"{oauth.ISSUER}.well-known/jwks.json"]


def test_accepts_audience_list_and_falls_back_on_client_name(oauth, clock):
    verifier = oauth.verifier(now=clock)
    list_aud = oauth.token(now=clock(), aud=[oauth.AUDIENCE, f"{oauth.ISSUER}userinfo"])
    assert verifier.verify(list_aud) == VerifiedClient(name=oauth.CLIENT_ID)

    via_client_id = oauth.token(now=clock(), drop=("azp",), extra={"client_id": "tpc_abc-123"})
    assert verifier.verify(via_client_id) == VerifiedClient(name="tpc_abc-123")

    no_client_id = oauth.token(now=clock(), drop=("azp",))
    assert verifier.verify(no_client_id) == VerifiedClient(name="oauth")

    odd_azp = oauth.token(now=clock(), azp="bad space/char")
    assert verifier.verify(odd_azp) == VerifiedClient(name="oauth")

    long_azp = oauth.token(now=clock(), azp="a" * 65)
    assert verifier.verify(long_azp) == VerifiedClient(name="oauth")


def test_accepts_jwks_key_without_use_field(oauth, clock):
    verifier = oauth.verifier(fetch=lambda _url: oauth.jwks(include_use=False), now=clock)
    assert verifier.verify(oauth.token(now=clock())) == VerifiedClient(name=oauth.CLIENT_ID)


def test_ignores_encryption_keys_in_jwks(oauth, clock):
    jwks = oauth.jwks()
    jwks["keys"][0]["use"] = "enc"
    verifier = oauth.verifier(fetch=lambda _url: jwks, now=clock)
    with pytest.raises(AuthError) as raised:
        verifier.verify(oauth.token(now=clock()))
    assert raised.value.kind == "invalid"


@pytest.mark.parametrize("bad_token", [
    "", "not-a-jwt", "a.b.c",
    jwt.encode({"sub": TestOAuth.SUBJECT, "iss": TestOAuth.ISSUER, "aud": TestOAuth.AUDIENCE,
                "iat": int(time.time()), "exp": int(time.time()) + 3600, "scope": "mcp:read"},
               "secret", algorithm="HS256", headers={"kid": "key-1"}),
    jwt.encode({"sub": TestOAuth.SUBJECT, "iss": TestOAuth.ISSUER, "aud": TestOAuth.AUDIENCE,
                "iat": int(time.time()), "exp": int(time.time()) + 3600, "scope": "mcp:read"},
               None, algorithm="none", headers={"kid": "key-1"}),
])
def test_malformed_or_wrong_alg_tokens_never_fetch_jwks(oauth, clock, bad_token):
    calls = []
    verifier = oauth.verifier(fetch=lambda url: calls.append(url) or oauth.jwks(), now=clock)
    with pytest.raises(AuthError) as raised:
        verifier.verify(bad_token)
    assert raised.value.kind == "invalid"
    assert calls == []


def test_token_without_kid_never_fetches_jwks(oauth, clock):
    calls = []
    verifier = oauth.verifier(fetch=lambda url: calls.append(url) or oauth.jwks(), now=clock)
    no_kid = jwt.encode(
        {"iss": oauth.ISSUER, "aud": oauth.AUDIENCE, "sub": oauth.SUBJECT,
         "iat": int(clock()), "exp": int(clock()) + 3600, "scope": "mcp:read"},
        oauth._keys["key-1"], algorithm="RS256",
    )
    with pytest.raises(AuthError) as raised:
        verifier.verify(no_kid)
    assert raised.value.kind == "invalid"
    assert calls == []


def test_rejects_bad_signature_wrong_issuer_wrong_audience_and_missing_claims(oauth, clock):
    other = TestOAuth(kid="key-1")  # different RSA key with same kid
    verifier = oauth.verifier(now=clock)
    cases = [
        other.token(now=clock()),  # invalid signature
        oauth.token(now=clock(), iss=oauth.ISSUER.rstrip("/")),  # missing trailing slash
        oauth.token(now=clock(), iss="https://other.eu.auth0.com/"),
        oauth.token(now=clock(), aud="https://other.example.com/mcp"),
        oauth.token(now=clock(), drop=("exp",)),
        oauth.token(now=clock(), drop=("iat",)),
        oauth.token(now=clock(), drop=("sub",)),
        oauth.token(now=clock(), drop=("iss",)),
        oauth.token(now=clock(), drop=("aud",)),
    ]
    for bad in cases:
        with pytest.raises(AuthError) as raised:
            verifier.verify(bad)
        assert raised.value.kind == "invalid"


def test_expired_token_and_30s_leeway(oauth, clock):
    now = time.time()
    clock.seconds = now
    verifier = oauth.verifier(now=clock)
    within_leeway = oauth.token(now=now, exp_offset=-20)
    assert verifier.verify(within_leeway) == VerifiedClient(name=oauth.CLIENT_ID)

    past_leeway = oauth.token(now=now, exp_offset=-35)
    with pytest.raises(AuthError) as raised:
        verifier.verify(past_leeway)
    assert raised.value.kind == "expired"


def test_wrong_user_is_rejected_with_wrong_user_kind(oauth, clock):
    verifier = oauth.verifier(now=clock)
    token = oauth.token(now=clock(), sub="auth0|someone-else")
    with pytest.raises(AuthError) as raised:
        verifier.verify(token)
    assert raised.value.kind == "wrong_user"


@pytest.mark.parametrize("scope", ["", "openid profile", "mcp:read_extra", None, 123])
def test_missing_scope_is_rejected(oauth, clock, scope):
    verifier = oauth.verifier(now=clock)
    token = oauth.token(now=clock(), scope=scope)
    with pytest.raises(AuthError) as raised:
        verifier.verify(token)
    assert raised.value.kind == "missing_scope"


def test_accepts_scope_among_multiple_scopes(oauth, clock):
    verifier = oauth.verifier(now=clock)
    token = oauth.token(now=clock(), scope="openid mcp:read offline_access")
    assert verifier.verify(token) == VerifiedClient(name=oauth.CLIENT_ID)


def test_jwks_cached_for_one_hour_and_refetches_after_ttl(oauth, clock):
    calls = []
    verifier = oauth.verifier(fetch=lambda url: calls.append(url) or oauth.jwks(), now=clock)
    token = oauth.token(now=time.time())
    assert verifier.verify(token).name == oauth.CLIENT_ID
    clock.seconds += KEYS_VALID_SECONDS - 1
    assert verifier.verify(token).name == oauth.CLIENT_ID
    assert len(calls) == 1
    clock.seconds += 2
    assert verifier.verify(token).name == oauth.CLIENT_ID
    assert len(calls) == 2


def test_unknown_kid_refetches_at_most_every_ten_seconds_and_supports_key_rotation(oauth, clock):
    calls = []
    verifier = oauth.verifier(fetch=lambda url: calls.append(url) or oauth.jwks(), now=clock)
    now = time.time()
    assert verifier.verify(oauth.token(now=now)).name == oauth.CLIENT_ID
    assert len(calls) == 1

    oauth.add_key("key-2")
    rotated = oauth.token(kid="key-2", now=now)
    # Within 10 s of the last look, an unknown kid is refused without hitting Auth0 again
    other = TestOAuth(kid="bogus")
    clock.seconds += 5
    with pytest.raises(AuthError) as raised:
        verifier.verify(other.token(now=now))
    assert raised.value.kind == "invalid"
    assert len(calls) == 1

    # After 10 s, unknown kid triggers one refresh and picks up the rotated key
    clock.seconds += LOOK_AGAIN_SECONDS
    assert verifier.verify(rotated).name == oauth.CLIENT_ID
    assert len(calls) == 2

    # Repeated bogus kids within the next 10 s do not refetch
    for _ in range(5):
        with pytest.raises(AuthError):
            verifier.verify(other.token(now=now))
    assert len(calls) == 2


def test_while_jwks_is_down(oauth, clock):
    state = {"fail": False}
    calls = []

    def fetch(url: str) -> dict:
        calls.append(url)
        if state["fail"]:
            raise OSError("network down")
        return oauth.jwks()

    now = time.time()
    verifier = oauth.verifier(fetch=fetch, now=clock)
    good = oauth.token(now=now)
    assert verifier.verify(good).name == oauth.CLIENT_ID

    state["fail"] = True
    clock.seconds += KEYS_VALID_SECONDS - 1
    assert verifier.verify(good).name == oauth.CLIENT_ID  # cached key still works

    other = TestOAuth(kid="unknown-kid")
    for _ in range(2):
        with pytest.raises(LoginUnavailable) as raised:
            verifier.verify(other.token(now=now))
        assert isinstance(raised.value.__cause__, OSError)
    assert len(calls) == 2  # throttled on second unknown kid

    clock.seconds += 2  # past 1 hour TTL: cached key no longer trusted
    with pytest.raises(LoginUnavailable):
        verifier.verify(good)
    assert len(calls) == 3

    state["fail"] = False
    assert verifier.verify(good).name == oauth.CLIENT_ID


def test_invalid_jwks_payload_raises_login_unavailable(oauth, clock):
    verifier = oauth.verifier(fetch=lambda _url: {"keys": "not-a-list"}, now=clock)
    with pytest.raises(LoginUnavailable) as raised:
        verifier.verify(oauth.token(now=time.time()))
    assert raised.value.__cause__ is not None
    assert oauth.ISSUER not in str(raised.value)


def test_the_default_clock_is_the_wall_clock(oauth, monkeypatch):
    """Lambda freezes the process between requests: wall clock must advance across freezes."""
    now = time.time()
    seconds = [now]
    calls = []
    monkeypatch.setattr(time, "time", lambda: seconds[0])
    verifier = OAuthVerifier(oauth.ISSUER, oauth.AUDIENCE, oauth.SUBJECT,
                             fetch=lambda url: calls.append(url) or oauth.jwks())
    token = oauth.token(now=now)
    assert verifier.verify(token).name == oauth.CLIENT_ID
    seconds[0] += KEYS_VALID_SECONDS + 1
    assert verifier.verify(token).name == oauth.CLIENT_ID
    assert len(calls) == 2


def test_a_clock_set_back_never_extends_cache(oauth, clock):
    calls = []
    clock.seconds = 2_000_000_000.0
    verifier = oauth.verifier(fetch=lambda url: calls.append(url) or oauth.jwks(), now=clock)
    token = oauth.token(now=time.time())
    assert verifier.verify(token).name == oauth.CLIENT_ID
    clock.seconds -= 500
    assert verifier.verify(token).name == oauth.CLIENT_ID
    assert len(calls) == 2


def test_fetch_jwks_reads_json_with_timeout(monkeypatch):
    seen = {}

    class FakeResponse(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_urlopen(request, *, timeout):
        seen["url"] = request.full_url
        seen["accept"] = request.get_header("Accept")
        seen["timeout"] = timeout
        return FakeResponse(json.dumps({"keys": []}).encode())

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    assert fetch_jwks("https://tenant.eu.auth0.com/.well-known/jwks.json") == {"keys": []}
    assert seen == {
        "url": "https://tenant.eu.auth0.com/.well-known/jwks.json",
        "accept": "application/json",
        "timeout": 5,
    }


def test_fetch_jwks_rejects_non_https():
    with pytest.raises(ValueError):
        fetch_jwks("http://tenant.eu.auth0.com/.well-known/jwks.json")
```

- [ ] **Step 4: Run tests to verify they fail**

Run:
```bash
uv run --group cloud pytest tests_cloud/test_server_login.py -v
```
Expected: FAIL (`ImportError: cannot import name 'OAuthVerifier' from 'omni_pilot_cloud.server.login'`).

- [ ] **Step 5: Implement `src/omni_pilot_cloud/server/login.py`**

Replace `src/omni_pilot_cloud/server/login.py` with:

```python
"""OAuth 2.1 JWT verification against the Authorization Server's JWKS.

Nothing from the rest of `server/` is imported here.
"""
from __future__ import annotations

import hmac
import json
import re
import time
import urllib.error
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
    ]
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
        if not isinstance(subject, str) or not hmac.compare_digest(subject, self._allowed_subject):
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
        except (OSError, urllib.error.URLError, ValueError, jwt.PyJWTError) as error:
            failure = error
        self._looked_at = now
        self._failure = failure
        if failure is None:
            self._keys = keys
            self._read_at = now
```

- [ ] **Step 6: Run `test_server_login.py` and verify all tests pass**

Run:
```bash
uv run --group cloud pytest tests_cloud/test_server_login.py -v
```
Expected: ALL PASS.

- [ ] **Step 7: Commit**

```bash
git add pyproject.toml uv.lock src/omni_pilot_cloud/server/login.py tests_cloud/helpers.py tests_cloud/test_server_login.py
git commit -m "Implement OAuth 2.1 RS256 JWT verifier with wall-clock JWKS cache"
```

---

### Task 2: RFC 9728 metadata, OAuth guard in `app.py`, `handler.py`, and HTTP/integration tests

**Files:**
- Modify: `src/omni_pilot_cloud/server/app.py:1-167`
- Modify: `src/omni_pilot_cloud/server/handler.py:1-22`
- Modify: `tests_cloud/helpers.py:647-686` (`gateway_event` accepts `path`)
- Modify: `tests_cloud/test_server_app.py`
- Modify: `tests_cloud/test_integration.py`

**Interfaces:**
- Consumes: `OAuthVerifier`, `AuthError`, `LoginUnavailable`, `VerifiedClient` from `omni_pilot_cloud.server.login`.
- Produces:
  - `app.start(store: Store, verifier: OAuthVerifier, hostname: str, *, folder: Path = Path("/tmp"), now: Callable[[], datetime] = ..., micronutrients: bool = False) -> Callable[[dict, object], dict]`
  - Public metadata routes at `/.well-known/oauth-protected-resource` and `/.well-known/oauth-protected-resource/mcp` (`GET` 200 JSON, `OPTIONS` 204, other methods 405).
  - `handler.py` constructs `OAuthVerifier(os.environ["OAUTH_ISSUER"], f"https://{hostname}/mcp", os.environ["OAUTH_SUBJECT"])` and creates only an S3 boto3 client (no SSM client).

- [ ] **Step 1: Add `path` parameter to `gateway_event` in `tests_cloud/helpers.py`**

Update `gateway_event` in `tests_cloud/helpers.py`:
```python
def gateway_event(body: object, *, token: str | None, version: str, host: str = "mcp.example.com",
                  method: str = "POST", path: str = "/mcp") -> dict:
    """A request as API Gateway sends it (payload format 2.0). `body` is a JSON-RPC message, or any text."""
    headers = {
        "accept": "application/json, text/event-stream", "content-type": "application/json", "host": host,
        "mcp-protocol-version": version, "user-agent": "test-client/1.0", "x-forwarded-proto": "https",
    }
    if token is not None:
        headers["authorization"] = f"Bearer {token}"
    if isinstance(body, dict) and version == "2026-07-28":
        meta = {
            "io.modelcontextprotocol/protocolVersion": version, "io.modelcontextprotocol/clientCapabilities": {},
        }
        body = {**body, "params": {**body.get("params", {}), "_meta": meta}}
        headers["mcp-method"] = body["method"]
        if "name" in body["params"]:
            headers["mcp-name"] = body["params"]["name"]
    route_key = f"ANY {path}" if path == "/mcp" else f"{method} {path}"
    event = {
        "version": "2.0", "routeKey": route_key, "rawPath": path, "rawQueryString": "", "headers": headers,
        "requestContext": {
            "apiId": "made-up", "domainName": host, "domainPrefix": host.partition(".")[0],
            "http": {
                "method": method, "path": path, "protocol": "HTTP/1.1", "sourceIp": "192.0.2.1",
                "userAgent": "test-client/1.0",
            },
            "requestId": "made-up=", "routeKey": route_key, "stage": "$default",
            "time": "05/Jan/2026:12:00:00 +0000", "timeEpoch": 1767614400000,
        },
        "isBase64Encoded": False,
    }
    if body is not None:
        event["body"] = json.dumps(body) if isinstance(body, dict) else body
    return event
```

- [ ] **Step 2: Update `tests_cloud/test_server_app.py` and `tests_cloud/test_integration.py` for OAuth 2.1 and add metadata/challenge tests**

In `tests_cloud/test_server_app.py`:
1. Replace `Tokens`/`fingerprint`/`TOKEN_PATH` imports with `OAuthVerifier` from `omni_pilot_cloud.server.login` and `TestOAuth` from `tests_cloud.helpers` (and `import urllib.request`).
2. Add module-level `OAUTH = TestOAuth()`, `GOOD = OAUTH.token()`, `CLIENT = OAUTH.CLIENT_ID`.
3. Update `start_server(store, folder, *, verifier=None, **options)` to pass `verifier or OAUTH.verifier()`.
4. Update `app` and `switched_on` fixtures (no `ssm` parameter needed), `ask` and `send` defaults (`token=GOOD`), and `"claude"` log expectations to `CLIENT`.
5. Update `test_login` to test:
   - Missing/malformed headers (`None`, `"Bearer"`, `"Bearer  "`, `"Basic x"`, `"GOOD"`) → `401`, `reason="missing"`, `www-authenticate` == `f'Bearer resource_metadata="https://{HOST}/.well-known/oauth-protected-resource/mcp", scope="mcp:read"'`.
   - Invalid JWT (`"Bearer wrong"`, `"Bearer " + GOOD + ",Bearer " + GOOD`, wrong issuer/signature) → `401`, `reason="invalid"`, `www-authenticate` == `f'Bearer error="invalid_token", resource_metadata="https://{HOST}/.well-known/oauth-protected-resource/mcp", scope="mcp:read"'`.
   - Expired JWT → `401`, `reason="expired"`, `www-authenticate` with `error="invalid_token"`.
   - Wrong user (`sub="auth0|other"`) → `403`, `reason="wrong_user"`, NO `www-authenticate` header.
   - Missing scope (`scope="openid"`) → `403`, `reason="missing_scope"`, `www-authenticate` == `f'Bearer error="insufficient_scope", scope="mcp:read", resource_metadata="https://{HOST}/.well-known/oauth-protected-resource/mcp"'`.
   - Valid token (`"Bearer " + GOOD` and `"bearer " + GOOD`) → `200`, `client == CLIENT`.
6. Add `test_protected_resource_metadata` testing both `/.well-known/oauth-protected-resource` and `/.well-known/oauth-protected-resource/mcp`:
   - `GET` without token (even with `host="other.example.com"`) returns `200`, exact JSON `{"resource": f"https://{HOST}/mcp", "authorization_servers": [OAUTH.ISSUER], "scopes_supported": ["mcp:read"], "bearer_methods_supported": ["header"]}`, `cache-control: public, max-age=3600`, CORS headers (`access-control-allow-origin: *`, `access-control-allow-methods: GET, OPTIONS`, `access-control-allow-headers: MCP-Protocol-Version`), log line `{"endpoint": "metadata", "outcome": "answered", ...}` with no `client`/`method`.
   - `OPTIONS` without token returns `204`, empty body, CORS headers, log line `{"endpoint": "metadata", "outcome": "answered", ...}`.
   - `POST` without token returns `405`, `allow: GET, OPTIONS`, log line `{"endpoint": "metadata", "outcome": "rejected", ...}`.
7. Update `test_login_unavailable_is_a_503` to use a failing `fetch` (raising `OSError("PRIVATE-URL")` or `urllib.error.URLError("PRIVATE-URL")`) on `start_server`, asserting `503`, `outcome="unavailable"`, `at` starting with `login.py:`, and `"PRIVATE"` not in log.
8. Update `test_an_error_outside_of_a_tool_is_a_500` to monkeypatch `OAuthVerifier.verify`.
9. Update `test_logs_hold_nothing_private` to check `GOOD`, `OAUTH.SUBJECT`, and `OAUTH.ISSUER` do not appear anywhere in the logged lines.
10. Update `test_the_switch_comes_from_the_environment` and `test_the_entry_starts_from_the_environment`:
    - Set `OAUTH_ISSUER=OAUTH.ISSUER` and `OAUTH_SUBJECT=OAUTH.SUBJECT`.
    - In `test_the_switch_comes_from_the_environment`, monkeypatch `omni_pilot_cloud.server.login.fetch_jwks` to return `OAUTH.jwks()`.
    - In `test_the_entry_starts_from_the_environment`, assert `boto3.client` was called ONLY for `"s3"` with `(2, 5)` and `total_max_attempts == 2` (no `"ssm"` client).

In `tests_cloud/test_integration.py`:
- Replace `TOKEN_PATH`, `Tokens`, `fingerprint` with `TestOAuth` from `tests_cloud.helpers`.
- Use `oauth = TestOAuth()` and `token = oauth.token()` in `test_from_an_upload_to_the_answer`, `test_from_a_shared_export_to_the_answer`, and `new_server`.

- [ ] **Step 3: Run `test_server_app.py` to verify tests fail**

Run:
```bash
uv run --group cloud pytest tests_cloud/test_server_app.py -k "metadata or login" -v
```
Expected: FAIL (`app.py` still expects `Tokens` and has no metadata endpoints).

- [ ] **Step 4: Implement OAuth guard & RFC 9728 metadata in `src/omni_pilot_cloud/server/app.py` and update `src/omni_pilot_cloud/server/handler.py`**

Update `src/omni_pilot_cloud/server/app.py`:
- Import `Response` from `starlette.responses` alongside `JSONResponse`.
- Import `AuthError, LoginUnavailable, OAuthVerifier` from `omni_pilot_cloud.server.login`.
- Define constants:
  ```python
  _METADATA_PATHS = frozenset({
      "/.well-known/oauth-protected-resource",
      "/.well-known/oauth-protected-resource/mcp",
  })
  _METADATA_CORS = {
      "access-control-allow-origin": "*",
      "access-control-allow-methods": "GET, OPTIONS",
      "access-control-allow-headers": "MCP-Protocol-Version",
  }
  ```
- Update `start(store: Store, verifier: OAuthVerifier, hostname: str, *, folder: Path = Path("/tmp"), now: Callable[[], datetime] = lambda: datetime.now(UTC), micronutrients: bool = False) -> Callable[[dict, object], dict]`:
  - Build `metadata_url = f"https://{hostname}/.well-known/oauth-protected-resource/mcp"` and `metadata_body = {"resource": f"https://{hostname}/mcp", "authorization_servers": [verifier.issuer], "scopes_supported": [verifier.required_scope], "bearer_methods_supported": ["header"]}`.
  - Wrap with `Mangum(_guarded(app, verifier, metadata_url, metadata_body), lifespan="off")`.
- Update `_guarded` and add `_metadata_response` and `_refusal`:
  ```python
  def _guarded(app: ASGIApp, verifier: OAuthVerifier, metadata_url: str, metadata_body: dict) -> ASGIApp:
      """Serve public RFC 9728 metadata, and let only verified OAuth tokens reach `app`."""

      async def guarded(scope: Scope, receive: Receive, send: Send) -> None:
          line = seen.get()
          if scope["type"] == "http" and scope.get("path") in _METADATA_PATHS:
              respond: ASGIApp = _metadata_response(scope.get("method", ""), metadata_body, line)
          else:
              respond = _refusal(scope, verifier, metadata_url, line) or app
          await respond(scope, receive, send)

      return guarded


  def _metadata_response(method: str, body: dict, line: dict[str, object]) -> Response:
      line["endpoint"] = "metadata"
      if method == "GET":
          return JSONResponse(body, 200, {**_METADATA_CORS, "cache-control": "public, max-age=3600"})
      if method == "OPTIONS":
          return Response(b"", 204, _METADATA_CORS)
      return _json_error(405, "Method not allowed.", {"allow": "GET, OPTIONS"})


  def _challenge(metadata_url: str, scope: str, *, error: str | None = None) -> str:
      parts = []
      if error is not None:
          parts.append(f'error="{error}"')
      parts.append(f'resource_metadata="{metadata_url}"')
      parts.append(f'scope="{scope}"')
      return "Bearer " + ", ".join(parts)


  def _refusal(scope: Scope, verifier: OAuthVerifier, metadata_url: str,
               line: dict[str, object]) -> JSONResponse | None:
      """The answer for a request that may not go on. None for a verified client, whose name goes into `line`."""
      token = _token(scope)
      if token is None:
          line.update(outcome="refused", reason="missing")
          return _json_error(
              401, "Authentication required.",
              {"www-authenticate": _challenge(metadata_url, verifier.required_scope)},
          )
      try:
          verified = verifier.verify(token)
      except LoginUnavailable as error:
          line.update(outcome="unavailable", **describe(error.__cause__))
          return _json_error(503, "The login keys can't be checked right now. Try again.")
      except AuthError as error:
          line.update(outcome="refused", reason=error.kind)
          if error.kind == "wrong_user":
              return _json_error(403, "Forbidden.")
          if error.kind == "missing_scope":
              return _json_error(
                  403, f"Missing required scope: {verifier.required_scope}.",
                  {"www-authenticate": _challenge(metadata_url, verifier.required_scope, error="insufficient_scope")},
              )
          text = "Token expired." if error.kind == "expired" else "Invalid token."
          return _json_error(
              401, text,
              {"www-authenticate": _challenge(metadata_url, verifier.required_scope, error="invalid_token")},
          )
      line["client"] = verified.name
      return None
  ```
- Note on `handle` line 67: `answer.get("body", "")` is already a string from Mangum (even for `204`, `""`), and `_judged` handles `204` cleanly (`_json_object("")` returns `{}`).

Update `src/omni_pilot_cloud/server/handler.py`:
```python
"""Entry point of the server function. Lambda imports it once per instance, so everything starts here."""
from __future__ import annotations

import os

import boto3
from botocore.config import Config

from omni_pilot_cloud import MICRONUTRIENTS_SETTING
from omni_pilot_cloud.server.app import start
from omni_pilot_cloud.server.login import OAuthVerifier
from omni_pilot_cloud.store import Store


def _client(service: str, read_timeout: int):
    """A client that gives up early enough for an answer within Lambda's 30 seconds."""
    config = Config(connect_timeout=2, read_timeout=read_timeout, retries={"total_max_attempts": 2})
    return boto3.client(service, config=config)


_hostname = os.environ["MCP_HOSTNAME"]
handler = start(
    Store(_client("s3", 5), os.environ["BUCKET"]),
    OAuthVerifier(os.environ["OAUTH_ISSUER"], f"https://{_hostname}/mcp", os.environ["OAUTH_SUBJECT"]),
    _hostname,
    micronutrients=os.environ.get(MICRONUTRIENTS_SETTING) == "on",
)
```

- [ ] **Step 5: Run `test_server_app.py` and `test_integration.py` to verify all pass**

Run:
```bash
uv run --group cloud pytest tests_cloud/test_server_app.py tests_cloud/test_integration.py -v
```
Expected: ALL PASS.

- [ ] **Step 6: Commit**

```bash
git add src/omni_pilot_cloud/server/app.py src/omni_pilot_cloud/server/handler.py tests_cloud/helpers.py tests_cloud/test_server_app.py tests_cloud/test_integration.py
git commit -m "Add RFC 9728 metadata and OAuth 2.1 verification to MCP server"
```

---

### Task 3: Remove static token commands, module, and `TOKEN_PATH`

**Files:**
- Delete: `src/omni_pilot_cloud/mcp_tokens.py`
- Delete: `tests_cloud/test_mcp_tokens.py`
- Modify: `src/omni_pilot_cloud/__init__.py` (remove `TOKEN_PATH`)
- Modify: `src/omni_pilot_cloud/commands.py` (remove `mcp_tokens` import, `mcp-token` and `mcp-token-remove` subcommands)
- Modify: `Makefile` (remove `mcp-token` and `mcp-token-remove` from `.PHONY`, `help`, and rules)
- Modify: `tests_cloud/test_commands.py` (remove `test_the_token_commands_need_a_name` and verify `mcp-token`/`mcp-token-remove` are rejected as unknown commands)

**Interfaces:**
- Consumes: none.
- Produces: clean CLI/Makefile without static token commands; `TOKEN_PATH` removed from `omni_pilot_cloud`.

- [ ] **Step 1: Update `tests_cloud/test_commands.py` to expect removed commands to exit 2**

In `tests_cloud/test_commands.py`, replace `test_the_token_commands_need_a_name`:
```python
@pytest.mark.parametrize("command", ["something-else", "mcp-token", "mcp-token-remove"])
def test_main_needs_a_known_command(capsys, command):
    with pytest.raises(SystemExit) as stopped:
        commands.main([command])
    assert stopped.value.code == 2
```

- [ ] **Step 2: Run `test_commands.py` to verify the new test fails before removal**

Run:
```bash
uv run --group cloud pytest tests_cloud/test_commands.py::test_main_needs_a_known_command -v
```
Expected: FAIL for `mcp-token` and `mcp-token-remove`? Actually `commands.main(["mcp-token"])` exits 2 because `name` is missing — pass `["mcp-token", "claude"]` and `["mcp-token-remove", "claude"]` so the test truly fails until the subcommands are removed!
```python
@pytest.mark.parametrize("argv", [["something-else"], ["mcp-token", "claude"], ["mcp-token-remove", "claude"]])
def test_main_needs_a_known_command(capsys, argv):
    with pytest.raises(SystemExit) as stopped:
        commands.main(argv)
    assert stopped.value.code == 2
```
Run `uv run --group cloud pytest tests_cloud/test_commands.py::test_main_needs_a_known_command -v` and confirm FAIL for `mcp-token` and `mcp-token-remove`.

- [ ] **Step 3: Delete `mcp_tokens.py` and `test_mcp_tokens.py`, and remove references from `__init__.py`, `commands.py`, and `Makefile`**

1. Delete `src/omni_pilot_cloud/mcp_tokens.py` and `tests_cloud/test_mcp_tokens.py`.
2. Remove `TOKEN_PATH = "/omni-pilot/mcp-tokens"  # SSM: one parameter per client below it` from `src/omni_pilot_cloud/__init__.py`.
3. In `src/omni_pilot_cloud/commands.py`:
   - Change line 15 to `from omni_pilot_cloud import BUCKET_NAME, FUNCTION_NAME, REGION, api_keys`.
   - Remove the `for command in ("mcp-token", "mcp-token-remove"):` block and its two `if arguments.command == ...:` branches.
4. In `Makefile`:
   - Remove `mcp-token` and `mcp-token-remove` from `.PHONY`, `help`, and delete their target definitions at lines 87-98.

- [ ] **Step 4: Run the full cloud test suite (`tests_cloud`)**

Run:
```bash
uv run --group cloud pytest tests_cloud -v
```
Expected: ALL PASS with zero remaining references to `TOKEN_PATH` or `mcp_tokens` in `src/` or `tests_cloud/`.

- [ ] **Step 5: Commit**

```bash
git add -A src/omni_pilot_cloud tests_cloud Makefile
git commit -m "Remove static MCP token commands and module"
```

---

### Task 4: Infrastructure, deploy values, and packaging tests (`infra/`)

**Files:**
- Modify: `infra/deploy.env.example`
- Modify: `infra/omni_pilot_infra/deploy_values.py`
- Modify: `infra/app.py`
- Modify: `infra/omni_pilot_infra/server_stack.py`
- Modify: `infra/tests/test_deploy_values.py`
- Modify: `infra/tests/test_server_stack.py`
- Modify: `infra/tests/test_build.py`

**Interfaces:**
- Consumes: `OAUTH_ISSUER` and `OAUTH_SUBJECT` env vars read by `src/omni_pilot_cloud/server/handler.py`; `pyjwt[crypto]` in `pyproject.toml`.
- Produces:
  - `DeployValues(alert_email, mcp_hostname, hosted_zone_id, oauth_issuer, oauth_subject)`
  - `OmniPilotServerStack(..., oauth_issuer: str, oauth_subject: str, ...)` with 5 API Gateway routes, 5 Lambda permissions, 0 SSM IAM permissions, and `OAUTH_ISSUER`/`OAUTH_SUBJECT` env vars.

- [ ] **Step 1: Update `infra/tests/test_deploy_values.py`, `infra/tests/test_server_stack.py`, and `infra/tests/test_build.py`**

1. In `infra/tests/test_deploy_values.py`:
   - Add `ISSUER = "OMNI_PILOT_OAUTH_ISSUER=https://tenant.eu.auth0.com/"` and `SUBJECT = "OMNI_PILOT_OAUTH_SUBJECT=auth0|test-owner"`.
   - Update `VALUES` and all existing parametrized lines to include `ISSUER` and `SUBJECT`.
   - Add tests:
     - `test_the_oauth_issuer_is_normalized`: `https://Tenant.EU.Auth0.com` (uppercase host, no trailing slash) → `https://tenant.eu.auth0.com/`.
     - `test_refuses_an_oauth_issuer_that_cannot_be_right_without_repeating_it`: rejects `http://tenant.eu.auth0.net/`, `https://localhost/`, `https://tenant.eu.auth0.net/?a=1`, `https://tenant.eu.auth0.net/#frag`, `https://user@tenant.eu.auth0.net/`, `https://tenant.eu.auth0.net/extra/path`, `tenant.eu.auth0.net`, `https://bad host.net/` — never repeating the value in the error message.
     - `test_refuses_an_oauth_subject_with_whitespace_without_repeating_it`: rejects `"auth0|has space"`, `"auth0|tab\there"` — never repeating the value.
     - `test_the_example_must_be_filled_in`: checks all five `OMNI_PILOT_*=YOUR_` lines exist in `infra/deploy.env.example`.

2. In `infra/tests/test_server_stack.py`:
   - Remove `TOKEN_PATH` import.
   - Add `ISSUER = "https://tenant.eu.auth0.com/"` and `SUBJECT = "auth0|test-owner"`.
   - Pass `oauth_issuer=ISSUER, oauth_subject=SUBJECT` in `_server_stack`.
   - Update `test_function`: expect `Environment.Variables` to include `"OAUTH_ISSUER": ISSUER, "OAUTH_SUBJECT": SUBJECT`.
   - Update `test_role`: expect `policy["PolicyDocument"]["Statement"]` to have ONLY the single `s3:GetObject` statement (no SSM statement at all!).
   - Update `test_only_these_resources_exist`: `AWS::ApiGatewayV2::Route`: `5`, `AWS::Lambda::Permission`: `5` (all other counts unchanged; `AWS::ApiGatewayV2::Integration` stays `1`).
   - Update `test_only_the_api_may_call_the_function`: assert all 5 `AWS::Lambda::Permission` resources invoke `function` with principal `apigateway.amazonaws.com` and exact `SourceArn` suffixes (`/*/*/mcp`, `/*/*/.well-known/oauth-protected-resource` ×2, `/*/*/.well-known/oauth-protected-resource/mcp` ×2).
   - Update `test_api`: assert sorted route keys are:
     ```python
     [
         "ANY /mcp",
         "GET /.well-known/oauth-protected-resource",
         "GET /.well-known/oauth-protected-resource/mcp",
         "OPTIONS /.well-known/oauth-protected-resource",
         "OPTIONS /.well-known/oauth-protected-resource/mcp",
     ]
     ```
   - Update `test_outputs_have_no_hostname` (or assert none of `"example.com"`, `"auth0"`, `"test-owner"` appear in `json.dumps(outputs)`).

3. In `infra/tests/test_build.py`:
   - Add `"jwt"` and `"cryptography"` to the `"server"` expected packages set in `test_holds_the_function_and_only_what_lambda_lacks`.

- [ ] **Step 2: Run infra unit tests to verify they fail**

Run:
```bash
uv run --group infra pytest infra/tests/test_deploy_values.py infra/tests/test_server_stack.py -v
```
Expected: FAIL.

- [ ] **Step 3: Update `infra/deploy.env.example`, `infra/omni_pilot_infra/deploy_values.py`, `infra/app.py`, and `infra/omni_pilot_infra/server_stack.py`**

1. Append to `infra/deploy.env.example`:
```dotenv

# Auth0 issuer URL for OAuth 2.1 login on the MCP server, such as https://tenant.eu.auth0.com/.
OMNI_PILOT_OAUTH_ISSUER=YOUR_OAUTH_ISSUER

# The single Auth0 user ID (JWT `sub` claim) allowed to call the MCP server, such as auth0|0123456789abcdef.
OMNI_PILOT_OAUTH_SUBJECT=YOUR_OAUTH_SUBJECT
```

2. Update `infra/omni_pilot_infra/deploy_values.py`:
   - Add `oauth_issuer: str` and `oauth_subject: str` to `DeployValues`.
   - Validate `OMNI_PILOT_OAUTH_ISSUER` with `_oauth_issuer`:
     - Parse with `urllib.parse.urlsplit`.
     - Require `scheme == "https"`, no `username`, no `password`, no `query`, no `fragment`, `port is None`, `path in ("", "/")`, and `hostname` matching a domain with at least two labels (`rf"{_PART}(\.{_PART})+"`).
     - Normalize to `f"https://{host.lower()}/"`.
     - On invalid value, raise `DeployValueError` naming `OMNI_PILOT_OAUTH_ISSUER` and an example (`https://tenant.eu.auth0.com/`) without repeating the invalid value.
   - Validate `OMNI_PILOT_OAUTH_SUBJECT` with `_oauth_subject`:
     - Reject any value containing whitespace (`any(ch.isspace() for ch in value)`), raising `DeployValueError` naming `OMNI_PILOT_OAUTH_SUBJECT` without repeating the value.

3. Update `infra/app.py`:
   - Pass `oauth_issuer=values.oauth_issuer` and `oauth_subject=values.oauth_subject` to `OmniPilotServerStack`.

4. Update `infra/omni_pilot_infra/server_stack.py`:
   - Remove `TOKEN_PATH` from the `omni_pilot_cloud` import.
   - Add keyword arguments `oauth_issuer: str` and `oauth_subject: str` to `OmniPilotServerStack.__init__`.
   - Add `"OAUTH_ISSUER": oauth_issuer` and `"OAUTH_SUBJECT": oauth_subject` to `function`'s `environment`.
   - Delete the `ssm:GetParametersByPath` `add_to_role_policy` call.
   - Share one `integration = integrations.HttpLambdaIntegration("ServerIntegration", function)` across:
     ```python
     integration = integrations.HttpLambdaIntegration("ServerIntegration", function)
     api.add_routes(path="/mcp", methods=[apigw.HttpMethod.ANY], integration=integration)
     for metadata_path in ("/.well-known/oauth-protected-resource", "/.well-known/oauth-protected-resource/mcp"):
         api.add_routes(
             path=metadata_path,
             methods=[apigw.HttpMethod.GET, apigw.HttpMethod.OPTIONS],
             integration=integration,
         )
     ```

- [ ] **Step 4: Run all infra tests including `test_build.py`**

Run:
```bash
uv run --group infra pytest infra/tests -v
```
Expected: ALL PASS (including `test_build.py` verifying ARM64 packaging and exact imports!).

- [ ] **Step 5: Commit**

```bash
git add infra/deploy.env.example infra/omni_pilot_infra/deploy_values.py infra/app.py infra/omni_pilot_infra/server_stack.py infra/tests/test_deploy_values.py infra/tests/test_server_stack.py infra/tests/test_build.py
git commit -m "Configure OAuth 2.1 routes, env vars, and drop SSM permission in ServerStack"
```

---

### Task 5: Update `GEMINI.md` and run full verification

**Files:**
- Modify: `GEMINI.md` (update Commands, Cloud backend server section, Infrastructure section, Data flow, Key invariants)
- Modify: `docs/specs/2026-12-29-oauth-mcp-server-design.md` (change `Status: Draft (pending approval)` to `Status: Approved`)

**Interfaces:**
- Consumes: completed code from Tasks 1–4.
- Produces: accurate documentation and verified green test/lint suite.

- [ ] **Step 1: Update `GEMINI.md` and mark spec as Approved**

In `GEMINI.md`:
1. Commands section: remove `make mcp-token` and `make mcp-token-remove`.
2. Commands on the Mac (`commands.py`, `mcp_tokens.py`): remove `mcp_tokens.py` and the `make mcp-token` description.
3. Server section (`handler.py`, `app.py`, `login.py`): document OAuth 2.1 JWT verification (`OAuthVerifier`, RS256, wall-clock JWKS cache 1 h / 10 s refresh throttle, `503` on JWKS outage, `401`/`403` challenges) and public RFC 9728 metadata endpoints (`/.well-known/oauth-protected-resource` and `/.well-known/oauth-protected-resource/mcp`).
4. Infrastructure section (`OmniPilotServer` and private values): note the 5 routes (`ANY /mcp` + `GET`/`OPTIONS` on both metadata paths), read-only S3-only role (no SSM), and `OMNI_PILOT_OAUTH_ISSUER` / `OMNI_PILOT_OAUTH_SUBJECT` in `infra/deploy.env`.
5. Data flow: update `login.Tokens (SSM)` → `login.OAuthVerifier (Auth0 JWKS)`.
6. Key invariants: update `login.Tokens` wall-clock note to `login.OAuthVerifier`.

In `docs/specs/2026-12-29-oauth-mcp-server-design.md`:
- Update `**Status:** Draft (pending approval)` to `**Status:** Approved`.

- [ ] **Step 2: Run full test and lint verification**

Run:
```bash
make test && make test-cloud && make lint
```
Expected: ALL tests pass (`tests/`, `tests_cloud/`, `infra/tests/`) and `ruff check .` exits 0 with zero warnings.

- [ ] **Step 3: Commit**

```bash
git add GEMINI.md docs/specs/2026-12-29-oauth-mcp-server-design.md
git commit -m "Document OAuth 2.1 MCP server login in GEMINI.md and mark spec approved"
```
