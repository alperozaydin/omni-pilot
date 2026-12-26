"""The command `analyze`, for `make analyze-cloud`: look up new foods, then analyze the archived history.

Whatever fails in the lookups is part of the answer and doesn't stop the figures. A refusal is an answer too, because
its text can name dates, and Lambda logs the text of an error.
"""
from __future__ import annotations

import sqlite3
from datetime import date
from typing import NamedTuple, TypedDict

from omni_pilot_cloud.food_lookup import KeyTrouble, Lookups
from omni_pilot_cloud.full_analysis import FullAnalysis, full_analysis
from omni_pilot_cloud.indexer import reading
from omni_pilot_cloud.jobs import LookupRun, run_lookups
from omni_pilot_cloud.micronutrients import NoFigures
from omni_pilot_cloud.store import Store

_SWITCHED_OFF = "The analysis in the cloud is switched off: MICRONUTRIENTS_SWITCHED_ON in infra/app.py is False."
_NO_INDEX = "The Health Index has to be rebuilt: run make rebuild-index."


class LookupTrouble(TypedDict):
    """What is known about failed lookups, of all logged foods."""

    failed: int
    stopped: str | None  # as in LookedUp
    broken: list[str]  # why food files can't be used, each beginning with the file's name if it is known
    usda_key: KeyTrouble | None
    gemini_key: KeyTrouble | None
    gone: list[str]  # names of the recipes with a USDA ID that USDA doesn't have
    error: str | None  # why the step crashed. When that was before it had a result, only this and `broken` are known


class Answer(TypedDict):
    analysis: FullAnalysis | None
    refused: str | None  # why there are no figures
    lookups: LookupTrouble | None  # None when nothing was looked up because of the switch


class Analyzed(NamedTuple):
    answer: Answer
    reason: str | None  # of a refusal, a fixed word for the log


def analyze(store: Store, lookups: Lookups | None, first: date | None, last: date) -> Analyzed:
    """All nutrients up to `last`, or over the days from `first` to `last`. Without `lookups`, the switch is off."""
    if lookups is None:
        return Analyzed(Answer(analysis=None, refused=_SWITCHED_OFF, lookups=None), "switched_off")
    run = run_lookups(store, lookups)
    analysis = refused = reason = None
    with reading(store) as connection:  # after the step, which builds an index that is missing or outdated
        if connection is None:
            refused, reason = _NO_INDEX, "no_index"
        else:
            connection.row_factory = sqlite3.Row
            try:
                analysis = full_analysis(connection, first, last)
            except NoFigures as error:
                refused, reason = str(error), error.reason
        trouble = _trouble(run, connection)
    return Analyzed(Answer(analysis=analysis, refused=refused, lookups=trouble), reason)


def _trouble(run: LookupRun, connection: sqlite3.Connection | None) -> LookupTrouble:
    found = run.found
    return LookupTrouble(
        failed=found.failed if found else 0,
        stopped=found.stopped if found else None,
        broken=_broken(connection) or ([found.broken] if found and found.broken else []),
        usda_key=found.usda_key if found else None,
        gemini_key=found.gemini_key if found else None,
        gone=[recipe.name for recipe in found.gone] if found else [],
        error=run.error,
    )


def _broken(connection: sqlite3.Connection | None) -> list[str]:
    """From the index, because only that knows what SQLite refuses. Then all files have the same reason."""
    if connection is None:
        return []
    rows = connection.execute("SELECT reason FROM food_files WHERE state = 'invalid' ORDER BY rowid")
    return list(dict.fromkeys(row["reason"] for row in rows))
