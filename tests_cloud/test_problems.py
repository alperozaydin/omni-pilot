"""What the Ingest Check says is still wrong. Today is Sun 1 Mar 2026."""
import hashlib
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import pytest

from omni_pilot_cloud import FOOD_FILES
from omni_pilot_cloud.open_problems import Affected, Problem
from omni_pilot_cloud.problems import FROM_INDEX, find
from omni_pilot_cloud.repair import FailedFile, Repaired
from omni_pilot_cloud.store import StoredFile
from tests_cloud.helpers import (
    connect,
    export_file,
    food,
    lift,
    muscle_sheets,
    quick_day,
    simple_document,
    strength_set,
)

TODAY = date(2026, 3, 1)
FINE = Repaired(0, [], [], [], None)
UPLOADED = datetime(2026, 2, 20, 12, tzinfo=UTC)
ASK = "Ask Claude Code in the omni-pilot repo to look at it."


def ago(age: int) -> str:
    return (TODAY - timedelta(days=age)).isoformat()


def hashed(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:8]


def run(age: int) -> dict:
    return simple_document(f"RUN-{age}", start=f"{ago(age)}T07:00:00+01:00", activityType="running")


def lifting(age: int, seconds: float = 3000) -> dict:
    return lift(f"LIFT-{age}", f"{ago(age)}T09:00:00+01:00", seconds)


def nutrition(holes=(), last: int = 0, made: int = 0, **options) -> bytes:
    """An export with every day up to 70 days ago, except those whose age is in `holes`."""
    days = [quick_day(ago(age), 2000) for age in range(70, last - 1, -1) if age not in holes]
    return export_file(days, made=f"{ago(made)}T12:00:00", **options)


def found(tmp_path, *files, repaired: Repaired = FINE, kind: str | None = None) -> list[Problem]:
    """The problems of an index with these files, of one kind."""
    problems = find(connect(tmp_path, *files), repaired, TODAY)
    return [problem for problem in problems if kind is None or problem.kind == kind]


def test_a_healthy_index_has_no_problems(tmp_path):
    export = nutrition(sessions=[strength_set(ago(age)) for age in (40, 3)])
    assert found(tmp_path, export, lifting(40), lifting(3), run(2)) == []


def test_no_workout_for_days(tmp_path):
    assert found(tmp_path, run(4), kind="no_workouts") == []
    [problem] = found(tmp_path, run(5), kind="no_workouts")
    assert problem == Problem(
        "no_workouts", "no_workouts", True, "No Watch Workout has arrived since Tue 24 Feb 2026 (5 days).",
        "Nothing, if it was a rest week. Otherwise open My Workouts on the phone and check its upload.",
        "no Watch Workout has arrived since Tue 24 Feb 2026, so newer ones may be missing",
        (Affected("workouts", "2026-02-25"), Affected("strength", "2026-02-25")))
    assert found(tmp_path, run(5), run(-1), kind="no_workouts") == [problem]  # one dated tomorrow


def test_no_workout_at_all(tmp_path):
    [problem] = found(tmp_path, kind="no_workouts")
    assert (problem.text, problem.note) == (
        "No Watch Workout has arrived yet.", "no Watch Workout has arrived yet")
    assert problem.affects == (Affected("workouts"), Affected("strength"))


@pytest.mark.parametrize(("age", "is_open"), [(29, False), (30, True), (60, True), (61, False)])
def test_nutrition_that_never_arrived(tmp_path, age, is_open):
    problems = found(tmp_path, nutrition([age]), kind="missing_data")
    assert bool(problems) is is_open
    if is_open:
        assert problems[0].id == "missing_data" and problems[0].weekly
        assert problems[0].text.startswith("Nutrition is missing for ")
        assert problems[0].affects == (Affected("nutrition", ago(age), ago(age)),)


def test_a_day_that_was_exported_without_food_is_not_missing(tmp_path):
    export = export_file([quick_day(ago(age), None if age == 40 else 2000) for age in range(70, -1, -1)],
                         made=f"{ago(0)}T12:00:00")
    assert found(tmp_path, export, kind="missing_data") == []


def test_a_strength_only_export_does_not_cover_nutrition(tmp_path):
    strength = export_file(sessions=[strength_set(ago(45)), strength_set(ago(35))])
    [problem] = found(tmp_path, nutrition([40]), strength, lifting(45), lifting(35), kind="missing_data")
    assert problem.text == "Nutrition is missing for Tue 20 Jan 2026."


@pytest.mark.parametrize(("made", "is_open"), [(41, True), (40, False)])
def test_food_that_was_only_planned_has_not_arrived(tmp_path, made, is_open):
    """Food for the day 40 days ago, in an export made on the day before, and on the day itself."""
    planned = export_file([quick_day(ago(41), 2000)], [food(ago(40))], made=f"{ago(made)}T12:00:00")
    assert bool(found(tmp_path, nutrition([40]), planned, kind="missing_data")) is is_open


def test_sets_that_never_arrived(tmp_path):
    [problem] = found(tmp_path, nutrition(), lifting(30), kind="missing_data")  # not_reached
    assert problem.text == "Sets are missing for the strength workouts of Fri 30 Jan 2026."
    assert problem.affects == (Affected("strength", ago(30), ago(30)),)

    [problem] = found(tmp_path, nutrition([45]), lifting(45), kind="missing_data")
    assert problem.text == ("Nutrition is missing for Thu 15 Jan 2026.\n"
                            "Sets are missing for the strength workouts of Thu 15 Jan 2026.")
    assert problem.note == ("MacroFactor data is missing for Thu 15 Jan 2026, because no export has brought it")
    assert problem.affects == (Affected("nutrition", ago(45), ago(45)), Affected("strength", ago(45), ago(45)))


def test_sets_missing_because_no_export_covers_the_day(tmp_path):
    export = export_file([quick_day(ago(age), 2000) for age in range(29, -1, -1)], made=f"{ago(0)}T12:00:00")
    [problem] = found(tmp_path, export, lifting(30), kind="missing_data")
    assert "Sets are missing for the strength workouts of Fri 30 Jan 2026." in problem.text


@pytest.mark.parametrize("age", [29, 61])
def test_sets_of_other_days_are_not_reminded_of(tmp_path, age):
    assert found(tmp_path, nutrition(), lifting(age), kind="missing_data") == []


def test_sets_that_will_never_come_are_not_missing(tmp_path):
    later = strength_set(ago(20))
    not_logged = nutrition(sessions=[later])
    assert found(tmp_path, not_logged, lifting(30), kind="missing_data") == []
    too_far = nutrition(sessions=[strength_set(ago(30)), later])
    assert found(tmp_path, too_far, lifting(30, seconds=600), kind="missing_data") == []
    assert found(tmp_path, nutrition(sessions=[strength_set(ago(30))]), lifting(30), kind="missing_data") == []


def test_a_day_without_lifting_only_misses_nutrition(tmp_path):
    [problem] = found(tmp_path, nutrition([40]), run(40), kind="missing_data")
    assert "Sets" not in problem.text


def test_the_reminder_names_the_first_day_and_the_last_chance(tmp_path):
    """53 + 7 is still 60, so only the oldest day is gone before the next email."""
    [problem] = found(tmp_path, nutrition([60, 53, 40]), kind="missing_data")
    assert problem.text == "Nutrition is missing for Wed 31 Dec 2025, Wed 7 Jan 2026, Tue 20 Jan 2026."
    assert problem.advice == (
        "Share a MacroFactor export that starts on Wed 31 Dec 2025 or earlier.\n"
        "After Sun 1 Mar 2026, Wed 31 Dec 2025 can no longer be exported.\n"
        "This is the last reminder about Wed 31 Dec 2025.")
    [later] = found(tmp_path, nutrition([53, 40]), kind="missing_data")
    assert later.id == problem.id and "last reminder" not in later.advice
    [earlier] = found(tmp_path, nutrition([54, 40]), kind="missing_data")
    assert "This is the last reminder about Tue 6 Jan 2026." in earlier.advice


def test_neighbouring_days_are_one_range(tmp_path):
    [problem] = found(tmp_path, nutrition([42, 41, 40, 38]), kind="missing_data")
    assert problem.text == "Nutrition is missing for Sun 18 Jan 2026 to Tue 20 Jan 2026, Thu 22 Jan 2026."
    assert problem.affects == (Affected("nutrition", ago(42), ago(40)), Affected("nutrition", ago(38), ago(38)))


@pytest.mark.parametrize(("age", "is_open"), [(1, False), (2, True), (60, True), (61, False)])
def test_a_session_without_a_workout(tmp_path, age, is_open):
    export = export_file(sessions=[strength_set(ago(age))])
    problems = found(tmp_path, export, run(age), kind="no_workout_for")
    assert bool(problems) is is_open


def test_the_text_about_sessions_without_a_workout(tmp_path):
    one = strength_set(ago(2))
    [problem] = found(tmp_path, export_file(sessions=[one]), kind="no_workout_for")
    assert problem == Problem(
        "no_workout_for:2026-02-27", "no_workout_for", False,
        "The Strength Session on Fri 27 Feb 2026 has no Watch Workout.",
        "Nothing, if you deleted that workout yourself. Otherwise export it from My Workouts by hand.",
        "the Strength Session on Fri 27 Feb 2026 has no Watch Workout, so it doesn't count here",
        (Affected("recordings", "2026-02-27", "2026-02-27"),))
    another = strength_set(ago(2), workout="Test Program (Upper)", duration=1000)
    [problem] = found(tmp_path, export_file(sessions=[one, another]), kind="no_workout_for")
    assert problem.text == "The 2 Strength Sessions on Fri 27 Feb 2026 have no Watch Workout."
    assert problem.note.endswith("have no Watch Workout, so they don't count here")


def test_a_workout_that_is_left_over_too_means_both_have_arrived(tmp_path):
    export = export_file(sessions=[strength_set(ago(2))])
    assert found(tmp_path, export, lifting(2, seconds=600), kind="no_workout_for") == []
    assert found(tmp_path, export, lifting(2), kind="no_workout_for") == []


def test_one_of_two_sessions_without_a_workout(tmp_path):
    export = export_file(sessions=[strength_set(ago(2)), strength_set(ago(2), duration=1000)])
    [problem] = found(tmp_path, export, lifting(2), kind="no_workout_for")
    assert problem.text.startswith("The Strength Session on")


def test_missing_columns(tmp_path):
    lacking = export_file([quick_day(ago(age), 2000) for age in (61, 60)], [food(ago(60))],
                          rename={"Protein (g)": "SECRET-VALUE"})
    problems = found(tmp_path, lacking, kind="missing_columns")
    assert problems == [
        Problem(f"missing_columns:{sheet}:{hashed('Protein (g)')}", "missing_columns", True,
                f"MacroFactor's sheet {sheet} no longer has: Protein (g).",
                "Ask Claude Code in the omni-pilot repo to adapt the MacroFactor reader.",
                f"MacroFactor changed its sheet {sheet}, so figures may be missing here",
                (Affected("nutrition", ago(61), ago(60)),))
        for sheet in ("Food Log", "Quick Export")]
    older = export_file([quick_day(ago(61), 2000)], rename={"Protein (g)": "SECRET-VALUE"})
    assert found(tmp_path, older, kind="missing_columns") == []


def test_missing_columns_of_the_strength_sheets(tmp_path):
    lacking = export_file(sessions=[strength_set(ago(3))], rename={"RIR": "SECRET-VALUE", "Reps": "SECRET-VALUE-2"},
                          sheets=muscle_sheets((ago(3), {"Quads": 1})))
    [problem] = found(tmp_path, lacking, kind="missing_columns")
    assert "no longer has: RIR, Reps." in problem.text
    assert {affected.data for affected in problem.affects} == {"strength"}


def quick_export_with(*columns: str) -> bytes:
    """An export of 90 days ago with these further columns."""
    row = [datetime.fromisoformat(ago(90)), 2000, *(1 for _ in columns)]
    return export_file(sheets={"Quick Export": [["Date", "Calories (kcal)", *columns], row]})


def test_unknown_columns_are_counted(tmp_path):
    """Of any export, however old."""
    body, more = quick_export_with("SECRET-A", "SECRET-B"), quick_export_with("SECRET-C")
    [problem] = found(tmp_path, body, kind="unknown_columns")
    assert (problem.text, problem.weekly, problem.note, problem.affects) == (
        "MacroFactor's sheet Quick Export has 2 columns the backend doesn't know.", False, None, ())
    assert problem.advice == (
        "Ask Claude Code in the omni-pilot repo whether they are useful. Everything else was read as usual.")
    assert "SECRET" not in repr(problem)

    [changed] = found(tmp_path, body, more, kind="unknown_columns")
    assert "has 3 columns" in changed.text and changed.id != problem.id
    [single] = found(tmp_path, more, kind="unknown_columns")
    assert "has 1 column the backend" in single.text


def test_unknown_sheets_are_counted(tmp_path):
    body = export_file([quick_day(ago(90), 2000)], sheets={"SECRET-A": [["x"]], "SECRET-B": [["x"]]})
    [problem] = found(tmp_path, body, kind="unknown_sheets")
    assert problem.text == "MacroFactor's export has 2 sheets the backend doesn't know."
    assert "SECRET" not in repr(problem) and not problem.weekly
    [problem] = found(tmp_path, export_file([quick_day(ago(90), 2000)], sheets={"SECRET-A": [["x"]]}),
                      kind="unknown_sheets")
    assert problem.text == "MacroFactor's export has 1 sheet the backend doesn't know."


PHONE_FILE = "workouts/2026-02-20/2026-02-20_0700_running_7.77km.json"
UPLOAD_DAYS = (Affected("workouts", "2026-02-19", "2026-02-20"), Affected("strength", "2026-02-19", "2026-02-20"))


def test_an_upload_that_is_not_archived(tmp_path):
    failed = FailedFile(PHONE_FILE, "ClientError SlowDown", UPLOADED, "v1", date(2026, 4, 21))
    [problem] = found(tmp_path, repaired=replace(FINE, not_archived=[failed]), kind="not_archived")
    assert problem == Problem(
        f"not_archived:{hashed(PHONE_FILE)}:v1", "not_archived", True,
        "A Watch Workout uploaded on Fri 20 Feb 2026 can't be copied to the archive: ClientError SlowDown.",
        f"{ASK}\nS3 deletes its last copy on Tue 21 Apr 2026.",
        "a Watch Workout uploaded on Fri 20 Feb 2026 couldn't be processed, so it may be missing here", UPLOAD_DAYS)
    export = FailedFile("macrofactor/macrofactor.xlsx", "ClientError SlowDown", UPLOADED, "v2")
    [problem] = found(tmp_path, nutrition(last=12), repaired=replace(FINE, not_archived=[export]), kind="not_archived")
    assert problem.text.startswith("A MacroFactor export uploaded on Fri 20 Feb 2026 can't")
    assert problem.advice == ASK
    assert problem.affects == (
        Affected("nutrition", ago(12), "2026-02-20"), Affected("strength", ago(12), "2026-02-20"))


def test_a_deletion_notice_that_fails(tmp_path):
    """The workout may be from any day, and it is still there, not missing."""
    failed = FailedFile("deleted/SECRET.json", "ClientError SlowDown", UPLOADED, "v1", date(2026, 4, 21))
    [problem] = found(tmp_path, repaired=replace(FINE, not_archived=[failed]), kind="not_archived")
    assert problem == Problem(
        f"not_archived:{hashed('deleted/SECRET.json')}:v1", "not_archived", True,
        "A deletion notice uploaded on Fri 20 Feb 2026 can't be carried out: ClientError SlowDown.",
        f"{ASK}\nS3 deletes its last copy on Tue 21 Apr 2026.",
        "a deletion notice uploaded on Fri 20 Feb 2026 couldn't be carried out, so a workout that was deleted in "
        "Apple Health may still be here", (Affected("workouts"), Affected("strength")))


def test_a_file_that_is_not_indexed(tmp_path):
    key = "archive/workouts/00000000-0000-4000-8000-00000000000A.json"
    copied = "archive/workouts/2026-02-20_0700_running_7.77km.json"
    export = "exports/2026-02-18_2026-02-20_0123abcd.xlsx"
    failed = [FailedFile(name, "the reason", UPLOADED) for name in (key, copied, export)]
    problems = found(tmp_path, repaired=replace(FINE, not_indexed=failed), kind="not_indexed")
    assert problems[0] == Problem(
        f"not_indexed:{hashed(key)}", "not_indexed", True,
        "A Watch Workout uploaded on Fri 20 Feb 2026 can't be added to the Health Index: the reason. "
        f"It is safe in the archive as {key}.", ASK,
        "a Watch Workout uploaded on Fri 20 Feb 2026 couldn't be processed, so it may be missing here", UPLOAD_DAYS)
    assert problems[1].text.endswith(f"in the archive as a file with the key hash {hashed(copied)}.")
    assert "running" not in repr(problems[1])
    assert problems[2].text.startswith("A MacroFactor export")
    assert problems[2].affects == (Affected("nutrition", None, "2026-02-20"), Affected("strength", None, "2026-02-20"))


def test_files_that_cannot_be_read(tmp_path):
    workout, export = (StoredFile(f"archive/unreadable/abc.{suffix}", '"e"', UPLOADED) for suffix in ("json", "xlsx"))
    problems = found(tmp_path, nutrition(last=12), repaired=replace(FINE, unreadable=[workout, export]),
                     kind="unreadable")
    assert problems == [
        Problem("unreadable:archive/unreadable/abc.json", "unreadable", False,
                "A Watch Workout uploaded on Fri 20 Feb 2026 can't be read.",
                "Export that workout again from My Workouts.",
                "a Watch Workout uploaded on Fri 20 Feb 2026 can't be read, so it may be missing here", UPLOAD_DAYS),
        Problem("unreadable:archive/unreadable/abc.xlsx", "unreadable", False,
                "A MacroFactor export uploaded on Fri 20 Feb 2026 can't be read.",
                "Share a new export from MacroFactor.",
                "a MacroFactor export uploaded on Fri 20 Feb 2026 can't be read, so it may be missing here",
                (Affected("nutrition", ago(12), "2026-02-20"), Affected("strength", ago(12), "2026-02-20"))),
    ]


def broken_export(day: datetime) -> Repaired:
    return replace(FINE, unreadable=[StoredFile("archive/unreadable/abc.xlsx", '"e"', day)])


def test_a_broken_export_affects_nothing_once_a_later_one_has_arrived(tmp_path):
    [problem] = found(tmp_path, nutrition(last=9), repaired=broken_export(UPLOADED), kind="unreadable")
    assert (problem.affects, problem.note) == ((), None)
    [problem] = found(tmp_path, nutrition(last=10), repaired=broken_export(UPLOADED), kind="unreadable")
    assert problem.affects[0] == Affected("nutrition", ago(10), ago(9))


def test_planned_food_does_not_hide_a_broken_export(tmp_path):
    planned = export_file([quick_day(ago(12), 2000)], [food(ago(5))], made=f"{ago(12)}T12:00:00")
    [problem] = found(tmp_path, planned, repaired=broken_export(UPLOADED), kind="unreadable")
    assert problem.affects[0] == Affected("nutrition", ago(12), ago(9))


def test_an_upload_late_in_the_evening_is_named_by_its_day_in_berlin(tmp_path):
    late = datetime(2026, 2, 19, 23, 30, tzinfo=UTC)
    failed = replace(FINE, unreadable=[StoredFile("archive/unreadable/abc.json", '"e"', late)])
    [problem] = found(tmp_path, repaired=failed, kind="unreadable")
    assert "uploaded on Fri 20 Feb 2026" in problem.text
    assert problem.affects == UPLOAD_DAYS


ALIASES = FailedFile("exercise_aliases.yaml", "the alias file is not valid YAML", UPLOADED)


def test_a_broken_alias_file(tmp_path):
    problems = found(tmp_path, run(0), repaired=replace(FINE, not_indexed=[ALIASES]))
    assert [problem for problem in problems if problem.kind != "missing_data"] == [Problem(
        "aliases", "aliases", True,
        "exercise_aliases.yaml can't be used, so renamed exercises aren't joined: the alias file is not valid YAML.",
        "Correct the file and upload it again.",
        "exercise_aliases.yaml is broken, so renamed exercises aren't joined", (Affected("strength"),))]


def config_problem(name: str, text: str, note: str) -> Problem:
    return Problem(f"config_file:{name}.yaml", "config_file", True, text,
                   f"Run `make edit-config NAME={name}` in the omni-pilot repo.", note, (Affected("micronutrients"),))


def config_problems(tmp_path, key: str, state: str, reason: str | None = None, repaired: Repaired = FINE):
    """The problems of an index with one of the two files in this state."""
    connection = connect(tmp_path, nutrition(), run(0))
    connection.execute("UPDATE config_files SET state = ?, reason = ?, content_json = NULL WHERE source_key = ?",
                       (state, reason, key))
    return find(connection, repaired, TODAY)


@pytest.mark.parametrize(("name", "without"), [
    ("supplements", "supplements aren't counted"), ("reference_ranges", "there are no targets")])
def test_a_missing_config_file(tmp_path, name, without):
    assert config_problems(tmp_path, f"{name}.yaml", "missing") == [config_problem(
        name, f"{name}.yaml is missing in S3.", f"{name}.yaml is missing, so {without}")]


@pytest.mark.parametrize(("name", "without"), [
    ("supplements", "supplements aren't counted"), ("reference_ranges", "there are no targets")])
def test_an_invalid_config_file(tmp_path, name, without):
    failed = replace(FINE, not_indexed=[FailedFile(f"{name}.yaml", "line 2: unknown nutrient", UPLOADED)])
    expected = [config_problem(name, f"{name}.yaml can't be used: line 2: unknown nutrient.",
                               f"{name}.yaml can't be used, so {without}")]
    assert config_problems(tmp_path, f"{name}.yaml", "invalid", "line 2: unknown nutrient", failed) == expected
    assert config_problems(tmp_path, f"{name}.yaml", "invalid", "line 2: unknown nutrient") == expected


@pytest.mark.parametrize("state", ["ok", "missing", "invalid"])
def test_a_config_file_that_could_not_be_indexed(tmp_path, state):
    """The index still has what it knew before, so it can't tell."""
    failed = replace(FINE, not_indexed=[FailedFile("supplements.yaml", "ClientError SlowDown", UPLOADED)])
    reason = "line 2: unknown nutrient" if state == "invalid" else None
    assert config_problems(tmp_path, "supplements.yaml", state, reason, failed) == [config_problem(
        "supplements", "supplements.yaml can't be used: ClientError SlowDown.",
        "supplements.yaml can't be used, so supplements aren't counted")]


@pytest.mark.parametrize("name", FOOD_FILES)
def test_a_food_file_is_no_problem_with_the_switch_off(tmp_path, name):
    failed = replace(FINE, not_indexed=[FailedFile(name, "not valid", UPLOADED)])
    assert found(tmp_path, nutrition(), run(0), repaired=failed) == []


def test_food_problems_are_kept_without_an_index():
    kept = Problem("api_key:usda", "api_key", True, "", "", None)
    assert find(None, replace(FINE, index_error="x", not_indexed=[ALIASES]), TODAY, [kept])[2:] == [kept]


def test_without_an_index():
    workout = StoredFile("archive/unreadable/abc.json", '"e"', UPLOADED)
    export = FailedFile("macrofactor/macrofactor.xlsx", "ClientError SlowDown", UPLOADED, "v2")
    problems = find(None, Repaired(0, [export], [ALIASES], [workout], "ClientError SlowDown"), TODAY)
    assert [problem.kind for problem in problems] == ["index", "aliases", "not_archived", "unreadable"]
    assert problems[0] == Problem(
        "index", "index", True, "The Health Index can't be built: ClientError SlowDown.", ASK,
        "the Health Index couldn't be updated, so newer data may be missing",
        (Affected("workouts"), Affected("nutrition"), Affected("strength")))
    assert not {problem.kind for problem in problems} & FROM_INDEX


def test_the_order_and_the_kinds(tmp_path):
    """The order of the emails and of the line in answers: what is worst comes first."""
    everything = Repaired(
        0, [FailedFile(PHONE_FILE, "x", UPLOADED, "v")],
        [FailedFile("archive/workouts/a.json", "x", UPLOADED), FailedFile("supplements.yaml", "x", UPLOADED), ALIASES],
        [StoredFile("archive/unreadable/abc.json", '"e"', UPLOADED)], None)
    body = export_file([quick_day(ago(20), 2000)], sessions=[strength_set(ago(20))], rename={"Steps": "SECRET"},
                       sheets={"SECRET": [["x"]]})
    problems = found(tmp_path, body, repaired=everything)
    foods = [Problem(kind, kind, True, "", "", None) for kind in ("food_file", "failing_foods")]
    with_food = find(connect(tmp_path, body), everything, TODAY, foods)
    assert with_food == problems[:2] + foods + problems[2:]
    kinds = [problem.kind for problem in problems]
    assert kinds == ["aliases", "config_file", "not_archived", "not_indexed", "missing_columns", "no_workouts",
                     "missing_data", "no_workout_for", "unreadable", "unknown_columns", "unknown_sheets"]
    assert {problem.kind for problem in problems if problem.weekly} == set(kinds[:7])
    assert FROM_INDEX == set(kinds) - {"aliases", "not_archived", "not_indexed", "unreadable"}
    assert all(problem.id.partition(":")[0] == problem.kind for problem in problems)
