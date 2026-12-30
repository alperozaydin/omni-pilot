"""What is still wrong after the repair, with the texts for the email and for answers. No S3.

The texts end up in an email and in index/status.json. So they never hold a health value, a file name from the phone,
or a name of a food, an exercise or a session. MacroFactor's known columns are named, unknown ones only counted: in a
shifted sheet, a food's name could stand where a column's name belongs.
"""
from __future__ import annotations

import hashlib
import sqlite3
from collections import defaultdict
from collections.abc import Iterable, Sequence
from datetime import date, datetime, timedelta

from omni_pilot.macrofactor import FOOD_LOG_SHEET, QUICK_EXPORT_SHEET
from omni_pilot_cloud import (
    ALIASES_KEY,
    DELETED_INBOX_PREFIX,
    EXPORT_INBOX_PREFIX,
    EXPORTS_PREFIX,
    IN_PLACE,
    RANGES_KEY,
    SUPPLEMENTS_KEY,
)
from omni_pilot_cloud.days import day, day_ranges, ranges, today_in_berlin
from omni_pilot_cloud.jobs import safe_name
from omni_pilot_cloud.open_problems import Affected, Data, Problem, config_problem_id
from omni_pilot_cloud.repair import FailedFile, Repaired
from omni_pilot_cloud.workout_links import STRENGTH_TYPES, why_missing

# The kinds that only the index's content can tell.
FROM_INDEX = frozenset({
    "config_file", "missing_columns", "no_workouts", "missing_data", "no_workout_for", "unknown_columns",
    "unknown_sheets",
})

NO_WORKOUT_DAYS = 5  # from this age of the last Watch Workout on
MISSING_FROM_DAYS = 30  # before that, the next export may still bring the day
EXPORTED_DAYS = 60  # about how far back MacroFactor exports
SESSION_FROM_DAYS = 2  # before that, the Watch Workout may still arrive
_WEEK = 7

_WORKOUT, _EXPORT = "Watch Workout", "MacroFactor export"
_ASK = "Ask Claude Code in the omni-pilot repo to look at it."
_NUTRITION_SHEETS = (FOOD_LOG_SHEET, QUICK_EXPORT_SHEET)
_WITHOUT = {SUPPLEMENTS_KEY: "supplements aren't counted", RANGES_KEY: "there are no targets"}
_STRENGTH = f"activity_type IN ({', '.join('?' * len(STRENGTH_TYPES))})"


def find(connection: sqlite3.Connection | None, repaired: Repaired, today: date,
         food: Sequence[Problem] = ()) -> list[Problem]:
    """All open problems, the worst first. Without an index, only those that don't come from its content.

    `food` are those of food_problems.py, which get their place here.
    """
    arrived = _nutrition_days(connection, today) if connection else set()
    found = [*_index(repaired), *_aliases(repaired)]
    if connection:
        found += _config_files(connection, repaired)
    found += food
    found += _files(repaired, arrived)
    if connection:
        found += [
            *_missing_columns(connection, today), *_no_workouts(connection, today),
            *_missing_data(connection, arrived, today), *_no_workout_for(connection, today),
        ]
    found += _unreadable(repaired, arrived)
    if connection:
        found += _unknown(connection)
    return found


def _index(repaired: Repaired) -> Iterable[Problem]:
    if repaired.index_error is not None:
        yield Problem(
            "index", "index", True, f"The Health Index can't be built: {repaired.index_error}.", _ASK,
            "the Health Index couldn't be updated, so newer data may be missing",
            (Affected("workouts"), Affected("nutrition"), Affected("strength")))


def _aliases(repaired: Repaired) -> Iterable[Problem]:
    for file in repaired.not_indexed:
        if file.key == ALIASES_KEY:
            yield Problem(
                "aliases", "aliases", True,
                f"{ALIASES_KEY} can't be used, so renamed exercises aren't joined: {file.reason}.",
                "Correct the file and upload it again.",
                f"{ALIASES_KEY} is broken, so renamed exercises aren't joined", (Affected("strength"),))


def _config_files(connection: sqlite3.Connection, repaired: Repaired) -> Iterable[Problem]:
    """One problem per file, whatever is wrong with it, so that another mistake in it is no new problem."""
    failed = {file.key: file.reason for file in repaired.not_indexed}
    states = {key: (state, reason) for key, state, reason in connection.execute(
        "SELECT source_key, state, reason FROM config_files")}
    for key, without in _WITHOUT.items():
        state, reason = states[key]
        reason = failed.get(key, reason)  # after an error of S3, the index still has the state from before
        if reason is not None:
            text, what = f"{key} can't be used: {reason}.", f"{key} can't be used"
        elif state == "missing":
            text, what = f"{key} is missing in S3.", f"{key} is missing"
        else:
            continue
        yield Problem(
            config_problem_id(key), "config_file", True, text,
            f"Run `make edit-config NAME={key.removesuffix('.yaml')}` in the omni-pilot repo.",
            f"{what}, so {without}", (Affected("micronutrients"),))


def _files(repaired: Repaired, arrived: set[str]) -> Iterable[Problem]:
    for file in repaired.not_archived:
        if file.key.startswith(DELETED_INBOX_PREFIX):
            uploaded = f"deletion notice uploaded on {day(today_in_berlin(file.uploaded_at).isoformat())}"
            text = f"A {uploaded} can't be carried out: {file.reason}."
            note = (f"a {uploaded} couldn't be carried out, so a workout that was deleted in Apple Health may still "
                    "be here")
            affects = (Affected("workouts"), Affected("strength"))  # on any day: the workout may be years old
        else:
            _, uploaded, affects = _described(file.key, file.uploaded_at, arrived)
            text = f"A {uploaded} can't be copied to the archive: {file.reason}."
            note = _not_processed(uploaded, affects)
        advice = _ASK
        if file.gone_on is not None:
            advice += f"\nS3 deletes its last copy on {day(file.gone_on.isoformat())}."
        yield Problem(
            f"not_archived:{_hash(file.key)}:{file.version_id}", "not_archived", True, text, advice, note, affects)
    for file in repaired.not_indexed:
        if file.key not in IN_PLACE:  # the user's own files and food files have their own texts
            _, uploaded, affects = _described(file.key, file.uploaded_at, arrived)
            yield Problem(
                f"not_indexed:{_hash(file.key)}", "not_indexed", True,
                f"A {uploaded} can't be added to the Health Index: {file.reason}. "
                f"It is safe in the archive as {_archive_name(file)}.", _ASK, _not_processed(uploaded, affects),
                affects)


def _unreadable(repaired: Repaired, arrived: set[str]) -> Iterable[Problem]:
    for file in repaired.unreadable:
        what, uploaded, affects = _described(file.key, file.uploaded_at, arrived)
        yield Problem(
            f"unreadable:{file.key}", "unreadable", False, f"A {uploaded} can't be read.",
            "Export that workout again from My Workouts." if what == _WORKOUT
            else "Share a new export from MacroFactor.",
            f"a {uploaded} can't be read, so it may be missing here" if affects else None, affects)


def _described(key: str, uploaded_at: datetime, arrived: set[str]) -> tuple[str, str, tuple[Affected, ...]]:
    """What the file is, that with its day in Berlin, and what may be missing without it. Its own dates can't be known.

    A Watch Workout is uploaded on its day or the next. An export has what came after the last day of nutrition, until
    a later export brings that too.
    """
    uploaded_on = today_in_berlin(uploaded_at)
    last = uploaded_on.isoformat()
    if key.startswith((EXPORT_INBOX_PREFIX, EXPORTS_PREFIX)) or key.endswith(".xlsx"):
        what, first = _EXPORT, max(arrived, default=None)
        data: tuple[Data, ...] = () if first is not None and first >= last else ("nutrition", "strength")
    else:
        what, first = _WORKOUT, (uploaded_on - timedelta(days=1)).isoformat()
        data = ("workouts", "strength")
    return what, f"{what} uploaded on {day(last)}", tuple(Affected(one, first, last) for one in data)


def _not_processed(uploaded: str, affects: tuple[Affected, ...]) -> str | None:
    return f"a {uploaded} couldn't be processed, so it may be missing here" if affects else None


def _archive_name(file: FailedFile) -> str:
    name = safe_name(file.key)
    return name.get("key") or f"a file with the key hash {name['key_hash']}"


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:8]


def _ago(today: date, days: int) -> str:
    return (today - timedelta(days=days)).isoformat()


def _missing_columns(connection: sqlite3.Connection, today: date) -> Iterable[Problem]:
    """One problem per sheet, from the exports with a day in the last 60 days."""
    names, spans = defaultdict(set), defaultdict(dict)
    for sheet, name, first, last in connection.execute(
            "SELECT sheet, name, first_date, latest_date FROM export_findings "
            "JOIN macrofactor_exports USING (source_key) WHERE kind = 'missing_column' AND latest_date >= ? "
            "ORDER BY sheet, first_date, latest_date", (_ago(today, EXPORTED_DAYS),)):
        names[sheet].add(name)
        spans[sheet][first, last] = None
    for sheet, lacking in names.items():
        data: Data = "nutrition" if sheet in _NUTRITION_SHEETS else "strength"
        yield Problem(
            f"missing_columns:{sheet}:{_hash('|'.join(sorted(lacking)))}", "missing_columns", True,
            f"MacroFactor's sheet {sheet} no longer has: {', '.join(sorted(lacking))}.",
            "Ask Claude Code in the omni-pilot repo to adapt the MacroFactor reader.",
            f"MacroFactor changed its sheet {sheet}, so figures may be missing here",
            tuple(Affected(data, first, last) for first, last in spans[sheet]))


def _no_workouts(connection: sqlite3.Connection, today: date) -> Iterable[Problem]:
    """One dated in the future, by a watch with a wrong clock, doesn't count as the last."""
    last = connection.execute(
        "SELECT MAX(date) FROM watch_workouts WHERE date <= ?", (today.isoformat(),)).fetchone()[0]
    first_missing = None
    if last is None:
        text, note = "No Watch Workout has arrived yet.", "no Watch Workout has arrived yet"
    else:
        age = (today - date.fromisoformat(last)).days
        if age < NO_WORKOUT_DAYS:
            return
        text = f"No Watch Workout has arrived since {day(last)} ({age} days)."
        note = f"no Watch Workout has arrived since {day(last)}, so newer ones may be missing"
        first_missing = (date.fromisoformat(last) + timedelta(days=1)).isoformat()
    yield Problem(
        "no_workouts", "no_workouts", True, text,
        "Nothing, if it was a rest week. Otherwise open My Workouts on the phone and check its upload.", note,
        (Affected("workouts", first_missing), Affected("strength", first_missing)))


def _nutrition_days(connection: sqlite3.Connection, today: date) -> set[str]:
    """The days up to today whose nutrition has arrived, also those without food.

    A day that only has food logged ahead, in an export made before it, is only planned.
    """
    planned = {found for found, in connection.execute(
        "SELECT date FROM (SELECT date, source_key FROM nutrition_values UNION "
        "SELECT date, source_key FROM food_log_days) JOIN macrofactor_exports USING (source_key) "
        "GROUP BY date HAVING MAX(made_on IS NULL OR made_on >= date) = 0")}
    logs = connection.execute("SELECT date FROM daily_nutrition_logs WHERE date <= ?", (today.isoformat(),))
    return {found for found, in logs} - planned


def _missing_data(connection: sqlite3.Connection, arrived: set[str], today: date) -> Iterable[Problem]:
    """One problem for all days together, so that a new day doesn't cause an email every morning."""
    window = [today - timedelta(days=age) for age in range(EXPORTED_DAYS, MISSING_FROM_DAYS - 1, -1)]
    nutrition = [one for one in window if one.isoformat() not in arrived]
    lifted = connection.execute(
        f"SELECT workout_id, date FROM watch_workouts WHERE date BETWEEN ? AND ? AND {_STRENGTH} "
        "AND workout_id NOT IN (SELECT workout_id FROM workout_links)",
        (window[0].isoformat(), window[-1].isoformat(), *STRENGTH_TYPES)).fetchall()
    sets = sorted({date.fromisoformat(on) for workout_id, on in lifted
                   if why_missing(connection, workout_id, on) in ("no_export", "not_reached")})
    days = sorted({*nutrition, *sets})
    if not days:
        return
    text = []
    if nutrition:
        text.append(f"Nutrition is missing for {day_ranges(nutrition)}.")
    if sets:
        text.append(f"Sets are missing for the strength workouts of {day_ranges(sets)}.")
    first = days[0]
    advice = [
        f"Share a MacroFactor export that starts on {day(first.isoformat())} or earlier.",
        f"After {day((first + timedelta(days=EXPORTED_DAYS)).isoformat())}, {day(first.isoformat())} "
        "can no longer be exported.",
    ]
    gone_next_week = [one for one in days if (today - one).days + _WEEK > EXPORTED_DAYS]
    if gone_next_week:
        advice.append(f"This is the last reminder about {day_ranges(gone_next_week)}.")
    yield Problem(
        "missing_data", "missing_data", True, "\n".join(text), "\n".join(advice),
        f"MacroFactor data is missing for {day_ranges(days)}, because no export has brought it",
        tuple(Affected(data, start.isoformat(), end.isoformat())
              for data, missing in (("nutrition", nutrition), ("strength", sets)) for start, end in ranges(missing)))


def _no_workout_for(connection: sqlite3.Connection, today: date) -> Iterable[Problem]:
    """Not when a strength workout of the day is left over too: then both have arrived and only don't fit."""
    for on, count in connection.execute(
            "SELECT date, COUNT(*) FROM strength_sessions AS sessions WHERE date BETWEEN ? AND ? "
            "AND session_key NOT IN (SELECT session_key FROM workout_links) AND NOT EXISTS ("
            f"SELECT 1 FROM watch_workouts AS workouts WHERE workouts.date = sessions.date AND {_STRENGTH} "
            "AND workout_id NOT IN (SELECT workout_id FROM workout_links)) GROUP BY date ORDER BY date",
            (_ago(today, EXPORTED_DAYS), _ago(today, SESSION_FROM_DAYS), *STRENGTH_TYPES)):
        if count == 1:
            what, consequence = f"he Strength Session on {day(on)} has no Watch Workout", "it doesn't count here"
        else:
            what = f"he {count} Strength Sessions on {day(on)} have no Watch Workout"
            consequence = "they don't count here"
        yield Problem(
            f"no_workout_for:{on}", "no_workout_for", False, f"T{what}.",
            "Nothing, if you deleted that workout yourself. Otherwise export it from My Workouts by hand.",
            f"t{what}, so {consequence}",
            (Affected("recordings", on, on),))


def _unknown(connection: sqlite3.Connection) -> Iterable[Problem]:
    advice = "Ask Claude Code in the omni-pilot repo whether they are useful. Everything else was read as usual."
    columns = defaultdict(set)
    for sheet, name in connection.execute(
            "SELECT DISTINCT sheet, name FROM export_findings WHERE kind = 'unknown_column' ORDER BY sheet"):
        columns[sheet].add(name)
    for sheet, names in columns.items():
        yield Problem(
            f"unknown_columns:{sheet}:{_hash('|'.join(sorted(names)))}", "unknown_columns", False,
            f"MacroFactor's sheet {sheet} has {len(names)} column{'' if len(names) == 1 else 's'} "
            "the backend doesn't know.", advice, None)
    sheets = {sheet for sheet, in connection.execute(
        "SELECT DISTINCT sheet FROM export_findings WHERE kind = 'unknown_sheet'")}
    if sheets:
        yield Problem(
            f"unknown_sheets:{_hash('|'.join(sorted(sheets)))}", "unknown_sheets", False,
            f"MacroFactor's export has {len(sheets)} sheet{'' if len(sheets) == 1 else 's'} the backend doesn't know.",
            advice, None)
