"""The S3 calls of both cloud functions, for one bucket."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import NamedTuple

from botocore.exceptions import ClientError

from omni_pilot_cloud.errors import NotChanged, WriteConflict

_MISSING = {"404", "NoSuchKey", "NoSuchVersion"}
_NOT_MODIFIED = {"304", "NotModified"}
_CONFLICT = {"PreconditionFailed", "ConditionalRequestConflict"}


@dataclass(frozen=True)
class StoredObject:
    body: bytes
    etag: str  # as S3 returned it, quotes included
    metadata: dict[str, str]
    uploaded_at: datetime  # when S3 got it


class StoredFile(NamedTuple):
    key: str
    etag: str  # with quotes, as `StoredObject.etag`
    uploaded_at: datetime


class StoredVersion(NamedTuple):
    key: str
    version_id: str
    etag: str
    uploaded_at: datetime
    replaced_at: datetime | None  # when a newer version or a delete marker took its place


def _code(error: ClientError) -> str:
    return error.response.get("Error", {}).get("Code", "")


def _stored(body: bytes, response: dict) -> StoredObject:
    return StoredObject(body, response["ETag"], response["Metadata"], response["LastModified"])


class Store:
    def __init__(self, client, bucket: str):
        self._client = client
        self._bucket = bucket

    def get(self, key: str, version_id: str | None = None, *, unless_etag: str | None = None) -> StoredObject | None:
        """Return the object (or one version of it), None when it doesn't exist.

        Raises NotChanged when `unless_etag` is still the object's ETag.
        """
        conditions = {"VersionId": version_id} if version_id else {}
        if unless_etag is not None:
            conditions["IfNoneMatch"] = unless_etag
        try:
            response = self._client.get_object(Bucket=self._bucket, Key=key, **conditions)
        except ClientError as error:
            code = _code(error)
            if code in _MISSING:
                return None
            if code not in _NOT_MODIFIED:
                raise
        else:
            return _stored(response["Body"].read(), response)
        raise NotChanged("the file in S3 is the version already known")

    def head(self, key: str, version_id: str | None = None) -> StoredObject | None:
        """Like `get`, but without the content (`body` is empty)."""
        version = {"VersionId": version_id} if version_id else {}
        try:
            response = self._client.head_object(Bucket=self._bucket, Key=key, **version)
        except ClientError as error:
            if _code(error) in _MISSING:
                return None
            raise
        return _stored(b"", response)

    def put(
        self,
        key: str,
        body: bytes,
        *,
        if_match: str | None = None,
        if_absent: bool = False,
        metadata: dict[str, str] | None = None,
    ) -> None:
        """Write the object. Raises WriteConflict when S3 refuses because of a condition."""
        conditions = {}
        if if_match is not None:
            conditions["IfMatch"] = if_match
        if if_absent:
            conditions["IfNoneMatch"] = "*"
        try:
            self._client.put_object(Bucket=self._bucket, Key=key, Body=body, Metadata=metadata or {}, **conditions)
        except ClientError as error:
            if _code(error) in _CONFLICT:
                raise WriteConflict("the file in S3 changed at the same time") from None
            raise

    def delete(self, key: str) -> None:
        """Delete the object; S3 keeps it as an old version. No error when it doesn't exist."""
        self._client.delete_object(Bucket=self._bucket, Key=key)

    def list_keys(self, prefix: str) -> list[str]:
        pages = self._client.get_paginator("list_objects_v2").paginate(Bucket=self._bucket, Prefix=prefix)
        return sorted(item["Key"] for page in pages for item in page.get("Contents", []))

    def list_files(self, prefix: str) -> list[StoredFile]:
        """By key, without folders made in the console, whose keys end in "/"."""
        pages = self._client.get_paginator("list_objects_v2").paginate(Bucket=self._bucket, Prefix=prefix)
        return sorted(StoredFile(item["Key"], item["ETag"], item["LastModified"])
                      for page in pages for item in page.get("Contents", []) if not item["Key"].endswith("/"))

    def list_versions(self, prefix: str) -> list[StoredVersion]:
        """Every version S3 still has, also of deleted files: oldest first, without delete markers."""
        pages = self._client.get_paginator("list_object_versions").paginate(Bucket=self._bucket, Prefix=prefix)
        found: list[StoredVersion] = []
        newer: dict[str, datetime] = {}  # by key: when the version listed last was uploaded
        listed, deleted = [], {}
        for page in pages:
            listed += page.get("Versions", [])  # of one key, the newest comes first
            for marker in page.get("DeleteMarkers", []):
                deleted.setdefault(marker["Key"], []).append(marker["LastModified"])
        for item in listed:
            key, uploaded_at = item["Key"], item["LastModified"]
            replaced_at = None
            if not item["IsLatest"]:
                after = [time for time in deleted.get(key, []) if time >= uploaded_at]
                replaced_at = min(after + ([newer[key]] if key in newer else []), default=None)
            newer[key] = uploaded_at
            found.append(StoredVersion(key, item["VersionId"], item["ETag"], uploaded_at, replaced_at))
        # S3's times have no fractions of a second, so versions of one key stay in the order of the listing.
        return sorted(reversed(found), key=lambda version: (version.uploaded_at, version.key))
