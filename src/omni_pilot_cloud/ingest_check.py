"""The Ingest Check: process what is missing, store what is still wrong, and email the user when that is new or due."""
from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime
from typing import NamedTuple

from omni_pilot_cloud import STATUS_KEY
from omni_pilot_cloud.days import today_in_berlin
from omni_pilot_cloud.email_text import email_for
from omni_pilot_cloud.errors import IngestError
from omni_pilot_cloud.indexer import reading
from omni_pilot_cloud.open_problems import Problem, Status, read_status, write_status
from omni_pilot_cloud.problems import FROM_INDEX, find
from omni_pilot_cloud.repair import Repaired, repair
from omni_pilot_cloud.store import Store


class Topic:
    """The SNS topic whose subscriber is the user's address."""

    def __init__(self, client, arn: str):
        self._client = client
        self._arn = arn

    def send(self, subject: str, text: str) -> None:
        """Raises IngestError when no address is confirmed: SNS takes the message anyway, and nobody gets it."""
        attributes = self._client.get_topic_attributes(TopicArn=self._arn)["Attributes"]
        if not int(attributes.get("SubscriptionsConfirmed", 0)):
            raise IngestError("no email address is confirmed for the alerts")
        self._client.publish(TopicArn=self._arn, Subject=subject, Message=text)


class Checked(NamedTuple):
    repaired: int
    problems: tuple[Problem, ...]
    emailed: bool


def check(store: Store, topic: Topic, now: datetime) -> Checked:
    """The status is stored before the email is sent, and again after it. So a failed email is sent by the next run.

    It is written without a condition: only this job writes it, and one run is active at a time.
    """
    today = today_in_berlin(now)
    repaired = repair(store, today)
    problems = _find(store, repaired, today)
    store.put(STATUS_KEY, write_status(Status(now, problems)))
    email = email_for(problems, today)
    if email is not None:
        topic.send(email.subject, email.text)
        problems = tuple(replace(one, emailed=today.isoformat()) if one.id in email.named else one for one in problems)
        store.put(STATUS_KEY, write_status(Status(now, problems)))
    return Checked(repaired.count, problems, email is not None)


def _find(store: Store, repaired: Repaired, today: date) -> tuple[Problem, ...]:
    """The open problems, each with the days it was first found and last emailed if the last check had it too."""
    before = {one.id: one for one in _stored(store)}
    if repaired.index_error is None:
        with reading(store) as connection:
            found = find(connection, repaired, today)
    else:  # an old index may still be there, but it doesn't have what is in the archive now
        found = find(None, repaired, today) + [one for one in before.values() if one.kind in FROM_INDEX]
    return tuple(
        replace(one, since=before[one.id].since, emailed=before[one.id].emailed) if one.id in before
        else replace(one, since=today.isoformat()) for one in found)


def _stored(store: Store) -> tuple[Problem, ...]:
    """What the last check found. Nothing when its file is missing or broken."""
    stored = store.get(STATUS_KEY)
    status = None if stored is None else read_status(stored.body)
    return () if status is None else status.problems
