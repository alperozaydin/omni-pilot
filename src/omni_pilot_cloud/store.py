"""The S3 calls of both cloud functions, for one bucket."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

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

    def head(self, key: str) -> StoredObject | None:
        """Like `get`, but without the content (`body` is empty)."""
        try:
            response = self._client.head_object(Bucket=self._bucket, Key=key)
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

    def list_keys(self, prefix: str) -> list[str]:
        pages = self._client.get_paginator("list_objects_v2").paginate(Bucket=self._bucket, Prefix=prefix)
        return sorted(item["Key"] for page in pages for item in page.get("Contents", []))
