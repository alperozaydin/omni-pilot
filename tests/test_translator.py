"""tests/test_translator.py"""
from __future__ import annotations

import json

import pytest
import requests
import yaml
from tinydb import TinyDB

from omni_pilot.config import load_food_mappings
from omni_pilot.food_db_merge import MATCHES, TRANSLATIONS, read_entries
from omni_pilot.parser import generate_food_mappings
from omni_pilot.translator import (
    GEMINI_ATTEMPTS,
    GeminiRun,
    UnusableAnswer,
    cached_food_names,
    normalise_query,
    resolve_and_sync_mappings,
    set_mapping,
    stored_mappings,
    translate_new_foods,
)


def test_translate_new_foods_success(mocker):
    """Test successful Gemini API translation response."""
    mock_response = mocker.MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = {
        "candidates": [
            {
                "content": {
                    "parts": [
                        {"text": json.dumps(["milk, reduced fat, fluid, 2% milkfat", "potatoes, raw, skin"])}
                    ]
                }
            }
        ]
    }
    mocker.patch("requests.post", return_value=mock_response)

    results = translate_new_foods(["Milch 1.5%", "Kartoffeln"], api_key="fake_key")
    assert results == ["milk, reduced fat, fluid, 2% milkfat", "potatoes, raw, skin"]


def test_translate_new_foods_retry_limit(mocker):
    """Test that transient failures retry at most twice (3 total attempts)."""
    mock_post = mocker.patch("requests.post", side_effect=requests.RequestException("Network Error"))
    mocker.patch("time.sleep")

    with pytest.raises(requests.RequestException):
        translate_new_foods(["Milch"], api_key="fake_key")

    # 1 initial attempt + 2 retries = 3 total attempts
    assert mock_post.call_count == 3


@pytest.mark.parametrize("error", [requests.ConnectionError("unreachable"), requests.ConnectTimeout("timed out")])
def test_translate_new_foods_does_not_retry_when_gemini_is_unreachable(mocker, error):
    """A server that can't be reached now won't be in two seconds: fail at once instead of waiting twice."""
    mock_post = mocker.patch("requests.post", side_effect=error)
    mocker.patch("time.sleep")

    with pytest.raises(type(error)):
        translate_new_foods(["Milch"], api_key="fake_key")

    assert mock_post.call_count == 1


def _gemini_reply(mocker, translations: list[str]):
    reply = mocker.MagicMock(status_code=200)
    reply.json.return_value = {"candidates": [{"content": {"parts": [{"text": json.dumps(translations)}]}}]}
    return reply


def test_translate_new_foods_sends_api_key_in_a_header_never_the_url(mocker):
    """requests puts the URL into its error messages, which get logged: a key in the URL would be printed."""
    mock_post = mocker.patch("requests.post", return_value=_gemini_reply(mocker, ["milk"]))

    translate_new_foods(["Milch"], api_key="fake_key")

    assert "fake_key" not in mock_post.call_args.args[0]
    assert mock_post.call_args.kwargs["headers"] == {"x-goog-api-key": "fake_key"}


def test_translate_new_foods_gives_up_connecting_quickly(mocker):
    """The connect timeout applies to each of Gemini's (many) addresses in turn, so it must be short."""
    mock_post = mocker.patch("requests.post", return_value=_gemini_reply(mocker, ["milk"]))

    translate_new_foods(["Milch"], api_key="fake_key")

    connect_timeout, _ = mock_post.call_args.kwargs["timeout"]
    assert connect_timeout <= 5


def test_translate_new_foods_cuts_off_a_stalled_request_and_asks_again(mocker):
    """Gemini sometimes sends nothing for over a minute; a fresh request usually answers in seconds.

    Two 60s attempts once both timed out, leaving two foods untranslated after a
    two-minute wait.
    """
    mock_post = mocker.patch(
        "requests.post",
        side_effect=[requests.ReadTimeout("Read timed out."), _gemini_reply(mocker, ["milk"])],
    )
    mocker.patch("time.sleep")

    assert translate_new_foods(["Milch"], api_key="fake_key") == ["milk"]

    _, read_timeout = mock_post.call_args.kwargs["timeout"]
    # Gemini takes ~5-20s to answer for a few foods at low thinking; leave it room.
    assert 25 <= read_timeout <= 30


def test_translate_new_foods_gives_up_on_a_silent_gemini_sooner_than_before(mocker):
    """Every attempt timing out costs at most ~1.5 minutes, not the two minutes of 2 x 60s."""
    mock_post = mocker.patch("requests.post", side_effect=requests.ReadTimeout("Read timed out."))
    sleep = mocker.patch("time.sleep")

    with pytest.raises(requests.ReadTimeout):
        translate_new_foods(["Milch"], api_key="fake_key")

    _, read_timeout = mock_post.call_args.kwargs["timeout"]
    waited = read_timeout * mock_post.call_count + sum(call.args[0] for call in sleep.call_args_list)
    assert waited <= 100


def test_translate_new_foods_keeps_gemini_thinking_low(mocker):
    """At its default thinking level gemini-flash-latest took 30-60s for 7 foods and hit the read timeout."""
    mock_post = mocker.patch("requests.post", return_value=_gemini_reply(mocker, ["milk"]))

    translate_new_foods(["Milch"], api_key="fake_key")

    generation_config = mock_post.call_args.kwargs["json"]["generationConfig"]
    assert generation_config["thinkingConfig"] == {"thinkingLevel": "low"}


def test_resolve_and_sync_mappings_gemini_success(mocker, tmp_path):
    """Test end-to-end resolution and persistence when new foods are translated."""
    db_path = str(tmp_path / "food_db.json")
    mappings_path = str(tmp_path / "food_mappings.yaml")

    # Initial mapping file with one existing item
    with open(mappings_path, "w") as f:
        yaml.dump({"mappings": {"Existing Food": "Oats"}}, f)

    mocker.patch(
        "omni_pilot.translator.translate_new_foods",
        return_value=["egg, whole, raw, fresh"],
    )

    settings = {"gemini_api_key": "valid_key", "gemini_model": "gemini-flash-latest"}
    foods = ["Existing Food", "New Food"]

    mappings, untranslated = resolve_and_sync_mappings(foods, db_path, mappings_path, settings)

    assert mappings["Existing Food"] == "Oats"
    assert mappings["New Food"] == "egg, whole, raw, fresh"
    assert untranslated == set()

    # Verify TinyDB persistence
    db = TinyDB(db_path)
    translations = db.table("translations").all()
    assert any(t["german"] == "New Food" and t["english"] == "egg, whole, raw, fresh" for t in translations)

    # Verify YAML persistence
    with open(mappings_path) as f:
        data = yaml.safe_load(f)
    assert data["mappings"]["New Food"] == "egg, whole, raw, fresh"


def test_resolve_and_sync_mappings_gemini_error_graceful(mocker, tmp_path):
    """Test graceful fallback when Gemini translation raises an exception."""
    db_path = str(tmp_path / "food_db.json")
    mappings_path = str(tmp_path / "food_mappings.yaml")

    mocker.patch(
        "omni_pilot.translator.translate_new_foods",
        side_effect=requests.HTTPError("API quota exceeded"),
    )

    settings = {"gemini_api_key": "valid_key"}
    foods = ["Unknown Food"]

    mappings, untranslated = resolve_and_sync_mappings(foods, db_path, mappings_path, settings)
    assert "Unknown Food" not in mappings
    assert untranslated == {"Unknown Food"}


def test_resolve_and_sync_mappings_reports_foods_gemini_left_untranslated(mocker, tmp_path):
    """An empty or "ERROR" answer leaves that food untranslated; the others are kept."""
    db_path = str(tmp_path / "food_db.json")
    mappings_path = str(tmp_path / "food_mappings.yaml")
    mocker.patch(
        "omni_pilot.translator.translate_new_foods",
        return_value=["lentils, raw", "", "ERROR"],
    )

    mappings, untranslated = resolve_and_sync_mappings(
        ["Braune Linsen", "Poké Bowl Reis", "Tee"], db_path, mappings_path, {"gemini_api_key": "valid_key"},
    )

    assert mappings["Braune Linsen"] == "lentils, raw"
    assert untranslated == {"Poké Bowl Reis", "Tee"}


def test_resolve_and_sync_mappings_wrong_answer_count_leaves_all_untranslated(mocker, tmp_path):
    db_path = str(tmp_path / "food_db.json")
    mappings_path = str(tmp_path / "food_mappings.yaml")
    mocker.patch("omni_pilot.translator.translate_new_foods", return_value=["lentils, raw"] * 3)

    mappings, untranslated = resolve_and_sync_mappings(
        ["Braune Linsen", "Tee"], db_path, mappings_path, {"gemini_api_key": "valid_key"},
    )

    assert "Braune Linsen" not in mappings
    assert untranslated == {"Braune Linsen", "Tee"}


def test_resolve_and_sync_mappings_known_foods_are_never_untranslated(mocker, tmp_path):
    db_path = str(tmp_path / "food_db.json")
    mappings_path = str(tmp_path / "food_mappings.yaml")
    with open(mappings_path, "w") as f:
        yaml.dump({"mappings": {"Haferflocken": "oats"}}, f)
    mocker.patch("omni_pilot.translator.translate_new_foods", side_effect=requests.Timeout("timed out"))

    _, untranslated = resolve_and_sync_mappings(
        ["Haferflocken", "Braune Linsen"], db_path, mappings_path, {"gemini_api_key": "valid_key"},
    )

    assert untranslated == {"Braune Linsen"}


def _db(tmp_path, translations=(), cache=()) -> str:
    path = tmp_path / "db" / "food_db.json"
    path.parent.mkdir(exist_ok=True)
    with TinyDB(path) as db:
        db.table("translations").insert_multiple(list(translations))
        db.insert_multiple(list(cache))
    return str(path)


def test_set_mapping_fixes_a_wrong_translation_for_good(tmp_path):
    """BAR-44: a corrected lookup text survives the next run instead of being reverted."""
    db = _db(tmp_path, [{"german": "Haferflocken", "english": "oat milk"}])
    yml = tmp_path / "food_mappings.yaml"
    generate_food_mappings(["Haferflocken"], {"Haferflocken": "oat milk"}, str(yml))

    set_mapping("Haferflocken", "cereals, oats, dry", db, str(yml))
    written = yml.read_bytes()
    mappings, untranslated = resolve_and_sync_mappings(["Haferflocken"], db, str(yml), {})

    assert mappings == {"Haferflocken": "cereals, oats, dry"}
    assert untranslated == set()
    assert yml.read_bytes() == written
    assert load_food_mappings(str(yml)) == {"Haferflocken": "cereals, oats, dry"}


@pytest.mark.parametrize("entry", [
    {"original_name": "Haferflocken", "usda_query": "oat milk", "per_100g": {}, "reviewed_fdc_id": 1},
    {"original_name": "Haferflocken", "usda_query": "oat milk", "not_found": True, "deferred_query": "oat milk"},
])
def test_set_mapping_drops_the_food_cache_entry_only(tmp_path, entry):
    other = {"original_name": "Milch", "usda_query": "milk", "per_100g": {}}
    db = _db(tmp_path, cache=[entry, other])
    with TinyDB(db) as d:
        d.table("usda_foods").insert({"fdc_id": 170457})

    set_mapping("Haferflocken", "cereals, oats, dry", db, str(tmp_path / "m.yaml"))

    with TinyDB(db) as d:
        assert [e["original_name"] for e in d.all()] == ["Milch"]
        assert d.table("usda_foods").all() == [{"fdc_id": 170457}]


def test_set_mapping_keeps_umlauts_quotes_and_colons(tmp_path):
    name = 'Müsli "Bio": Nuss'
    yml = tmp_path / "m.yaml"

    set_mapping(name, "muesli", _db(tmp_path), str(yml))

    assert load_food_mappings(str(yml)) == {name: "muesli"}
    assert "Müsli" in yml.read_text()


def test_set_mapping_creates_missing_files(tmp_path):
    db, yml = tmp_path / "db" / "food_db.json", tmp_path / "config" / "m.yaml"

    set_mapping("Haferflocken", "skip", str(db), str(yml))

    assert stored_mappings(str(db), str(yml)) == {"Haferflocken": "skip"}


def test_mappings_file_header_points_to_update_mapping(tmp_path):
    yml = tmp_path / "m.yaml"

    set_mapping("Haferflocken", "skip", _db(tmp_path), str(yml))

    header = yml.read_text().split("mappings:")[0]
    assert "make update-mapping" in header
    assert "skip" in header
    assert "omni_pilot import" not in header


@pytest.mark.parametrize("raw, stored", [
    ("  Skip ", "skip"), ("SKIP", "skip"), (" cereals, oats ", "cereals, oats"), ("Skipjack tuna", "Skipjack tuna"),
])
def test_normalise_query(raw, stored):
    assert normalise_query(raw) == stored


def test_stored_mappings_database_wins_and_yaml_fills_gaps(tmp_path):
    db = _db(tmp_path, [{"german": "A", "english": "from db"}])
    yml = tmp_path / "m.yaml"
    generate_food_mappings([], {"A": "from yaml", "B": "only yaml"}, str(yml))

    assert stored_mappings(db, str(yml)) == {"A": "from db", "B": "only yaml"}


def test_stored_mappings_does_not_create_a_missing_database(tmp_path):
    db = tmp_path / "db" / "food_db.json"

    assert stored_mappings(str(db), str(tmp_path / "m.yaml")) == {}
    assert not db.exists()


def test_set_mapping_adds_the_database_row_for_a_yaml_only_food(tmp_path):
    db, yml = _db(tmp_path), tmp_path / "m.yaml"
    generate_food_mappings([], {"B": "only yaml"}, str(yml))

    set_mapping("B", "new", db, str(yml))

    with TinyDB(db) as d:
        assert d.table("translations").all() == [{"german": "B", "english": "new"}]


def test_cached_food_names_reads_the_main_table_only(tmp_path):
    db = _db(
        tmp_path,
        [{"german": "T", "english": "t"}],
        [{"original_name": "M", "per_100g": {}}, {"original_name": "N", "not_found": True}],
    )

    assert cached_food_names(db) == {"M", "N"}
    assert cached_food_names(str(tmp_path / "missing.json")) == set()


WITH_KEY = {"gemini_api_key": "valid_key"}


class TestTranslatingNewFoods:
    """resolve_and_sync_mappings with foods that have no lookup text."""

    @pytest.fixture(autouse=True)
    def _files(self, mocker, tmp_path):
        self.translate = mocker.patch(
            "omni_pilot.translator.translate_new_foods",
            side_effect=lambda foods, *args, **kwargs: [f"{food}, raw" for food in foods],
        )
        self.db_path = str(tmp_path / "food_db.json")
        self.mappings_path = str(tmp_path / "food_mappings.yaml")

    def resolve(self, foods, settings=WITH_KEY):
        return resolve_and_sync_mappings(foods, self.db_path, self.mappings_path, settings)

    def stored(self) -> dict[str, str]:
        """The lookup texts after a run, which both files have to agree on."""
        with open(self.db_path, "rb") as f:
            in_database = {name: entry["english"] for name, entry in read_entries(f.read())[TRANSLATIONS].items()}
        assert load_food_mappings(self.mappings_path) == in_database
        return in_database

    def write_db(self, translations=(), matches=()):
        with TinyDB(self.db_path) as db:
            db.table("translations").insert_multiple(list(translations))
            db.insert_multiple(list(matches))

    def write_mappings(self, text: str):
        with open(self.mappings_path, "w") as f:
            f.write(text)

    def test_gemini_gets_at_most_25_foods_at_once(self):
        foods = [f"Food {n:02}" for n in range(60)]

        mappings, untranslated = self.resolve(foods)

        assert [len(call.args[0]) for call in self.translate.call_args_list] == [25, 25, 10]
        assert untranslated == set()
        assert mappings == self.stored() == {food: f"{food}, raw" for food in foods}

    @pytest.mark.parametrize("bad", [
        ["beans"], None, {"a": "b"}, "beans", UnusableAnswer("KeyError"),
    ])
    def test_a_bad_answer_costs_only_the_food_behind_it(self, bad):
        """The rest of its group is asked for again in halves, after all other groups."""
        foods = [f"Food {n:02}" for n in range(60)]

        def translate(group, *args, **kwargs):
            if "Food 30" not in group:
                return ["beans"] * len(group)
            if isinstance(bad, Exception):
                raise bad
            return [] if len(group) == 1 and isinstance(bad, list) else bad

        self.translate.side_effect = translate
        _, untranslated = self.resolve(foods)

        assert untranslated == {"Food 30"}
        assert self.stored().keys() == set(foods) - untranslated
        asked = [call.args[0] for call in self.translate.call_args_list]
        assert asked[:5] == [foods[:25], foods[25:50], foods[50:], foods[25:38], foods[38:50]]
        assert [len(group) for group in asked[5:]] == [7, 6, 4, 3, 2, 1, 1, 1]

    def test_when_every_answer_is_bad_each_food_is_asked_for_alone_once(self):
        self.translate.side_effect = lambda *args, **kwargs: []
        foods = ["A", "B", "C", "D", "E"]

        _, untranslated = self.resolve(foods)

        assert untranslated == set(foods)
        alone = [call.args[0] for call in self.translate.call_args_list if len(call.args[0]) == 1]
        assert sorted(alone) == [["A"], ["B"], ["C"], ["D"], ["E"]]
        assert self.translate.call_count == 9

    def test_a_request_that_fails_after_a_bad_answer_ends_the_translating(self):
        self.translate.side_effect = [["beans"], ["beans"], requests.Timeout()]

        _, untranslated = self.resolve(["A", "B", "C"])

        assert self.translate.call_count == 3 and untranslated == {"A", "B", "C"}

    @pytest.mark.parametrize("error", [
        requests.ConnectionError(), requests.Timeout(), requests.HTTPError("403"),
        requests.JSONDecodeError("no JSON", "", 0),  # a ValueError too
        UnicodeEncodeError("latin-1", "key", 0, 1, "no"),  # the key can't be sent, in no other request either
    ])
    def test_a_failed_request_ends_the_translating_and_keeps_what_worked(self, error):
        foods = [f"Food {n:02}" for n in range(60)]
        self.translate.side_effect = [["beans"] * 25, error, ["beans"] * 10]

        _, untranslated = self.resolve(foods)

        assert self.translate.call_count == 2 and untranslated == set(foods[25:])
        assert self.stored().keys() == set(foods[:25])

    def test_when_the_time_is_up_no_other_group_is_asked_for(self):
        foods = [f"Food {n:02}" for n in range(60)]

        _, untranslated = resolve_and_sync_mappings(
            foods, self.db_path, self.mappings_path, WITH_KEY, lambda: self.translate.call_count >= 2)

        assert self.translate.call_count == 2 and untranslated == set(foods[50:])
        assert self.stored().keys() == set(foods[:50])

    def test_the_texts_of_a_group_are_stored_before_the_next_request(self):
        """A run that is cut off later has them."""
        foods = [f"Food {n:02}" for n in range(26)]
        stored = []

        def translate(group, *args, **kwargs):
            stored.append(set(stored_mappings(self.db_path, self.mappings_path)))
            return ["beans"] * len(group)

        self.translate.side_effect = translate
        self.resolve(foods)

        assert stored == [set(), set(foods[:25])]

    @pytest.mark.parametrize("answer", [None, 7, ["beans"], "", "  ", "ERROR", " ERROR ", "beans \ud83e"])
    def test_an_answer_that_is_no_text_leaves_only_this_food_untranslated(self, answer):
        self.translate.side_effect = [["beans", answer, "tea"]]

        _, untranslated = self.resolve(["A", "B", "C"])

        assert untranslated == {"B"}
        assert self.stored() == {"A": "beans", "C": "tea"}

    @pytest.mark.parametrize("answer", [None, {"a": "b"}, "beans"])
    def test_an_answer_that_is_no_list_leaves_the_group_untranslated(self, answer):
        foods = ["A", "B", "C", "D", "E"][:len(answer or "A")]  # as many as the answer has items, or its length tells
        self.translate.side_effect = lambda *args, **kwargs: answer

        _, untranslated = self.resolve(foods)

        assert untranslated == set(foods)
        assert stored_mappings(self.db_path, self.mappings_path) == {}

    def test_a_skip_of_gemini_is_stored_as_skip(self):
        self.translate.side_effect = [["Skip "]]

        mappings, _ = self.resolve(["Quick Add"])

        assert mappings == self.stored() == {"Quick Add": "skip"}

    @pytest.mark.parametrize("settings", [{}, {"gemini_api_key": None}, {"gemini_api_key": ""}])
    def test_without_a_key_every_new_food_is_untranslated(self, settings, capsys):
        self.write_mappings("mappings:\n  Test Tea: tea\n")

        mappings, untranslated = self.resolve(["Test Tea", "Unknown Food"], settings)

        assert mappings == {"Test Tea": "tea"}
        assert untranslated == {"Unknown Food"} and capsys.readouterr().out == ""
        self.translate.assert_not_called()

    def test_translating_prints_nothing(self, capsys):
        self.resolve(["Unknown Food"])

        assert capsys.readouterr().out == ""

    @pytest.mark.parametrize("settings", [WITH_KEY, {}])
    def test_a_match_approved_under_its_own_name_is_not_translated(self, settings):
        self.write_db(matches=[
            {"original_name": "Feta", "usda_query": "Feta", "usda_fdc_id": 5, "reviewed_fdc_id": 5, "per_100g": {}},
        ])

        mappings, untranslated = self.resolve(["Feta"], settings)

        assert (self.translate.call_count, untranslated) == (0, set())
        assert mappings == {}

    @pytest.mark.parametrize("match", [
        {"usda_query": "Feta", "usda_fdc_id": 5, "per_100g": {}},
        {"usda_query": "Feta", "usda_fdc_id": 5, "per_100g": {}, "reviewed_fdc_id": 6},
        {"usda_query": "cheese, feta", "usda_fdc_id": 5, "per_100g": {}},
        {"usda_query": "Feta", "usda_fdc_id": 5, "per_100g": {"iron_mg": "x"}, "reviewed_fdc_id": 5},  # damaged
        {"usda_query": "cheese, feta", "usda_fdc_id": 5, "per_100g": {"iron_mg": "x"}, "reviewed_fdc_id": 5},
        *({"usda_query": query, "usda_fdc_id": 5, "per_100g": {}, "reviewed_fdc_id": 5}
          for query in (None, 5, " ", "feta \ud83e")),
    ])
    def test_any_other_match_without_a_lookup_text_is_translated(self, match):
        self.write_db(matches=[{"original_name": "Feta", **match}])

        mappings, _ = self.resolve(["Feta"])

        assert mappings == {"Feta": "Feta, raw"}

    @pytest.mark.parametrize("settings", [WITH_KEY, {}])
    def test_an_approved_match_gives_its_food_the_text_it_was_found_by(self, settings):
        """Both files have lost the text. A new one from Gemini would replace what a person approved."""
        approved = {"usda_fdc_id": 5, "reviewed_fdc_id": 5, "per_100g": {}}
        self.write_db([{"german": "Test Tea", "english": "tea"}], [
            {"original_name": name, "usda_query": f"{name}, raw", **approved}
            for name in ("Feta", "Test Tea", "Not asked for")
        ])

        mappings, untranslated = self.resolve(["Feta", "Test Tea"], settings)

        assert (self.translate.call_count, untranslated) == (0, set())
        assert mappings == self.stored() == {"Test Tea": "tea", "Feta": "Feta, raw"}

    def test_an_empty_mappings_file_and_a_number_as_a_name(self):
        self.write_mappings("mappings:\n")
        assert self.resolve([]) == ({}, set())

        self.write_mappings("mappings:\n  123: beans\n  Test Tea: tea\n")
        mappings, untranslated = self.resolve(["Test Tea"])

        assert (mappings, untranslated) == ({"Test Tea": "tea"}, set())
        assert self.stored() == {"Test Tea": "tea"}

    @pytest.mark.parametrize("text", [5, None, ["beans"], " "])
    def test_a_stored_text_that_is_no_text_counts_as_none(self, text):
        self.write_db([{"german": "A", "english": text}, {"german": "B", "english": "tea"}])
        assert stored_mappings(self.db_path, self.mappings_path) == {"B": "tea"}

        self.resolve(["A", "B"])

        assert [call.args[0] for call in self.translate.call_args_list] == [["A"]]
        assert self.stored() == {"A": "A, raw", "B": "tea"}

    @pytest.mark.parametrize("mappings", [
        "mappings:\n", "# by hand\nmappings:\n  Test Tea: tea\n  Test Beans: beans, raw\n",
    ])
    @pytest.mark.parametrize("settings", [WITH_KEY, {}])
    def test_a_run_with_nothing_new_leaves_both_files_as_they_are(self, mappings, settings):
        self.write_mappings(mappings)
        texts = load_food_mappings(self.mappings_path)
        approved = {"original_name": "Feta", "usda_query": "Feta", "usda_fdc_id": 5, "reviewed_fdc_id": 5,
                    "per_100g": {}}
        with open(self.db_path, "w") as f:
            json.dump({
                "_default": {"1": approved},
                "translations": {str(n): {"german": name, "english": f"{text} "}
                                 for n, (name, text) in enumerate(texts.items(), start=1)},
            }, f, indent=1)  # not as TinyDB writes it, so any write would show

        def content() -> list[bytes]:
            return [open(path, "rb").read() for path in (self.db_path, self.mappings_path)]

        before = content()
        self.resolve([*texts, "Feta"], settings)

        assert content() == before

    def test_the_database_is_closed(self, mocker):
        close = mocker.spy(TinyDB, "close")

        self.resolve(["Test Beans"])

        with open(self.db_path, "rb") as f:
            assert read_entries(f.read())[MATCHES] == {}
        assert close.call_count == 1  # opened once, as there was no database to read first


@pytest.mark.parametrize(("key", "error"), [
    ("made-up\nkey", "InvalidHeader"), ("made-up\u2013key", "UnicodeEncodeError"),
])
def test_a_key_that_cannot_be_sent_is_not_logged(mocker, tmp_path, caplog, key, error):
    """The errors of both quote the whole key. They come from the real request, before anything is sent."""
    mocker.patch("time.sleep")
    mocker.patch("urllib3.connection.HTTPSConnection.connect", autospec=True,
                 side_effect=lambda connection: setattr(connection, "is_verified", True))  # or urllib3 warns
    paths = str(tmp_path / "food_db.json"), str(tmp_path / "food_mappings.yaml")

    assert resolve_and_sync_mappings(["A"], *paths, {"gemini_api_key": key}) == ({}, {"A"})

    assert error in caplog.text
    assert "made-up" not in caplog.text


def test_foods_are_translated_over_http_group_by_group(mocker, tmp_path):
    """The groups go through the real request: 3 tries for the 2nd group, and no request for the 3rd."""
    mocker.patch("time.sleep")
    sent = []

    def post(url, json, **kwargs):  # noqa: A002 - as requests names it
        sent.append(json["contents"][0]["parts"][0]["text"])
        if len(sent) > 1:
            raise requests.ReadTimeout("Read timed out.")
        return _gemini_reply(mocker, ["beans"] * 25)

    mocker.patch("requests.post", side_effect=post)
    foods = [f"Food {n:02}" for n in range(60)]

    mappings, untranslated = resolve_and_sync_mappings(
        foods, str(tmp_path / "food_db.json"), str(tmp_path / "food_mappings.yaml"), WITH_KEY)

    assert len(sent) == 1 + GEMINI_ATTEMPTS
    assert "Food 24" in sent[0] and "Food 25" not in sent[0]
    assert mappings.keys() == set(foods[:25]) and untranslated == set(foods[25:])


_KEY_REFUSED = {"error": {
    "code": 400, "message": "API key not valid. Please pass a valid API key.", "status": "INVALID_ARGUMENT",
    "details": [
        {"@type": "type.googleapis.com/google.rpc.Help"},
        {"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": "API_KEY_INVALID", "domain": "googleapis.com"},
    ],
}}


def _answer(status: int, body: object = "made up") -> requests.Response:
    response = requests.Response()
    response.status_code = status
    response._content = body if isinstance(body, bytes) else json.dumps(body).encode()
    return response


def _texts(*texts: str) -> requests.Response:
    return _answer(200, {"candidates": [{"content": {"parts": [{"text": json.dumps(texts)}]}}]})


class TestTheGeminiKey:
    """What a run learns about its key from Gemini's answers."""

    @pytest.fixture(autouse=True)
    def _files(self, mocker, tmp_path):
        self.post = mocker.patch("requests.post")
        mocker.patch("time.sleep")
        self.paths = str(tmp_path / "food_db.json"), str(tmp_path / "food_mappings.yaml")
        self.run = GeminiRun()

    def resolve(self, foods: list[str]) -> set[str]:
        """Returns the foods without a lookup text."""
        return resolve_and_sync_mappings(foods, *self.paths, {"gemini_api_key": "SECRET-KEY"}, run=self.run)[1]

    @pytest.mark.parametrize("refusal", [(400, _KEY_REFUSED), (401,), (403,)], ids=["400", "401", "403"])
    def test_a_refused_key_is_not_tried_again(self, refusal):
        self.post.return_value = _answer(*refusal)

        assert self.resolve(["A", "B"]) == {"A", "B"}

        assert self.post.call_count == 1
        assert (self.run.key_refused, self.run.key_accepted) == (True, False)

    def test_a_key_refused_later_in_the_run_keeps_the_texts_so_far(self):
        foods = [f"Food {n:02}" for n in range(60)]
        self.post.side_effect = [_texts(*["beans"] * 25), _answer(400, _KEY_REFUSED)]

        assert self.resolve(foods) == set(foods[25:])

        assert stored_mappings(*self.paths) == dict.fromkeys(foods[:25], "beans")
        assert (self.run.key_refused, self.run.key_accepted) == (True, True)

    @pytest.mark.parametrize("refusal", [
        *((400, body) for body in (b"<p>no</p>", b"[]", b"null", b'{"error": "x"}', b'{"error": {"details": "x"}}',
                                   b'{"error": {"details": ["x"]}}', b'{"error": {"details": null}}')),
        (404,),
    ], ids=str)
    def test_another_refusal_shows_that_the_key_works(self, refusal):
        self.post.return_value = _answer(*refusal)
        assert self.resolve(["A"]) == {"A"}
        assert (self.run.key_refused, self.run.key_accepted) == (False, True)

    @pytest.mark.parametrize("answer", [_answer(429), _answer(500), requests.Timeout()], ids=["429", "500", "timeout"])
    def test_what_says_nothing_about_the_key(self, answer):
        self.post.side_effect = [answer] * GEMINI_ATTEMPTS
        assert self.resolve(["A"]) == {"A"}
        assert (self.run.key_refused, self.run.key_accepted) == (False, False)

    @pytest.mark.parametrize("answer", [_texts(), _answer(200, b"<p>no</p>"), _texts("ERROR")],
                             ids=["too few", "no JSON", "no text"])
    def test_an_unusable_answer_shows_that_the_key_works(self, answer):
        self.post.return_value = answer
        assert self.resolve(["A"]) == {"A"}
        assert (self.run.key_refused, self.run.key_accepted) == (False, True)

    @pytest.mark.parametrize("body", [
        {}, [], None, {"candidates": []}, {"candidates": None}, {"candidates": [{"finishReason": "SAFETY"}]},
        *({"candidates": [{"content": {"parts": [{"text": text}]}}]} for text in ("no JSON", "", None)),
    ], ids=str)
    def test_an_answer_in_another_form_costs_only_its_foods(self, body, caplog):
        self.post.side_effect = lambda *args, json, **kwargs: (
            _answer(200, body) if "Food 30" in str(json) else _texts(*["beans"] * str(json).count("Food ")))
        foods = [f"Food {n:02}" for n in range(60)]

        assert self.resolve(foods) == {"Food 30"}
        assert "No usable answer from Gemini" in caplog.text

    @pytest.mark.parametrize("template, bug", [("{foods_json} {typo}", KeyError), ("{foods_json} {", ValueError)])
    def test_a_bug_in_our_request_is_not_blamed_on_gemini(self, mocker, caplog, template, bug):
        mocker.patch("omni_pilot.translator.GEMINI_PROMPT_TEMPLATE", template)

        with pytest.raises(bug):
            self.resolve(["A", "B"])

        assert self.post.call_count == 0
        assert "Gemini" not in caplog.text

    def test_a_refused_key_is_logged_without_the_answer(self, caplog):
        self.post.return_value = _answer(400, _KEY_REFUSED)
        self.resolve(["A"])
        assert "Gemini refused the API key" in caplog.text
        for private in ("SECRET-KEY", "API_KEY_INVALID", "Please pass", "googleapis"):
            assert private not in caplog.text
