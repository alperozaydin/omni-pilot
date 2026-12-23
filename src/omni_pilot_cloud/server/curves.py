"""The calculations behind the curves of get_workout_series. Pure functions, no I/O."""
from __future__ import annotations

import math
from bisect import bisect_left, bisect_right
from collections.abc import Sequence
from dataclasses import dataclass

Span = tuple[float, float]  # seconds since the start, pauses included; the end is not part of it

MAX_ROWS = 120
_ROW_LENGTHS = (10, 15, 20, 30, 60, 120, 180, 300, 600, 900, 1800)
_PAUSE_EVENTS = (("pause", "resume"), ("motionPaused", "motionResumed"))


@dataclass(frozen=True)
class Sample:
    """`value` over `duration` seconds from `t` on; a duration of 0 is a value at one moment."""

    t: float
    duration: float
    value: float


def row_length(seconds: float) -> int:
    """The shortest row length that gives at most 120 rows. Above 60 hours there are more."""
    return next((length for length in _ROW_LENGTHS if math.ceil(seconds / length) <= MAX_ROWS), _ROW_LENGTHS[-1])


def rows(start: float, end: float, length: int) -> list[Span]:
    """Rows of `length` seconds from `start`; the last one may be shorter."""
    return [(start + number * length, min(start + (number + 1) * length, end))
            for number in range(max(math.ceil((end - start) / length), 0))]


def pauses(events: list[dict], elapsed: float) -> list[Span]:
    """The watch app's rule: pause to resume, motionPaused to motionResumed, joined. An open one ends at `elapsed`."""
    spans: list[Span] = []
    for begin, finish in _PAUSE_EVENTS:
        open_since = None
        for event in _timed(events, {begin, finish}):
            if event["type"] == begin and open_since is None:
                open_since = event["t"]
            elif event["type"] == finish and open_since is not None:
                spans.append((open_since, event["t"]))
                open_since = None
        if open_since is not None:
            spans.append((open_since, elapsed))
    joined: list[Span] = []
    for begin_t, end_t in sorted(spans):
        if joined and begin_t <= joined[-1][1]:
            joined[-1] = (joined[-1][0], max(joined[-1][1], end_t))
        else:
            joined.append((begin_t, end_t))
    return [(a, min(b, elapsed)) for a, b in joined if a < min(b, elapsed)]


def _timed(events: list[dict], kinds: set[str]) -> list[dict]:
    found = [{"type": event["type"], "t": _finite(event.get("t"))} for event in events
             if isinstance(event, dict) and event.get("type") in kinds]
    return sorted((event for event in found if event["t"] is not None), key=lambda event: event["t"])


def active_seconds(span: Span, pauses: list[Span]) -> float:
    """Seconds of the span that are not paused. `pauses` are joined, so none overlaps another."""
    paused = sum(max(0.0, min(span[1], end) - max(span[0], begin)) for begin, end in pauses)
    return span[1] - span[0] - paused


def samples(series: dict) -> list[Sample]:
    """The samples of a series in the file, found by column name and in order of time. Odd rows are skipped."""
    fields, data = series.get("fields"), series.get("data")
    if not isinstance(fields, list) or not isinstance(data, list):
        return []
    place = {name: fields.index(name) for name in ("t", "duration", "value") if name in fields}
    if "t" not in place or "value" not in place:
        return []
    width = max(place.values()) + 1
    found = []
    for row in data:
        if not isinstance(row, list) or len(row) < width:
            continue
        t, value = _finite(row[place["t"]]), _finite(row[place["value"]])
        duration = _finite(row[place["duration"]]) if "duration" in place else 0.0
        if t is not None and value is not None and duration is not None and duration >= 0:
            found.append(Sample(t, duration, value))
    return sorted(found, key=lambda sample: sample.t)


def _finite(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) else None


def means(samples: list[Sample], rows: list[Span]) -> list[float | None]:
    """The mean value of the samples that start in each row; None without any."""
    ordered = sorted(samples, key=lambda sample: sample.t)
    starts = [sample.t for sample in ordered]
    result: list[float | None] = []
    for begin, end in rows:
        inside = ordered[bisect_left(starts, begin):bisect_left(starts, end)]
        result.append(sum(sample.value for sample in inside) / len(inside) if inside else None)
    return result


def amounts(samples: list[Sample], rows: list[Span], pauses: Sequence[Span] = ()) -> list[float | None]:
    """The amount in each row, spread over the active time of its sample. `pauses` are joined, as `pauses()` gives them.

    A sample's share of a row is the row's active seconds of the sample over the sample's active seconds. A sample
    inside a pause counts nowhere. None: no sample has active time in the row.
    """
    totals: list[float | None] = [None] * len(rows)
    starts, ends = [row[0] for row in rows], [row[1] for row in rows]
    paused = _PausedTime(pauses)
    for sample in samples:
        number = bisect_right(ends, sample.t)  # the first row that ends after the sample starts
        if sample.duration == 0:
            if number < len(rows) and starts[number] <= sample.t and not paused.holds(sample.t):
                totals[number] = (totals[number] or 0) + sample.value
            continue
        stop = sample.t + sample.duration
        active = paused.active(sample.t, stop)
        while active > 0 and number < len(rows) and starts[number] < stop:
            share = paused.active(max(starts[number], sample.t), min(ends[number], stop))
            if share > 0:
                totals[number] = (totals[number] or 0) + sample.value * share / active
            number += 1
    return totals


class _PausedTime:
    """Paused seconds up to any moment, in O(log n) for n pauses."""

    def __init__(self, pauses: Sequence[Span]):
        self._starts = [begin for begin, _ in pauses]
        self._ends = [end for _, end in pauses]
        self._before = [0.0]  # seconds of the pauses before pause number i
        for begin, end in pauses:
            self._before.append(self._before[-1] + end - begin)

    def holds(self, moment: float) -> bool:
        number = bisect_right(self._starts, moment)
        return number > 0 and moment < self._ends[number - 1]

    def _until(self, moment: float) -> float:
        number = bisect_right(self._starts, moment)
        if number == 0:
            return 0.0
        return self._before[number - 1] + min(moment, self._ends[number - 1]) - self._starts[number - 1]

    def active(self, begin: float, end: float) -> float:
        return end - begin - (self._until(end) - self._until(begin))
