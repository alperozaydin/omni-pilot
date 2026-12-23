"""The server's current copy of the Health Index."""
import sqlite3
from contextlib import closing
from unittest.mock import Mock

import pytest
from botocore.exceptions import EndpointConnectionError

from omni_pilot_cloud import INDEX_KEY, health_index
from omni_pilot_cloud.errors import NotChanged
from omni_pilot_cloud.server.answer import ReadableError
from omni_pilot_cloud.server.index_copy import IndexCopy, read_object
from tests_cloud.helpers import index_file_of, s3_error, simple_document


def ids(copy):
    with copy.open() as connection:
        return [row["workout_id"] for row in connection.execute("SELECT workout_id FROM watch_workouts")]


def old_schema(tmp_path):
    path = tmp_path / "old-schema.sqlite"
    path.write_bytes(index_file_of(tmp_path, simple_document("A")))
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("UPDATE index_meta SET value = '0' WHERE key = 'schema_version'")
    return path.read_bytes()


def fail_with(store, monkeypatch, problem, tmp_path):
    """Make S3 answer with `problem`: absent, a stored body, or an exception."""
    if problem == "absent":
        monkeypatch.setattr(store, "get", Mock(return_value=None))
    elif problem == "schema 0":
        store.put(INDEX_KEY, old_schema(tmp_path))
    elif isinstance(problem, bytes):
        store.put(INDEX_KEY, problem)
    else:
        monkeypatch.setattr(store, "get", Mock(side_effect=problem))


PROBLEMS = [
    ("absent", "missing"), (s3_error("AccessDenied"), "missing"), (b"broken", "outdated"), ("schema 0", "outdated"),
    (s3_error("SlowDown"), "unreachable"), (EndpointConnectionError(endpoint_url="x"), "unreachable"),
]


def test_sees_a_new_index_at_the_next_call_and_downloads_it_once(store, tmp_path, monkeypatch):
    store.put(INDEX_KEY, index_file_of(tmp_path, simple_document("A")))
    copy = IndexCopy(store, tmp_path / "copy")
    assert ids(copy) == ["A"]
    checks = Mock(wraps=health_index.open_current)
    monkeypatch.setattr(health_index, "open_current", checks)
    assert ids(copy) == ["A"] and checks.call_count == 0
    store.put(INDEX_KEY, index_file_of(tmp_path, simple_document("B")))
    assert ids(copy) == ["B"] and checks.call_count == 1


def test_the_copy_is_read_only(store, tmp_path):
    store.put(INDEX_KEY, index_file_of(tmp_path, simple_document("A")))
    with IndexCopy(store, tmp_path / "copy").open() as connection:
        with pytest.raises(sqlite3.OperationalError):
            connection.execute("DELETE FROM watch_workouts")


def test_each_open_has_a_connection_of_its_own_that_is_closed_at_the_end(store, tmp_path):
    store.put(INDEX_KEY, index_file_of(tmp_path, simple_document("A")))
    copy = IndexCopy(store, tmp_path / "copy")
    with copy.open() as first, copy.open() as second:
        assert first is not second
    with pytest.raises(sqlite3.ProgrammingError):
        first.execute("SELECT 1")


@pytest.mark.parametrize(("problem", "reason"), PROBLEMS)
def test_problems_are_readable(store, tmp_path, monkeypatch, problem, reason):
    fail_with(store, monkeypatch, problem, tmp_path)
    with pytest.raises(ReadableError) as raised:
        IndexCopy(store, tmp_path / "copy").open().__enter__()
    assert raised.value.reason == reason
    assert "made up" not in str(raised.value) and "AccessDenied" not in str(raised.value)


@pytest.mark.parametrize(("problem", "reason"), PROBLEMS)
def test_never_answers_from_an_old_copy(store, tmp_path, monkeypatch, problem, reason):
    store.put(INDEX_KEY, index_file_of(tmp_path, simple_document("A")))
    copy = IndexCopy(store, tmp_path / "copy")
    assert ids(copy) == ["A"]
    real_get = store.get
    fail_with(store, monkeypatch, problem, tmp_path)
    with pytest.raises(ReadableError) as raised:
        ids(copy)
    assert raised.value.reason == reason
    monkeypatch.setattr(store, "get", real_get)
    store.put(INDEX_KEY, index_file_of(tmp_path, simple_document("C")))
    assert ids(copy) == ["C"]


def test_a_broken_download_leaves_no_file_behind_and_the_etag_unknown(store, tmp_path):
    store.put(INDEX_KEY, b"broken")
    folder = tmp_path / "copy"
    with pytest.raises(ReadableError):
        IndexCopy(store, folder).open().__enter__()
    assert list(folder.iterdir()) == []


def test_read_object(store):
    store.put("some/key", b"body")
    assert read_object(store, "some/key").body == b"body"
    assert read_object(store, "some/other") is None


def test_read_object_passes_on_not_changed(store):
    store.put("some/key", b"body")
    etag = store.get("some/key").etag
    with pytest.raises(NotChanged):
        read_object(store, "some/key", unless_etag=etag)


def test_read_object_for_a_forbidden_object_is_none_and_other_errors_are_readable(store, monkeypatch):
    monkeypatch.setattr(store, "get", Mock(side_effect=s3_error("AccessDenied")))
    assert read_object(store, "k") is None
    monkeypatch.setattr(store, "get", Mock(side_effect=s3_error("InternalError")))
    with pytest.raises(ReadableError) as raised:
        read_object(store, "k")
    assert raised.value.reason == "unreachable"
