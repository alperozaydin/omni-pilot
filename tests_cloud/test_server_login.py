"""OAuth 2.1 JWT verification and wall-clock JWKS caching."""
import http.client
import io
import json
import time
import urllib.request

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec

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


def test_ignores_non_rsa_and_non_rs256_keys_in_jwks(oauth, clock):
    ec_private = ec.generate_private_key(ec.SECP256R1())
    ec_jwk = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(ec_private.public_key()))
    ec_jwk.update({"kid": "ec-1", "use": "sig", "alg": "ES256"})

    oauth.add_key("rsa-512")
    jwks = oauth.jwks()
    for key in jwks["keys"]:
        if key["kid"] == "rsa-512":
            key["alg"] = "RS512"
    jwks["keys"].append(ec_jwk)

    verifier = oauth.verifier(fetch=lambda _url: jwks, now=clock)
    for bad_kid in ("ec-1", "rsa-512"):
        bad_token = jwt.encode(
            {"iss": oauth.ISSUER, "aud": oauth.AUDIENCE, "sub": oauth.SUBJECT,
             "iat": int(clock()), "exp": int(clock()) + 3600, "scope": "mcp:read"},
            oauth._keys["key-1"], algorithm="RS256", headers={"kid": bad_kid},
        )
        with pytest.raises(AuthError) as raised:
            verifier.verify(bad_token)
        assert raised.value.kind == "invalid"

    assert verifier.verify(oauth.token(now=clock())) == VerifiedClient(name=oauth.CLIENT_ID)


@pytest.mark.parametrize("bad_token", [
    "", "not-a-jwt", "a.b.c",
    jwt.encode({"sub": TestOAuth.SUBJECT, "iss": TestOAuth.ISSUER, "aud": TestOAuth.AUDIENCE,
                "iat": int(time.time()), "exp": int(time.time()) + 3600, "scope": "mcp:read"},
               "test-hmac-secret-at-least-32-bytes", algorithm="HS256", headers={"kid": "key-1"}),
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


def test_non_ascii_subject_compares_without_type_error(oauth, clock):
    verifier = oauth.verifier(now=clock)
    non_ascii_token = oauth.token(now=clock(), sub="auth0|üser")
    with pytest.raises(AuthError) as raised:
        verifier.verify(non_ascii_token)
    assert raised.value.kind == "wrong_user"

    unicode_oauth = TestOAuth(subject="auth0|üser")
    unicode_verifier = unicode_oauth.verifier(now=clock)
    assert unicode_verifier.verify(unicode_oauth.token(now=clock())) == VerifiedClient(name=unicode_oauth.CLIENT_ID)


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


def test_http_exception_raises_login_unavailable(oauth, clock):
    def fail(_url: str) -> dict:
        raise http.client.BadStatusLine("malformed status line")

    verifier = oauth.verifier(fetch=fail, now=clock)
    with pytest.raises(LoginUnavailable) as raised:
        verifier.verify(oauth.token(now=clock()))
    assert isinstance(raised.value.__cause__, http.client.HTTPException)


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
