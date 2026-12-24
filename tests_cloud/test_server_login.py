"""Who a bearer token belongs to, against moto's fake SSM."""
import time

import pytest
from botocore.exceptions import ClientError

from omni_pilot_cloud import TOKEN_PATH
from omni_pilot_cloud.server.login import LoginUnavailable, Tokens, fingerprint


class Clock:
    def __init__(self):
        self.seconds = 0.0

    def __call__(self):
        return self.seconds


def add_client(ssm, name, token):
    ssm.put_parameter(Name=f"{TOKEN_PATH}/{name}", Value=fingerprint(token), Type="SecureString")


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def looks(ssm):
    """The calls the client has made to list the tokens."""
    calls = []
    ssm.meta.events.register("before-call.ssm.GetParametersByPath", lambda **kwargs: calls.append(1))
    return calls


@pytest.fixture
def down(ssm):
    """Switch for making every SSM call fail."""
    state = {"fail": False}

    def maybe_fail(**kwargs):
        if state["fail"]:
            raise ClientError({"Error": {"Code": "ThrottlingException"}}, "GetParametersByPath")

    ssm.meta.events.register("before-call.ssm.GetParametersByPath", maybe_fail)
    return state


def test_known_and_unknown_tokens(ssm, clock):
    add_client(ssm, "claude", "secret-1")
    add_client(ssm, "other", "secret-2")
    tokens = Tokens(ssm, now=clock)
    assert tokens.client_of("secret-1") == "claude"
    assert tokens.client_of("secret-2") == "other"
    assert tokens.client_of("secret-3") is None
    assert tokens.client_of("") is None


def test_an_empty_token_does_not_ask_ssm(ssm, clock, looks):
    assert Tokens(ssm, now=clock).client_of("") is None
    assert looks == []


def test_a_new_token_works_at_once(ssm, clock):
    add_client(ssm, "claude", "secret-1")
    tokens = Tokens(ssm, now=clock)
    assert tokens.client_of("secret-1") == "claude"
    add_client(ssm, "new", "secret-2")
    clock.seconds = 10
    assert tokens.client_of("secret-2") == "new"


def test_a_removed_token_stops_after_five_minutes(ssm, clock):
    add_client(ssm, "claude", "secret-1")
    tokens = Tokens(ssm, now=clock)
    assert tokens.client_of("secret-1") == "claude"
    ssm.delete_parameter(Name=f"{TOKEN_PATH}/claude")
    clock.seconds = 299
    assert tokens.client_of("secret-1") == "claude"
    clock.seconds = 301
    assert tokens.client_of("secret-1") is None


def test_wrong_tokens_cause_one_look_in_ten_seconds(ssm, clock, looks):
    add_client(ssm, "claude", "secret-1")
    tokens = Tokens(ssm, now=clock)
    assert tokens.client_of("secret-1") == "claude"
    assert len(looks) == 1
    clock.seconds = 20
    assert [tokens.client_of(f"wrong-{number}") for number in range(20)] == [None] * 20
    assert len(looks) == 2
    clock.seconds = 31
    assert tokens.client_of("wrong") is None
    assert len(looks) == 3


def test_reads_every_page(ssm, clock):
    for number in range(11):
        add_client(ssm, f"client-{number}", f"secret-{number}")
    tokens = Tokens(ssm, now=clock)
    assert [tokens.client_of(f"secret-{number}") for number in range(11)] == [f"client-{n}" for n in range(11)]


def test_while_ssm_is_down(ssm, clock, looks, down):
    add_client(ssm, "claude", "secret-1")
    tokens = Tokens(ssm, now=clock)
    assert tokens.client_of("secret-1") == "claude"
    down["fail"] = True
    clock.seconds = 299
    assert tokens.client_of("secret-1") == "claude"
    for _ in range(2):
        with pytest.raises(LoginUnavailable) as raised:
            tokens.client_of("unknown")
        assert isinstance(raised.value.__cause__, ClientError)
    assert len(looks) == 2  # the second unknown token was not looked up again
    assert tokens.client_of("secret-1") == "claude"
    clock.seconds = 301
    with pytest.raises(LoginUnavailable):
        tokens.client_of("secret-1")
    down["fail"] = False
    assert tokens.client_of("secret-1") == "claude"


def test_an_old_list_is_read_again_on_every_request_until_it_works(ssm, clock, looks, down):
    add_client(ssm, "claude", "secret-1")
    tokens = Tokens(ssm, now=clock)
    tokens.client_of("secret-1")
    down["fail"] = True
    clock.seconds = 301
    before = len(looks)
    for _ in range(3):
        with pytest.raises(LoginUnavailable):
            tokens.client_of("secret-1")
    assert len(looks) == before + 3


def test_the_error_text_has_nothing_from_ssm_or_the_token(ssm, clock, down):
    tokens = Tokens(ssm, now=clock)
    down["fail"] = True
    with pytest.raises(LoginUnavailable) as raised:
        tokens.client_of("secret-1")
    assert "secret-1" not in str(raised.value)
    assert fingerprint("secret-1") not in str(raised.value)
    assert "Throttling" not in str(raised.value)


def test_a_connection_error_is_unavailable_too(ssm, clock):
    from botocore.exceptions import EndpointConnectionError

    def refuse(**kwargs):
        raise EndpointConnectionError(endpoint_url="https://ssm.example.com")

    ssm.meta.events.register("before-call.ssm.GetParametersByPath", refuse)
    with pytest.raises(LoginUnavailable) as raised:
        Tokens(ssm, now=clock).client_of("secret-1")
    assert isinstance(raised.value.__cause__, EndpointConnectionError)


def test_the_fingerprint_is_sha256_hex():
    assert fingerprint("abc") == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"


def test_the_default_clock_is_the_wall_clock(ssm, monkeypatch):
    """Lambda freezes the process between requests: a clock that stops with it would keep a removed token alive."""
    add_client(ssm, "claude", "secret-1")
    seconds = [time.time()]
    monkeypatch.setattr(time, "time", lambda: seconds[0])
    tokens = Tokens(ssm)
    assert tokens.client_of("secret-1") == "claude"
    ssm.delete_parameter(Name=f"{TOKEN_PATH}/claude")
    seconds[0] += 301
    assert tokens.client_of("secret-1") is None


def test_a_clock_set_back_never_extends_the_list(ssm, clock, looks):
    add_client(ssm, "claude", "secret-1")
    clock.seconds = 1000
    tokens = Tokens(ssm, now=clock)
    assert tokens.client_of("secret-1") == "claude"
    ssm.delete_parameter(Name=f"{TOKEN_PATH}/claude")
    clock.seconds = 500
    assert tokens.client_of("secret-1") is None  # the list is outdated, so it was read again
    assert len(looks) == 2


def test_a_clock_set_back_looks_again_for_an_unknown_token(ssm, clock, looks, down):
    clock.seconds = 1000
    tokens = Tokens(ssm, now=clock)
    assert tokens.client_of("secret-1") is None
    down["fail"] = True
    clock.seconds = 1020
    with pytest.raises(LoginUnavailable):
        tokens.client_of("secret-1")
    down["fail"] = False
    add_client(ssm, "claude", "secret-1")
    clock.seconds = 1015  # the list from 1000 is valid, but the last look is 5 s in the future, not 5 s ago
    assert tokens.client_of("secret-1") == "claude"
    assert len(looks) == 3


def test_a_failure_on_the_second_page(ssm, clock, looks):
    for number in range(11):
        add_client(ssm, f"client-{number}", f"secret-{number}")
    tokens = Tokens(ssm, now=clock)
    assert tokens.client_of("secret-10") == "client-10"
    pages = []

    def fail_second_page(**kwargs):
        pages.append(1)
        if len(pages) == 2:
            raise ClientError({"Error": {"Code": "ThrottlingException"}}, "GetParametersByPath")

    ssm.meta.events.register("before-call.ssm.GetParametersByPath", fail_second_page)
    clock.seconds = 20
    with pytest.raises(LoginUnavailable):
        tokens.client_of("unknown")
    assert [tokens.client_of(f"secret-{number}") for number in range(11)] == [f"client-{n}" for n in range(11)]


def test_an_answer_without_parameters_leaves_no_wrong_state(ssm, clock, looks):
    add_client(ssm, "claude", "secret-1")
    tokens = Tokens(ssm, now=clock)
    assert tokens.client_of("secret-1") == "claude"
    ssm.meta.events.register("after-call.ssm.GetParametersByPath", lambda parsed, **kwargs: parsed.pop("Parameters"))
    clock.seconds = 20
    with pytest.raises(KeyError):
        tokens.client_of("unknown")
    with pytest.raises(KeyError):  # not None: the next request looks again
        tokens.client_of("unknown")
    assert len(looks) == 3
