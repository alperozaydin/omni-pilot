"""The Ingest Check: process what is missing, look up the foods without nutrients, store what is still wrong, and email
the user when that is new or due."""
from __future__ import annotations

import sqlite3
from dataclasses import replace
from datetime import date, datetime
from typing import NamedTuple

from omni_pilot_cloud import STATUS_KEY
from omni_pilot_cloud.days import today_in_berlin
from omni_pilot_cloud.email_text import email_for
from omni_pilot_cloud.errors import IngestError
from omni_pilot_cloud.food_lookup import Lookups
from omni_pilot_cloud.food_problems import FoodProblems, find_food_problems
from omni_pilot_cloud.indexer import reading
from omni_pilot_cloud.jobs import LookupRun, run_lookups
from omni_pilot_cloud.open_problems import FOOD_KINDS, Problem, Status, read_status, write_status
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


def check(store: Store, topic: Topic, now: datetime, lookups: Lookups | None = None) -> Checked:
    """Without `lookups`, the switch is off: no food is looked up, and nothing about foods is a problem.

    Failed lookups are problems, not errors, and neither is a crash of the lookup step.
    The status is stored before the email is sent, and again after it. So a failed email is sent by the next run.

    It is written without a condition: only this job writes it, and one run is active at a time. The mornings are
    counted by day, so that a run after a failed email doesn't count the same one again.
    """
    today = today_in_berlin(now)
    repaired = repair(store, today)
    # Without an index there is nothing to tell which foods were logged.
    run = run_lookups(store, lookups) if lookups is not None and repaired.index_error is None else None
    status = _find(store, repaired, run, lookups is not None, now)
    problems = status.problems
    store.put(STATUS_KEY, write_status(status))
    email = email_for(problems, today)
    if email is not None:
        topic.send(email.subject, email.text)
        problems = tuple(replace(one, emailed=today.isoformat()) if one.id in email.named else one for one in problems)
        store.put(STATUS_KEY, write_status(replace(status, problems=problems)))
    return Checked(repaired.count, problems, email is not None)


def _find(store: Store, repaired: Repaired, run: LookupRun | None, switched_on: bool, now: datetime) -> Status:
    """The open problems, each with the days it was first found and last emailed if the last check had it too, and the
    mornings counted."""
    today = today_in_berlin(now)
    last = _stored(store)
    before = {one.id: one for one in last.problems} if last else {}
    if repaired.index_error is None:
        with reading(store) as connection:
            food = _food_problems(connection, repaired, run, switched_on, last, today)
            found = find(connection, repaired, today, food.problems)
    else:  # an old index may still be there, but it doesn't have what is in the archive now
        food = _food_problems(None, repaired, run, switched_on, last, today)
        found = find(None, repaired, today, food.problems) + [
            one for one in before.values() if one.kind in FROM_INDEX]
    problems = tuple(
        replace(one, since=before[one.id].since, emailed=before[one.id].emailed) if one.id in before
        else replace(one, since=today.isoformat()) for one in found)
    return Status(now, problems, food.failing, food.crashed)


def _food_problems(connection: sqlite3.Connection | None, repaired: Repaired, run: LookupRun | None, switched_on: bool,
                   last: Status | None, today: date) -> FoodProblems:
    """Without an index, they stay as they were."""
    if not switched_on or (last is None and connection is None):
        return FoodProblems([], {}, None)
    if connection is None or run is None:
        return FoodProblems([one for one in last.problems if one.kind in FOOD_KINDS], last.failing, last.crashed)
    return find_food_problems(connection, repaired, run, last, today)


def _stored(store: Store) -> Status | None:
    """What the last check found. None when its file is missing or broken."""
    stored = store.get(STATUS_KEY)
    return None if stored is None else read_status(stored.body)
