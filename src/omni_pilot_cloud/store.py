"""The S3 calls of the ingest function, for one bucket."""
from __future__ import annotations

from dataclasses import dataclass

from botocore.exceptions import ClientError

from omni_pilot_cloud.errors import WriteConflict

_MISSING = {"404", "NoSuchKey", "NoSuchVersion"}
_CONFLICT = {"PreconditionFailed", "ConditionalRequestConflict"}


@dataclass(frozen=True)
class StoredObject:
    body: bytes
    etag: str  # as S3 returned it, quotes included
    metadata: dict[str, str]


def _code(error: ClientError) -> str:
    return error.response.get("Error", {}).get("Code", "")


class Store:
    def __init__(self, client, bucket: str):
        self._client = client
        self._bucket = bucket

    def get(self, key: str, version_id: str | None = None) -> StoredObject | None:
        """Return the object (or one version of it), None when it doesn't exist."""
        version = {"VersionId": version_id} if version_id else {}
        try:
            response = self._client.get_object(Bucket=self._bucket, Key=key, **version)
        except ClientError as error:
            if _code(error) in _MISSING:
                return None
            raise
        return StoredObject(response["Body"].read(), response["ETag"], response["Metadata"])

    def head(self, key: str) -> StoredObject | None:
        """Like `get`, but without the content (`body` is empty)."""
        try:
            response = self._client.head_object(Bucket=self._bucket, Key=key)
        except ClientError as error:
            if _code(error) in _MISSING:
                return None
            raise
        return StoredObject(b"", response["ETag"], response["Metadata"])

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
