"""The MCP server: the tools with the texts an AI client reads, and what a failed call answers.

A parameter of a tool function is a parameter clients see. Each tool opens its own connection to the index, because
the SDK runs it in a worker thread.
"""
from __future__ import annotations

import inspect
from collections.abc import Callable
from contextvars import ContextVar
from datetime import datetime
from typing import Any, Literal

from mcp.server import MCPServer
from mcp.server._otel import OpenTelemetryMiddleware
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, TextContent, ToolAnnotations
from pydantic import ValidationError

from omni_pilot_cloud.days import today_in_berlin
from omni_pilot_cloud.logs import describe
from omni_pilot_cloud.server.answer import ReadableError
from omni_pilot_cloud.server.get_exercise_history import get_exercise_history as history_answer
from omni_pilot_cloud.server.get_fitness_trend import TrendMetric
from omni_pilot_cloud.server.get_fitness_trend import get_fitness_trend as trend_answer
from omni_pilot_cloud.server.get_micronutrients import get_micronutrients as micronutrients_answer
from omni_pilot_cloud.server.get_nutrition import get_nutrition as nutrition_answer
from omni_pilot_cloud.server.get_strength_progress import get_strength_progress as progress_answer
from omni_pilot_cloud.server.get_training_summary import get_training_summary as summary_answer
from omni_pilot_cloud.server.get_workout import get_workout as workout_answer
from omni_pilot_cloud.server.get_workout_series import Metric
from omni_pilot_cloud.server.get_workout_series import get_workout_series as series_answer
from omni_pilot_cloud.server.index_copy import IndexCopy
from omni_pilot_cloud.server.list_meals import list_meals as meals_answer
from omni_pilot_cloud.server.list_workouts import list_workouts as list_answer
from omni_pilot_cloud.server.periods import GroupBy
from omni_pilot_cloud.store import Store

CRASHED = "Something went wrong on the server."
INSTRUCTIONS = """\
The user's workouts recorded by Apple Watch (heart rate, heart rate zones, pace, power, splits, interval steps, \
VO₂max), and strength training (sets, load, reps, RIR) and nutrition logged in MacroFactor (calories, protein, fat, \
carbs, targets, expenditure, body weight, steps, meals). Read-only.
Answers hold figures without a verdict on them.
Heart rate zones are numbered 1 to 5, as in the Fitness app. Zone 3+ Time is the time in zone 3 and above.
Durations are min:s or h:min:s. Dates and times of day are the workout's own local time.
"not recorded" and "–" mean that a figure is missing, not that it is zero.
"no food logged" means that MacroFactor has the day without food. "no data" means that no export has arrived for the \
day.
Sets are written as kg × reps @ RIR, and without kg when an exercise has no load. Working Sets are all sets except \
warm-ups. e1RM is the estimated one-rep max.
The Watch Workout is the source of truth: sets come from MacroFactor and are linked to it. When an answer says that \
the sets of a strength workout are missing because an export is missing or doesn't reach the day ("Share a new \
export"), tell the user in one sentence, and still answer with everything the watch recorded.
Names of sessions and programs change. Compare workouts by their exercises, and when the user wants them grouped (such \
as lower or upper body), group them by their exercises too.
When you say how an exercise changed, give load and reps.
Averages of calories, macros and targets leave out days without food and a partly logged day. The answer names them.
When you make a table from an answer, keep every row that has a figure, and say so when you leave out rows without one.
A line that starts with "Open problem" names something that is missing from the data behind this answer. Tell the user \
in one sentence, and still answer the question.
The last line of an answer says up to which day workouts, nutrition and strength sessions have arrived. Mention it \
only when it matters: the data ends before the period the user asked about, or the user asks about today."""

# With get_micronutrients: what it adds, and the one exception to "without a verdict".
_WITH_MICRONUTRIENTS = {
    "steps, meals). Read-only.": "steps, meals), with the vitamins, minerals, omega-3 fats, fiber and amino acids in "
                                 "the foods. Read-only.",
    "without a verdict on them.": "without a verdict on them. Only get_micronutrients compares them with the user's "
                                  'own targets and limits. Its status is about intake: "below target" shows no '
                                  "deficiency.",
}

_READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)
_LONGEST_NAME = 50  # of an unknown parameter, repeated in the error

# What the log line says about the request that is being answered. `app.py` sets a new dict for each request, and a tool
# call fills in tool, outcome, reason, error and at. The SDK's own tasks copy the context, but share the dict.
seen: ContextVar[dict[str, object]] = ContextVar("seen")


class _Server(MCPServer):
    """Turns every failed call into an answer itself: the SDK would log the full text of the error."""

    def __init__(self, **options):
        super().__init__(**options)
        self._parameters: dict[str, tuple[str, ...]] = {}
        # Nobody uses the tracing, and it would read trace data that a client sends, and fail when it's malformed.
        self.middleware[:] = [step for step in self.middleware if not isinstance(step, OpenTelemetryMiddleware)]

    def offer(self, tool: Callable[..., str]) -> None:
        """Register a tool under the function's name, with its docstring as the description."""
        self._parameters[tool.__name__] = tuple(inspect.signature(tool).parameters)
        self.add_tool(tool, annotations=_READ_ONLY, structured_output=False)  # structured: the text would be sent twice

    async def call_tool(self, name: str, arguments: dict[str, Any], context: Context | None = None,
                        **options: Any) -> CallToolResult:
        line = seen.get()
        line.update(tool="unknown", outcome="error")
        parameters = self._parameters.get(name)
        if parameters is None:
            return _error("Unknown tool.")
        line["tool"] = name
        given = {key: value for key, value in arguments.items() if value is not None and value != ""}
        unknown = next((key for key in given if key not in parameters), None)
        if unknown is not None:  # the SDK would ignore it, and answer something nobody asked for
            return _error(f"{name} has no parameter {unknown[:_LONGEST_NAME]!r}. It has: {', '.join(parameters)}.")
        try:
            result = await super().call_tool(name, given, context, **options)
        except Exception as error:  # noqa: BLE001 - see the class
            cause = (error.__cause__ if isinstance(error, ToolError) else None) or error
        else:
            line["outcome"] = "answered"
            return result
        if isinstance(cause, ReadableError):
            line["reason"] = cause.reason
            return _error(str(cause))
        if isinstance(cause, ValidationError):  # without the value: only where the problem is, and what would be right
            return _error("\n".join(f"{'.'.join(map(str, problem['loc']))}: {problem['msg']}"
                                    for problem in cause.errors(include_input=False)))
        line.update(outcome="crashed", **describe(cause))
        return _error(CRASHED)


def _error(text: str) -> CallToolResult:
    return CallToolResult(content=[TextContent(type="text", text=text)], is_error=True)


def build_server(store: Store, index: IndexCopy, now: Callable[[], datetime],
                 micronutrients: bool = False) -> MCPServer:
    """`micronutrients` says whether get_micronutrients is one of the tools. Without it, nothing mentions it."""
    instructions = INSTRUCTIONS
    if micronutrients:
        for text, longer in _WITH_MICRONUTRIENTS.items():
            instructions = instructions.replace(text, longer)
    server = _Server(name="omni-pilot", instructions=instructions, subscriptions=False, log_level=None)

    @server.offer
    def get_workout(workout_id: str | None = None, date: str | None = None, type: str | None = None) -> str:
        """All figures of one workout, or of every workout of a day: average heart rate, Zone 3+ Time, duration,
        effort, distance, heart rate zones, splits, interval steps, and the last 5 workouts of the same type before it.
        A strength workout has every set with load, reps and RIR, each exercise compared with the last time it was done,
        and the last 5 workouts with much the same exercises.

        Without parameters: the workout that started last. Only type: the last one of that type. date: every workout of
        that day, with type only those of that type. workout_id: that workout, without date or type.

        workout_id: an ID from another answer.
        date: a day in the form 2026-01-05.
        type: a name such as running or climbing; strength for all strength training. Case and spaces don't matter."""
        with index.open() as connection:
            return workout_answer(connection, workout_id, date, type)

    @server.offer
    def list_workouts(start_date: str | None = None, end_date: str | None = None, type: str | None = None,
                      cursor: str | None = None) -> str:
        """The workouts of a period as a table, newest first, 50 per page: date, start, type, duration, average heart
        rate, Zone 3+ Time, effort, distance and ID. A strength workout has the names of its sessions, or a note why its
        sets are missing.

        Without parameters: the last 4 weeks, today included. Only start_date: from that day to today. Only end_date:
        the 4 weeks up to that day. Both days belong to the period.

        start_date, end_date: days in the form 2026-01-05.
        type: a name such as running or climbing; strength for all strength training. Case and spaces don't matter.
        cursor: only for the next page. The end of an answer with more pages says how to call again."""
        with index.open() as connection:
            return list_answer(connection, today_in_berlin(now()), start_date, end_date, type, cursor)

    @server.offer
    def get_workout_series(workout_id: str, metrics: list[Metric] | None = None, start_minute: float | None = None,
                           end_minute: float | None = None) -> str:
        """How heart rate, pace, power and cadence changed during one workout: a table of averages, one row per stretch
        of time. For questions about a part of a workout. Totals, splits and interval steps are in get_workout.

        Only workout_id: the whole workout, with every metric it has. A shorter part gives shorter stretches, so more
        detail.

        workout_id: required, an ID from another answer.
        metrics: a list of heart_rate, pace, power and cadence.
        start_minute, end_minute: the part to show, in minutes since the start of the workout, pauses included. That is
        what get_workout shows as the Start of an interval step: 13:47 is 13.78."""
        with index.open() as connection:
            return series_answer(connection, store, workout_id, metrics, start_minute, end_minute)

    @server.offer
    def get_nutrition(start_date: str | None = None, end_date: str | None = None, group_by: GroupBy = "day") -> str:
        """Calories, protein, fat and carbs with their targets, expenditure, body weight, trend weight and steps, as a
        table from the oldest to the newest day, with the averages of the period. For the single foods, use list_meals.

        Without parameters: the last 7 days, today included. Only start_date: from that day to today. Only end_date:
        the same length up to that day. Both days belong to the period.

        start_date, end_date: days in the form 2026-01-05. With week or month, the period is widened to whole ones.
        group_by: day (default), week (Monday to Sunday) or month. By week, each row is an average per day, and without
        dates it is this week and the 3 before it; by month, this month and the 5 before it."""
        with index.open() as connection:
            return nutrition_answer(connection, today_in_berlin(now()), start_date, end_date, group_by)

    @server.offer
    def list_meals(start_date: str | None = None, end_date: str | None = None) -> str:
        """Everything eaten on a day, or on each day of a period of up to 7 days: time, food, amount, calories, protein,
        fat and carbs of every entry, and the day's total. For totals over more days, use get_nutrition.

        Without parameters: the latest day with food. Only one of the two dates: that one day. Both days belong to the
        period.

        start_date, end_date: days in the form 2026-01-05."""
        with index.open() as connection:
            return meals_answer(connection, start_date, end_date)

    @server.offer
    def get_fitness_trend(metrics: list[TrendMetric] | None = None, start_date: str | None = None,
                          end_date: str | None = None, group_by: Literal["week", "month"] = "week") -> str:
        """How VO₂max, resting heart rate and trend weight develop over months: a table of averages, one row per week or
        month, from the oldest to the newest. For the body weight of single days, use get_nutrition.

        Without parameters: all three by week, for the last 26 weeks. Only start_date: from that day to today. Only
        end_date: the same length up to that day.

        metrics: a list of vo2max, resting_heart_rate and trend_weight.
        start_date, end_date: days in the form 2026-01-05. The period is widened to whole weeks or months.
        group_by: week (default, Monday to Sunday) or month, which without dates shows the last 6 months."""
        with index.open() as connection:
            return trend_answer(connection, today_in_berlin(now()), metrics, start_date, end_date, group_by)

    @server.offer
    def get_strength_progress(start_date: str | None = None, end_date: str | None = None) -> str:
        """Whether the user gets stronger: every exercise of a period in one line, with its best set of the first 4
        weeks, its best set of the last 4 weeks, the change between them and the day it was last done. For single
        sessions of an exercise, use get_exercise_history.

        Without parameters: the 13 weeks up to the last strength workout with sets. Only start_date: from that day to
        the last one. Only end_date: the 13 weeks up to that day. Both days belong to the period. Under 8 weeks there
        is only the best set of the period, without a change.

        start_date, end_date: days in the form 2026-01-05."""
        with index.open() as connection:
            return progress_answer(connection, today_in_berlin(now()), start_date, end_date)

    @server.offer
    def get_exercise_history(exercise: str, start_date: str | None = None, end_date: str | None = None) -> str:
        """One strength exercise session by session, from the oldest to the newest: all its sets with load, reps and
        RIR, the best set and the estimated one-rep max.

        Only exercise: the 26 weeks up to the last time it was done. Only start_date besides it: from that day to the
        last time. Only end_date: the 26 weeks up to that day. Both days belong to the period.

        exercise: required, its full name as other answers show it. Case, spaces and punctuation don't matter. Any other
        name gives the closest ones instead of figures.
        start_date, end_date: days in the form 2026-01-05."""
        with index.open() as connection:
            return history_answer(connection, today_in_berlin(now()), exercise, start_date, end_date)

    @server.offer
    def get_training_summary(start_date: str | None = None, end_date: str | None = None,
                             group_by: Literal["week", "month"] = "week") -> str:
        """All training by week or month, from the oldest to the newest: the number of workouts, how many of each type
        with their distance, active time, Zone 3+ Time, and the Working Sets per muscle group. For the single workouts,
        use list_workouts.

        Without parameters: this week and the 3 before it. Only start_date: from that day to today. Only end_date: the
        same length up to that day.

        start_date, end_date: days in the form 2026-01-05. The period is widened to whole weeks or months.
        group_by: week (default, Monday to Sunday) or month, which without dates shows this month and the 5 before."""
        with index.open() as connection:
            return summary_answer(connection, today_in_berlin(now()), start_date, end_date, group_by)

    if micronutrients:
        @server.offer
        def get_micronutrients(nutrients: list[str] | None = None, start_date: str | None = None,
                               end_date: str | None = None) -> str:
            """What the user gets too little or too much of: all vitamins, minerals, omega-3 fats, fiber and amino
            acids per day, from food and supplements, each compared with the user's own target and limit. It also says
            what is missing from the figures: days that weren't fully logged and foods that couldn't be counted.

            Leave the dates out for "What am I low in?" and "Do I get enough …?", also with "today": one day says
            little, so each nutrient is averaged over its own number of fully logged days up to today. Pass dates only
            for the amount on certain days, such as "How much … did I eat today?": then the answer covers exactly those
            days, and a nutrient has a status only when there are enough of them. To compare two periods, call it once
            for each.

            When the user asks for the overview, show every row. The status is about intake: "below target" shows no
            deficiency. Past days count with the supplements the user takes today.

            Without parameters: all nutrients, up to today. Only start_date: exactly the days from then to today. Only
            end_date: as without dates, but up to that day. Both days belong to the period.

            nutrients: a list of names, such as ["Vitamin B12", "Iron"]. Each comes with the 3 foods it mostly comes
            from. Case and spaces don't matter.
            start_date, end_date: days in the form 2026-01-05."""
            with index.open() as connection:
                return micronutrients_answer(connection, today_in_berlin(now()), nutrients, start_date, end_date)

    return server
