"""S3 access of the cloud code, against moto's fake bucket."""
from datetime import UTC, datetime

import pytest
from botocore.exceptions import ClientError

from omni_pilot_cloud.errors import NotChanged, WriteConflict
from omni_pilot_cloud.store import Store


def test_missing_objects_and_versions_are_none(store):
    store.put("k", b"1")
    assert store.get("nope") is None
    assert store.head("nope") is None
    assert store.get("k", "00000000-0000-0000-0000-000000000000") is None


def test_reads_an_overwritten_version(store):
    old = store._client.put_object(Bucket="omni-pilot-data", Key="k", Body=b"old")["VersionId"]
    store.put("k", b"new")
    assert store.get("k", old).body == b"old"
    assert store.get("k").body == b"new"


def test_an_object_has_the_time_of_its_upload(store):
    before = datetime.now(UTC).replace(microsecond=0)
    store.put("k", b"1")
    uploaded_at = store.get("k").uploaded_at
    assert before <= uploaded_at <= datetime.now(UTC)
    assert store.head("k").uploaded_at == uploaded_at


def test_conditional_writes(store):
    store.put("k", b"1", if_absent=True, metadata={"exported-at": "x"})
    first = store.head("k")
    assert first.metadata == {"exported-at": "x"}
    with pytest.raises(WriteConflict):
        store.put("k", b"2", if_absent=True)
    store.put("k", b"2", if_match=first.etag)
    with pytest.raises(WriteConflict):
        store.put("k", b"3", if_match=first.etag)
    assert store.get("k").body == b"2"


def test_a_simultaneous_write_is_a_conflict_too(store, monkeypatch):
    def refuse(**kwargs):
        raise ClientError({"Error": {"Code": "ConditionalRequestConflict"}}, "PutObject")

    monkeypatch.setattr(store._client, "put_object", refuse)
    with pytest.raises(WriteConflict):
        store.put("k", b"1", if_absent=True)


def test_other_errors_are_not_hidden(store):
    with pytest.raises(ClientError):
        Store(store._client, "another-made-up-bucket").get("k")


def test_no_permission_is_not_a_missing_file(store, monkeypatch):
    def refuse(**kwargs):
        raise ClientError({"Error": {"Code": "403"}}, "HeadObject")

    monkeypatch.setattr(store._client, "head_object", refuse)
    with pytest.raises(ClientError):
        store.head("k")


def test_lists_more_than_one_page(store):
    for n in range(1001):
        store.put(f"a/{n:04}", b"")
    store.put("b/1", b"")
    keys = store.list_keys("a/")
    assert len(keys) == 1001
    assert keys == sorted(keys)


def test_reads_only_if_changed(store):
    store.put("k", b"1")
    etag = store.get("k").etag
    with pytest.raises(NotChanged):
        store.get("k", unless_etag=etag)
    store.put("k", b"2")
    assert store.get("k", unless_etag=etag).body == b"2"
    assert store.get("nope", unless_etag=etag) is None
