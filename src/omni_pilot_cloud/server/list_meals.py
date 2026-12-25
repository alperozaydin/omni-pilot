"""The tool list_meals: every food logged on a day, or on up to 7 days."""
from __future__ import annotations

import sqlite3
from datetime import date
from math import fsum

from omni_pilot_cloud.days import day
from omni_pilot_cloud.server.answer import Notes, ReadableError, Section, Table, write
from omni_pilot_cloud.server.data_age import data_age
from omni_pilot_cloud.server.formats import one_line, whole
from omni_pilot_cloud.server.nutrition import (
    DayLog,
    days_between,
    last_day_with_meals,
    meals_between,
    nearest_days,
)
from omni_pilot_cloud.server.periods import days_of, parse_day, period

MAX_DAYS = 7
PHOTO_LINE = "– as an amount: MacroFactor doesn't store the weight of meals logged from a photo."

_COLUMNS = ("Time", "Food", "Amount", "Calories", "Protein", "Fat", "Carbs")
_FIGURES = ("calories_kcal", "protein_g", "fat_g", "carbs_g")


def list_meals(connection: sqlite3.Connection, start_date: str | None = None, end_date: str | None = None) -> str:
    """Without dates: the latest day with meals. One date: that day."""
    latest = last_day_with_meals(connection)
    if latest is None:
        raise ReadableError("There are no meals in the Health Index yet.", age=data_age(connection, ("nutrition",)))
    asked = _asked(start_date, end_date)
    first, last = asked or (latest, latest)
    if (last - first).days >= MAX_DAYS:
        raise ReadableError(f"list_meals shows at most {MAX_DAYS} days. Choose a shorter period.")

    # Without dates, a newer day could be missing.
    age = data_age(connection, ("nutrition",), first.isoformat(), None if asked is None else last.isoformat())
    days = days_of(first, last)
    logs, meals = days_between(connection, first, last), meals_between(connection, first, last)
    if not meals:
        nearest = " and ".join(day(one) for one in nearest_days(connection, first, last, with_meals=True) if one)
        reasons = "\n".join(_without_meals(one, logs.get(one)) for one in days)
        raise ReadableError(f"{reasons}\nNearest days with meals: {nearest}.", age=age)

    sections = [
        Section(one.isoformat(), [_table(one, logs[one], meals[one]) if one in meals
                                  else _without_meals(one, logs.get(one))])
        for one in days
    ]
    with_photos = {one.isoformat() for one, entries in meals.items() if any(map(_from_a_photo, entries))}
    if with_photos:
        sections[-1].parts.append(PHOTO_LINE)
    return write(sections, age, _notes([section.name for section in sections], with_photos))


def _asked(start_date: str | None, end_date: str | None) -> tuple[date, date] | None:
    if start_date is not None and end_date is not None:
        return period(start_date, end_date, date.max)
    if start_date is not None:
        only = parse_day("start_date", start_date)
    elif end_date is not None:
        only = parse_day("end_date", end_date)
    else:
        return None
    return only, only


def _notes(names: list[str], with_photos: set[str]) -> Notes:
    def sections(left_out: list[str]) -> str:
        listed = ", ".join(left_out)
        if len(left_out) == 1:
            text = f"1 more day doesn't fit in this answer. Ask for it by date: {listed}."
        else:
            text = f"{len(left_out)} more days don't fit in this answer. Ask for each by date: {listed}."
        # The line about photos stands below the last day, which is always among those left out.
        return f"{PHOTO_LINE}\n\n{text}" if with_photos & (set(names) - set(left_out)) else text

    def rows(count: int) -> str:
        """The total is the table's last row, so it is always among those cut off."""
        entries = count - 1
        if entries == 0:
            return "… The total doesn't fit in this answer."
        return f"… {entries} more {'entry' if entries == 1 else 'entries'} and the total don't fit in this answer."

    return Notes(sections, rows)


def _without_meals(one: date, log: DayLog | None) -> str:
    name = day(one.isoformat())
    if log is None:
        return f"{name}: no data"
    if not log.with_food:
        return f"{name}: no food logged"
    return f"{name}: {whole(log.calories_kcal)} kcal logged, but no export has the single foods"


def _from_a_photo(entry: sqlite3.Row) -> bool:
    return bool(entry["weight_is_placeholder"])


def _table(one: date, log: DayLog, entries: list[sqlite3.Row]) -> Table:
    rows = [(entry["time"] and one_line(entry["time"]), one_line(entry["food_name"]), _amount(entry),
             *(whole(entry[figure]) for figure in _FIGURES)) for entry in entries]
    rows.append(("Total", "", "", *(whole(_total(entries, figure)) for figure in _FIGURES)))
    return Table(_COLUMNS, rows, day(one.isoformat()) + (", partly logged" if log.partly_logged else ""))


def _amount(entry: sqlite3.Row) -> str | None:
    if _from_a_photo(entry) or entry["total_weight_g"] is None:
        return None
    return f"{whole(entry['total_weight_g'])} g"


def _total(entries: list[sqlite3.Row], figure: str) -> float | None:
    values = [entry[figure] for entry in entries if entry[figure] is not None]
    return fsum(values) if values else None
