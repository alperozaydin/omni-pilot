"""What the stack tests share: looking into a synthesized template."""
from __future__ import annotations

from omni_pilot_infra.data_stack import BUCKET_NAME


def objects(name: str) -> dict:
    """The ARN of the objects `name` in the data bucket, as the template writes it."""
    return {"Fn::Join": ["", ["arn:", {"Ref": "AWS::Partition"}, f":s3:::{BUCKET_NAME}/{name}"]]}


def as_list(value):
    return value if isinstance(value, list) else [value]


def resources(template, kind: str) -> dict[str, dict]:
    return {name: item["Properties"] for name, item in template.find_resources(kind).items()}


def only(template, kind: str) -> tuple[str, dict]:
    [found] = resources(template, kind).items()
    return found
