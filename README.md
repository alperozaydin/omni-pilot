# Omni Pilot

Omni Pilot is an intelligent nutrition and workout analysis application. The first module, **Micronutrient Analysis (v1)**, analyzes your daily micronutrient intake from MacroFactor food logs, compares it against DGE/NIH/WHO reference values, and surfaces deficiencies or excesses.

MacroFactor tracks calories and macros well, but its micronutrient tracking can be incomplete. Omni Pilot bridges this gap by automatically translating and cleaning messy food log strings with Google's **Gemini API**, querying the **USDA FoodData Central** database for complete vitamin, mineral, and amino acid profiles, and generating interactive visual reports on both desktop and mobile (**iPhone via a-Shell**).

> **Not medical advice.** Omni Pilot estimates nutrient intake from food logs and public reference data, so its figures can be incomplete or wrong. Use it for general information only, and talk to a doctor or registered dietitian before changing your diet or supplements.

---

## Key Features

- **MacroFactor Log Parsing:** Reads food logs directly from `.xlsx` exports.
- **Smart AI Food Translation (Gemini API):** Automatically translates messy German or branded food entries into clean, USDA-searchable generic terms (e.g., `"Bio Haferflocken 500g"` → `"cereals, oats, regular and quick, not fortified, dry"`, `"Burger Cheese"` → `"Cheese"`).
- **USDA FoodData Central Enrichment:** Fetches complete micronutrient and essential amino acid profiles.
- **Local TinyDB Cache:** Caches translations and USDA food profiles in `db/food_db.json` to prevent redundant network calls.
- **Shared S3 Storage:** The food database, mappings, custom recipes and every analysed export live in a private S3 bucket, so the Mac, the iPhone and cloud sessions all work on the same data. Requests are signed by hand (AWS Signature Version 4), so no AWS SDK is needed and it still runs in a-Shell.
- **Reference Range Comparison:** Evaluates average daily intake against configurable reference values in `config/reference_ranges.yaml`. Targets come from the German DGE/ÖGE reference values (3rd edition, 2025) for men aged 25 to under 51; where DGE gives no value (choline, omega-3 ALA), the NIH value is used, and EPA + DHA keeps the widely recommended 250 mg. DGE sets no upper limits, so every upper limit is NIH's. Essential amino acid targets follow FAO/WHO/UNU (2007), per kg of body weight.
- **Supplements Support:** Automatically adds daily supplement contributions (e.g., multivitamins, Omega-3) configured in `config/supplements.yaml`.
- **Dual Reporting:** Generates rich color-coded terminal reports and interactive, styled HTML reports (including a convenient `reports/latest.html` copy).
- **iPhone / a-Shell & Shortcuts Ready:** 100% pure Python dependencies with zero C/Rust build requirements, designed to run smoothly on iOS inside **a-Shell** and integrate into **iOS Shortcuts**.

---

## Architecture

```text
MacroFactor .xlsx
       │
       ▼
┌─────────────┐     ┌──────────────────────┐     ┌──────────────┐
│   Parser    │────▶│ Gemini AI Translator │────▶│  TinyDB      │
│(xlsx → dict)│     │(Clean & Map Terms)   │     │(food_db.json)│
└─────────────┘     └──────────────────────┘     └──────┬───────┘
                                                        │
                    ┌──────────────────────┐            │
                    │ USDA FoodData API    │◀───────────┤
                    │ (Nutrient Enrichment)│            │
                    └──────────┬───────────┘            │
                               │                        ▼
                               │                 ┌──────────────┐
                               └────────────────▶│   Analyzer   │
                                                 │(daily avg vs │
                                                 │ ref ranges)  │
                                                 └──────┬───────┘
                                                        │
                                                 ┌──────┴───────┐
                                                 ▼              ▼
                                           ┌──────────┐  ┌──────────┐
                                           │ Rich CLI │  │ HTML     │
                                           │ Report   │  │ Report   │
                                           └──────────┘  └──────────┘
```

With S3 configured, `analyze` first pulls the database, mappings and custom recipes from S3, and after the reports uploads the export it analysed and pushes the files that changed.

1. **Parser:** Extracts food log entries, daily totals, and food weights from MacroFactor `.xlsx`.
2. **Gemini Translator:** Automatically cleans and translates new food entries on the fly, saving mappings to TinyDB and `config/food_mappings.yaml`.
3. **USDA Enricher:** Looks up mapped generic names in the USDA database and caches nutrient data in `db/food_db.json`.
4. **Analyzer:** Computes daily micronutrient averages, merges daily supplements, and evaluates intake against targets.
5. **Reporter:** Renders color-coded status tables (🟢 OK, 🟡 Low, 🔴 Deficient, 🟠 High) in terminal and exports standalone HTML reports.

---

## Setup & Configuration

### 1. Install Dependencies (Mac / Linux)

This project uses `uv` for fast dependency management:

```bash
git clone <repository-url>
cd omni-pilot
uv sync
```

### 2. Configure Configuration Files

Create your local settings and mapping files from the templates:

```bash
cp config/settings.example.yaml config/settings.yaml
cp config/supplements.example.yaml config/supplements.yaml
cp config/food_mappings.example.yaml config/food_mappings.yaml
```

### 3. Set Up API Keys in `config/settings.yaml`

Open `config/settings.yaml` and add your API keys:

```yaml
# USDA FoodData Central API key (Required)
# Get a free key at: https://fdc.nal.usda.gov/api-key-signup.html
usda_api_key: "YOUR_USDA_API_KEY"

# Gemini API key for smart food translation (Recommended). Without it, every new food
# needs a lookup text from you: make update-mapping
# Get a free developer key at: https://aistudio.google.com/
gemini_api_key: "YOUR_GEMINI_API_KEY"
gemini_model: "gemini-flash-latest"  # default model

# Output preferences
output:
  show_amino_acids: true
  show_ok_nutrients: true
```

### 4. Connect the S3 Storage (optional)

Without an `s3` section the app works on the local files only and says so (`S3: not configured — local files only`). To share the data between devices, uncomment the `s3` section in `config/settings.yaml` and fill in the access key of the `omni-pilot-app` user (see [Deploying the AWS Stacks](#deploying-the-aws-stacks)):

```yaml
s3:
  bucket: "omni-pilot-data"
  region: "eu-central-1"
  access_key_id: "YOUR_ACCESS_KEY_ID"
  secret_access_key: "YOUR_SECRET_ACCESS_KEY"
```

Each value can also come from an environment variable, which wins over `settings.yaml`: `OMNI_PILOT_S3_BUCKET`, `OMNI_PILOT_S3_REGION`, `OMNI_PILOT_S3_ACCESS_KEY_ID`, `OMNI_PILOT_S3_SECRET_ACCESS_KEY`. This is meant for Claude cloud sessions, which start from a fresh clone with no `settings.yaml` of their own. If only some of the values are set, every command stops and names the missing one rather than quietly falling back to local files.

Then fetch the data once:

```bash
make pull
```

For a new, empty bucket, run `make push` once from the device that has the data (with no sync state it uploads every file as new) before `make pull` on the others.

---

## Desktop Usage

### Run Analysis & Generate Report
A single autonomous command parses your log, translates any new foods with Gemini, enriches them with USDA data, and generates terminal/HTML reports:

```bash
make analyze FILE=data/MacroFactor-Export.xlsx
# or
PYTHONPATH=src uv run python -m omni_pilot.cli analyze "data/MacroFactor-Export.xlsx" --html
```

With S3 configured this also pulls before it starts and saves to S3 when it is done (see [Sharing Data Across Devices](#sharing-data-across-devices-s3)).

### Pull and Push by Hand

```bash
make pull   # download the data files and any MacroFactor exports missing from data/
make push   # upload the data files that changed since the last pull
# upload an export first, then the data files:
PYTHONPATH=src uv run python -m omni_pilot.cli push --export data/MacroFactor-Export.xlsx
```

Use these around hand edits of `config/custom_foods.yaml`: pull, edit, push. The next pull overwrites an edit that was not pushed. `config/food_mappings.yaml` is written by the app and hand edits to it are overwritten; change a food's lookup text with `make update-mapping` instead (below).

### Change a Food's Lookup Text

Each logged food has a lookup text: the English, USDA-searchable name Gemini wrote for it, or `skip`. When Gemini got it wrong, or a food should not count (a supplement already in `supplements.yaml`), set it with:

```bash
make update-mapping FOOD="Haferflocken" QUERY="cereals, oats, dry"
make update-mapping FOOD="Magnesium Kapsel" QUERY=skip
# without make (iPhone / a-Shell):
python -m omni_pilot.cli update-mapping "Haferflocken" "cereals, oats, dry"
```

Without a Gemini key, set the text of every new food this way. Until a food has one, it isn't looked up, and the report lists it under "Not translated".

The food must be one you logged (the name exactly as in MacroFactor; a near miss is refused with suggestions). The command writes the database and `config/food_mappings.yaml`, pulls from S3 before and pushes after when S3 is configured, and takes effect on the next `analyze`. A custom recipe for the food still takes precedence.

---

## Running on iPhone with a-Shell & iOS Shortcuts

Omni Pilot is built with **100% pure Python dependencies** so it can run entirely on your iPhone inside **a-Shell** and trigger automatically via **iOS Shortcuts**.

### A. Initial One-Time Setup in a-Shell

1. Open the **a-Shell** app on your iPhone.
2. Bookmark your project folder synced via iCloud Drive:
   ```bash
   pickFolder
   ```
   Select your `omni-pilot` folder in iCloud Drive / Files.
3. Jump into the folder and install dependencies:
   ```bash
   jump omni-pilot
   pip install -r requirements.txt
   ```

---

### B. Daily Usage in a-Shell

Whenever you want to run Omni Pilot directly in a-Shell:

```bash
jump omni-pilot
export PYTHONPATH=src
python -m omni_pilot.cli analyze "data/data.xlsx" --html
view reports/latest.html
```

*(The `view reports/latest.html` command uses iOS QuickLook to instantly pop up the interactive HTML report on your screen).*

With the `s3` section in the iPhone's `settings.yaml`, `analyze` pulls the latest data from S3 first and saves its results there afterwards, so the iPhone needs a network connection.

---

### C. Automated iOS Shortcut

Install the preconfigured **Omni Pilot** Shortcut to automate the entire analysis and preview workflow directly from your iOS Share Sheet:

- **iCloud Link:** [Install Omni Pilot Shortcut](https://www.icloud.com/shortcuts/74960fb7132a438fb2cdec58b9ac8439)
- **Local File:** [`shortcuts/Omni-Pilot.shortcut`](shortcuts/Omni-Pilot.shortcut)

---

## Sharing Data Across Devices (S3)

The S3 bucket holds the one shared copy of `food_db.json`, `food_mappings.yaml`, `custom_foods.yaml` and the MacroFactor exports. Each device keeps a local working copy at `database_path`, `mappings_path` and `custom_foods_path` (leave them at the defaults). iCloud Drive only carries the code to the iPhone (`make sync-iphone`).

- **Pull: S3 always wins.** A pull replaces the local files with the ones in S3, without checking for local changes that were never pushed. A local file that was never in S3 is kept, and the next push uploads it.
- **Push never overwrites a newer file.** Each upload is conditional on the file in S3 still being the version that was pulled. If another device (or a daily routine) changed the food database or the mappings meanwhile, the push merges: changes to different foods are all kept, from both sides, and your local files get the merged version too.
- **When a push is refused.** The error says `changed in S3 since it was downloaded`, and nothing more is uploaded. This happens when someone else set the lookup text of a food you changed too, or approved or deferred its match (the error names these foods), and when `custom_foods.yaml` changed both here and in S3, because it is never merged. After `analyze`, run it again: it pulls the new version first. After `make push`, run `make pull` (it replaces your local changes), redo them, then push again. Only when the error says that your local changes are kept (S3 changed 4 times in a row), just run `make push` again.
- **`analyze` saves its results.** After the reports, it uploads the analysed export (named `exports/<first date>_<last date>_<hash>.xlsx`, so the same file is stored once; the dates are those of the logged food, or of the days and workouts when the export has no food) and then the changed data files. If that fails, the reports are still written, a red `Results were not saved to S3: … Run analyze again.` line follows, and the command exits with code 1. If the pull at the start fails, nothing runs and no report is written.
- **An export without food is kept too.** When a MacroFactor export has only strength data, `analyze` uploads it and writes no report, so `reports/latest.html` stays the last real one. Without S3, or when the file has no dates, it stops with an error (exit code 1). `push --export FILE` uploads such an export as well.
- The bucket keeps old versions of every file for 30 days after they are replaced, so a bad push can be undone in the AWS console. To undo changed lookup texts, restore `food_db.json` first, because its texts win over those in `food_mappings.yaml`. Then download the old `food_mappings.yaml` and upload it again instead of copying it inside S3: once the [food lookups](#what-am-i-low-in-switched-off-for-now) are on, a copy can count as the function's own file, and then starts no lookups before the next daily check.

---

## Workouts and Nutrition in the Cloud

Two kinds of files are kept and made queryable by themselves, once they land in the bucket: a workout that `My Workouts` exported from the Apple Watch (JSON, under `workouts/` or `manual/`), and a MacroFactor export (`.xlsx`, under `macrofactor/`). An AWS Lambda function, `omni-pilot-ingest`, does both. The phone uploads them with a key that can't read or list anything in the bucket.

**A workout:**

1. The function copies the unchanged file to `archive/workouts/<workout ID>.json`. When the same workout was exported more than once, the newest export wins, whatever the order of arrival. A file it can't read goes to `archive/unreadable/`.
2. It then adds the workout to the Health Index, a SQLite file at `index/health.sqlite`. The index has everything in the file except the second-by-second series and the GPS routes, which stay in the archived file.

**A MacroFactor export:**

1. The function copies the unchanged file to `exports/`, under the same name `analyze` gives it, so a file is stored once however it got there. Two exports shared right after each other are both kept. A file it can't read goes to `archive/unreadable/`.
2. It then merges the export into the Health Index. Exports overlap, and a newer one can lack values an older one had, so each figure comes from the newest export that has it, and an empty cell never replaces a value. The logged foods of a day come from the newest export that has any for it. A strength session comes from the export that has the most sets of it, because exports sometimes leave some out. The order in which exports arrive makes no difference.
3. It links each strength workout from the watch to the session you logged in MacroFactor, by day and by duration (at most 5 minutes apart). So one training has heart rate and sets together. When it isn't clear which ones belong together, they stay separate, and the answer says why.

An export that `analyze` or `push --export` uploads is merged too. When MacroFactor renames a column, the rest of the export is still used: `make update-mapping` and the food skills skip a file that lacks a column they need and name it, and only `analyze` stops for it.

Files under `workouts/` and `manual/` are deleted after 30 days. Under `macrofactor/` the phone overwrites the same file each time, and the replaced versions are deleted after 30 days. The archive is kept forever, and the ingest function has no right to delete anything.

**Renamed exercises:** when MacroFactor calls an exercise something else than before, its history would begin again. To join the names, copy the example, fill it in, and upload it with your AWS login:

```bash
cp config/exercise_aliases.example.yaml config/exercise_aliases.yaml
aws s3 cp config/exercise_aliases.yaml s3://omni-pilot-data/exercise_aliases.yaml
```

A new upload replaces the old names within a minute. If something in the file is wrong, no names are joined until it is fixed, and the log says what is wrong without naming an exercise. After deleting the file from the bucket, run `make rebuild-index`, or let the check below notice it.

**Supplements and targets:** `supplements.yaml` (your daily supplements) and `reference_ranges.yaml` (the target and the upper limit of each nutrient) are in the bucket too. Edit them with your AWS login:

```bash
make edit-config NAME=supplements
make edit-config NAME=reference_ranges
# the first upload of a file you already have:
make edit-config NAME=supplements FROM=config/supplements.yaml
```

It opens the file in your editor (`$VISUAL`, else `$EDITOR`, else `nano`), checks it, and saves it only when it is valid and nobody else changed it meanwhile. An editor with a window of its own has to wait until you close the file, such as `export EDITOR="code --wait"`. Without a file in the bucket and without `FROM`, it starts from the example in `config/`. When saving fails, for example because your login has expired, log in again in another terminal and let it try again.

- In `supplements.yaml`, `{}` means that you take no supplements. An empty file is refused, because it may be an accident.
- In `reference_ranges.yaml`, `averaging_period_days` is the number of fully logged days over which a nutrient's intake is averaged before it is compared with its target. Without it, it is 7. The example has 28 for nutrients the body stores.

A change reaches the index within seconds. When a file is missing or invalid (you can still upload one some other way), nothing of it is used, everything else keeps working, and the daily check tells you. The messages name the line and the field, never a value.

In the cloud, only the tool [`get_micronutrients`](#what-am-i-low-in-switched-off-for-now) and `make analyze-cloud` use the two files, and both are switched off for now. `make analyze` still reads the local `config/supplements.yaml` and `config/reference_ranges.yaml`, so until the analysis moves to the cloud, make every change in both places.

**Your foods:** the index also has the nutrients of every food you logged. They come from the app's three food files in the bucket: `food_db.json`, `food_mappings.yaml` and `custom_foods.yaml`. While the [food lookups](#what-am-i-low-in-switched-off-for-now) are switched off, the function only reads them. It looks up nothing at USDA and translates nothing, so a new food has no nutrients there until `analyze` has looked it up or a recipe covers it.

- A new recipe or a changed lookup text reaches the index within seconds after it is in the bucket (`make push`, `make update-mapping` or `analyze`), without a new export. A food with a new lookup text counts again once it has been looked up, and a recipe counts once all of its ingredients have been fetched.
- When only `food_db.json` changes, the daily check picks it up, unless a new export or a change to one of the other two files comes first.
- When one of the three files is broken, the nutrients of the last valid files stay in use, and workouts and exports arrive as before. The function's log names the file, and the recipe by its number. Once the food lookups are on, the [daily check](#the-daily-check) sends an email about it. While they are off, it doesn't. After a rebuild of the index there are no nutrients until the file is fixed.

The index can always be built again from the archive, your own files (`exercise_aliases.yaml` and the two config files above) and the three food files, with your AWS login:

```bash
make rebuild-index
```

It waits for the result, prints how many workouts and exports are in the index (`Health Index rebuilt: 3 workouts, 2 exports`) and names every file that could not be indexed (exit code 1 then). Run it after a deploy that changes the index's tables (`SCHEMA_VERSION` in `src/omni_pilot_cloud/health_index.py`); otherwise the next new workout or export starts the rebuild.

The ingest function's log (`/aws/lambda/omni-pilot-ingest`, kept 30 days) has one line per file with the job, the outcome and the duration, and one with counts each time it looks up foods. It never has a file name from the phone, a food, a lookup text, a key, an exercise or another value from a file.

### The Daily Check

A file can get lost on the way: S3's event never arrives, a run fails, the phone stops uploading, or nobody shares an export before MacroFactor can't export those days any more (it goes back about 60 days). So every morning at 8:00 Berlin time, the ingest function compares the uploads of the last 60 days, the archive and the index, and processes what is missing. If something is still wrong afterwards, you get one email that says what happened and what to do. No email means that all is well.

Once the [food lookups](#what-am-i-low-in-switched-off-for-now) are on, the check also looks up every food that has no nutrients yet, so most failed lookups are made up for by the next morning. You only hear about what you have to fix and what still fails after 3 mornings. While the lookups are off, it looks up nothing, and a broken food file (see "Your foods" above) is only in the function's log.

| The email says | It comes |
| :--- | :--- |
| A file can't be copied to the archive or added to the index, `exercise_aliases.yaml` is broken, or the index can't be built | every 7 days until it is solved |
| `supplements.yaml` or `reference_ranges.yaml` is missing or can't be used | every 7 days until it is solved |
| With the food lookups on: USDA or Gemini rejects its API key, or the key is missing. Run `make set-api-keys`. It is noticed when a food needs the service | the first morning, then every 7 days until a key works or no food needs it |
| With the food lookups on: `custom_foods.yaml`, `food_mappings.yaml` or `food_db.json` can't be used, or a recipe uses a USDA food that no longer exists. The email names the recipe by its number in the file. Correct a broken `custom_foods.yaml` between `make pull` and `make push`, and ask Claude Code about the rest | the first morning, then every 7 days until it is solved |
| With the food lookups on: foods still can't be looked up or translated after 3 mornings in a row. When USDA or Gemini has an outage, there is nothing to do. Otherwise ask Claude Code to give them a lookup text or a recipe. `get_micronutrients` names them | the third morning, then every 7 days until it works |
| With the food lookups on: the lookups themselves failed on 3 mornings in a row, with the reason. Ask Claude Code to look at it | the third morning, then every 7 days until they work |
| MacroFactor's export lacks a column that the backend needs | every 7 days until it is solved |
| No workout has arrived for 5 days or more. After a rest week, there is nothing to do | every 7 days until one arrives |
| Nutrition is missing for days that are 30 to 60 days old, or the sets of a strength workout on such a day. It names the day your next export has to start from | every 7 days until an export brings them, or the days are too old to export |
| A strength session has no workout from the watch | once |
| A file can't be read | once |
| MacroFactor's export has columns or sheets that the backend doesn't know | once |

An email never holds a health value, a file name from the phone, or the name of a food, an exercise or a session. Claude's answers mention an open problem too, in one line, but only when it affects the days and the kind of data you asked about.

To run the check now, with your AWS login:

```bash
make ingest-check
```

It waits for the result and prints how many files it processed, if it sent an email, and every open problem. With the food lookups on, it can take several minutes. The exit code is 1 only when the check itself failed.

If no check has finished for 26 hours, a CloudWatch alarm sends an email that doesn't depend on our code. It arrives up to 3 hours later than that.

`CHECK_SWITCHED_ON` in `infra/app.py` turns the schedule and the alarm's emails on and off together, with a deploy of `OmniPilotIngest`. After turning them on, run `make ingest-check` right away, or the alarm goes off before the first morning. The command works either way. The emails need a confirmed address, see [Deploying the AWS Stacks](#deploying-the-aws-stacks).

---

## Ask Claude about Workouts, Strength, Nutrition and Trends

A second AWS Lambda function, `omni-pilot-server`, is a remote MCP server: it answers questions from AI clients with the figures in the Health Index and the archived files. Once Claude is connected to it, you can ask things like:

- "How was my last workout?"
- "List my runs of the last 4 weeks with their Zone 3+ Time."
- "How did my heart rate and pace change in the last 10 minutes of Monday's run?"
- "How was my last strength session?"
- "Am I getting stronger?"
- "How did my squat develop since October?"
- "What did I train in the last 4 weeks?"
- "How were my calories and protein this week?"
- "What did I eat on Tuesday?"
- "How is my VO₂max developing?"

Claude picks one of nine tools for that:

- **`get_workout`**: one workout, or every workout of a day: average heart rate, Zone 3+ Time, duration, effort, distance, heart rate zones, splits, interval steps, and the last 5 workouts of the same type before it. A strength workout has its sets with load, reps and RIR, and compares each exercise with the last time you did it.
- **`list_workouts`**: the workouts of a period as a table, 50 to a page. Without dates, the last 4 weeks.
- **`get_workout_series`**: how heart rate, pace, power and cadence changed during one workout.
- **`get_nutrition`**: calories, protein, fat and carbs with their targets, expenditure, body weight and steps, by day or as averages by week or month. Without dates, the last 7 days, 4 weeks or 6 months.
- **`list_meals`**: every food logged on a day, or on up to 7 days. Without dates, the latest day with food.
- **`get_fitness_trend`**: VO₂max, resting heart rate and trend weight, averaged by week or month. Without dates, the last 6 months.
- **`get_strength_progress`**: every exercise in one line, with its best set of the first and of the last 4 weeks. Without dates, the 13 weeks up to your last strength workout.
- **`get_exercise_history`**: one exercise, session by session. Without dates, the 26 weeks up to the last time you did it. It needs the exercise's full name, and suggests the closest ones otherwise.
- **`get_training_summary`**: per week or month the number of workouts by type, active time, Zone 3+ Time and sets per muscle group. Without dates, the last 4 weeks or 6 months.

These tools only read. Their answers hold figures without a verdict on them, and a figure the file doesn't have is named as missing, never shown as zero. A day without food in MacroFactor and a day that was still being logged when it was exported are left out of the averages of calories and macros, and the answer names them. Warm-up sets are in no strength figure.

The workout from the watch counts, and MacroFactor adds the sets to it. A session that you logged without recording it on the watch is left out of every figure, and the answer names its day. The sets of a workout can be missing for these reasons, and heart rate, zones, duration and effort are shown all the same:

- **No export for the day yet**, or **the strength data doesn't reach past the day yet**: share a new export. MacroFactor's strength data can be some days behind its food data, even in the same file.
- **Not logged in MacroFactor:** the export has a later session, but none for this workout.
- **Not linked:** the durations are more than 5 minutes apart, more than one session fits, or a duration is missing. The answer then shows the sessions of the day too.

### What Am I Low In? (switched off for now)

A tenth tool, **`get_micronutrients`**, is part of the server but switched off: no client sees it until `MICRONUTRIENTS_SWITCHED_ON` in `infra/app.py` is `True` and `OmniPilotIngest` and `OmniPilotServer` are deployed. With it you can ask "What am I low in?" or "Do I get enough iron?", and also "Which foods does my iron mostly come from?" or "How much vitamin A did I eat yesterday?". The same switch turns on the lookups of new foods (below), which need [their keys](#keys-for-the-food-lookups) first.

- **What it shows:** all 35 nutrients per day, from food and supplements, with your target, the share of it, and a status: `above limit`, `far below target`, `below target`, `ok`, or `no data` for a nutrient whose period has no day that counts. It is the only tool with a status, which is about intake and shows no deficiency. The figures are worked out like those of `make analyze`. When you ask about single nutrients, it shows only these, each with the 3 foods it mostly comes from.
- **Which days:** each nutrient is averaged over its own number of fully logged days up to today (`averaging_period_days` in `reference_ranges.yaml`). When days are missing, it goes back further, over at most twice as many calendar days. The answer names the days it left out and why: no export yet, no food, partly logged, only a total, a missing column, or no food that could be counted.
- **Certain days:** when you ask about a day or a period, the answer covers exactly those days. It leaves out the status of every nutrient that needs more fully logged days than there are, and shows `too few days` instead, because one day says little about whether you get enough. Partly logged days are left out too, unless you ask for one alone, such as today: then it is shown and marked.
- **What is missing:** foods that couldn't be counted are named with the reason, such as `Test Cake (lookup failed)`, with their share of the food by weight. "At least 6 mcg" means that some of the foods weren't counted or that USDA has no value for them. When 10% of the calories or more come from foods with an uncertain match or weight, the answer names the share and up to 3 of these foods.
- **Supplements:** past days count with the supplements in `supplements.yaml` today. Without a valid file they count as none, and the answer says so. Without a valid `reference_ranges.yaml` there are no figures, only the reason.

**New foods are looked up by themselves** once the switch is on. After a new export, a changed recipe or a changed lookup text, `omni-pilot-ingest` translates new foods with Gemini, looks them up at USDA by the rules of `make analyze`, and saves the results to `food_db.json` and `food_mappings.yaml`. So sharing an export from the phone is enough.

- **Your decisions stay:** a match that you or the daily review approved is never picked again, unless you change the lookup text or the entry is damaged. If the lookup text gets lost, the match gives it back. When you change a food while the function is looking it up, your version wins. The function never writes `custom_foods.yaml`.
- **When USDA or Gemini fails:** calories and workouts are in the index before the lookups start, and what worked is saved. The lookups of one run end after 5 minutes, also when USDA is only slow, and translating ends after 2 of them, so that USDA still has its turn. A food name that Gemini gives no usable answer for stays untranslated and holds up no other food. AWS starts the function up to twice more for the rest. What still fails after that is tried again by the [daily check](#the-daily-check) every morning, and with the next export, recipe or lookup text. Until then the answer names these foods as not counted. The check sends an email when a key doesn't work, or when a food still fails after 3 mornings.
- **Without a Gemini key** in AWS, new foods aren't translated, so each needs `make update-mapping`. As long as a food has no lookup text, every run that looks up foods counts as failed and is tried twice more, and the daily check reminds you of the missing key every week.

**The full table on the Mac.** Claude keeps the details short. To see everything, with your AWS login:

```bash
make analyze-cloud                                   # each nutrient over its own number of days, up to today
make analyze-cloud END=2026-12-14                    # the same, up to that day
make analyze-cloud START=2026-12-01 END=2026-12-14   # exactly these days; without END up to today
```

It prints all 35 nutrients by category, with the same figures and statuses as Claude's answers. Below them it names every food that wasn't counted and every uncertain one, also below 10% of the calories, with the details: the USDA food and how far its macros are off, or the logged and the estimated weight. It also shows the recipes with their ingredients, the skipped foods and the share of fiber that MacroFactor logged. The function looks up new foods first, so it can take several minutes. When lookups fail, the table comes all the same, with the reason below it. A busy function is asked again for up to 2 minutes. The command needs no export and no local files, and it is switched off together with the tool.

The version that brings `get_micronutrients` has new tables in the index, also while the tool is switched off. So deploy both functions and then run `make rebuild-index`. Until the rebuild, every tool only answers that it is needed.

### Connect Claude

The `OmniPilotServer` stack has to be deployed first (see [Deploying the AWS Stacks](#deploying-the-aws-stacks)).

1. Create a token on the Mac, with your AWS login:
   ```bash
   make mcp-token NAME=claude
   ```
   The token lands on the clipboard and is never shown. AWS stores only its fingerprint, so the token can't be looked up later. Each client gets a token of its own.
2. In Claude's settings, add a custom connector with the address `https://<your hostname>/mcp`, such as `https://mcp.example.com/mcp`. As its token, paste what is on the clipboard, **without** the word "Bearer" in front.
3. Set the connector's tools to "Always allow", so that no device asks each time. This is a safe choice here, because every tool only reads.

The connector then works on the web, the iPhone and the Apple Watch, and appears in Claude Code by itself. Antigravity gets the same address and its own token (`make mcp-token NAME=antigravity`). A client that asks for the whole header instead of the token needs `Authorization: Bearer <token>`.

### Replace a Token

Create the new token under a second name and remove the old one last, so that the client is never cut off:

```bash
make mcp-token NAME=claude-2        # works within 10 seconds
# switch the client: in Claude, remove the connector and add it again with the new token
make mcp-token-remove NAME=claude   # the old token stops working within 5 minutes
```

A name that already exists is refused, because a new token under it would cut off the client that uses the old one.

### When Something Is Wrong

- **401:** no token arrived, or the server doesn't know it: it was removed, copied wrong, or pasted with "Bearer" in front. Create a new one (see [Replace a Token](#replace-a-token)) and connect the client again.
- **"The Health Index has to be rebuilt":** run `make rebuild-index`.
- **"Open problem: …" at the end of an answer:** the [daily check](#the-daily-check) found that something is missing from the data behind this answer. `make ingest-check` shows what to do about it. The line goes away when a check no longer finds the problem, or 2 days after the last check.
- **The data ends earlier than expected:** the last line of each answer names the last day of each kind of data, such as `Data has arrived up to: workouts Mon 5 Jan 2026, nutrition Sun 4 Jan 2026, strength sessions Sat 3 Jan 2026.` A later workout or export hasn't reached the bucket yet, or its file couldn't be read. The log of `omni-pilot-ingest` has a line for every file that arrived.

Two logs are kept for 30 days: the function's (`/aws/lambda/omni-pilot-server`), with the client, the tool, the outcome, the size and the duration of each request, and API Gateway's (`/aws/apigateway/omni-pilot-server`), with the time, the method, the status and the duration, also of requests it refused because there were too many. Neither ever holds a token, a detail of a question such as a date, a figure, a food or an exercise from an answer, or an IP address.

---

## Deploying the AWS Stacks

Three stacks are defined with AWS CDK in `infra/`, all in `eu-central-1`:

- **`OmniPilotData`**: the private, versioned bucket `omni-pilot-data` and two IAM users. `omni-pilot-app` can list the bucket, read and write the three data files and `exports/`, and delete nothing. `omni-pilot-phone`, for the `My Workouts` app, can upload to `workouts/`, `manual/` and `macrofactor/` and delete under `workouts/`, and can't read or list anything.
- **`OmniPilotIngest`**: the function `omni-pilot-ingest`, what starts it (new files, and the schedule of the [daily check](#the-daily-check)), its log, the SNS topic `omni-pilot-alerts` for the check's emails, the alarm `omni-pilot-ingest-check` for when no check finishes, and a budget that sends an email when the AWS account costs more than $3 or $5 in a month, or is about to reach $5. The function can read the uploads, the archive, the exports, the index, your own files, the three food files and the two [keys for the food lookups](#keys-for-the-food-lookups). It can write the archive, the exports, the index, `food_db.json` and `food_mappings.yaml`, and delete nothing.
- **`OmniPilotServer`**: the function `omni-pilot-server`, the API Gateway that passes requests to it on your own hostname, and the two logs. The function can read the Health Index, the archived workouts and the fingerprints of the tokens. It can write nothing but its own log, and delete nothing.

You need the AWS CLI with a profile for your account and the `cdk` CLI (`npm install -g aws-cdk`, at least as new as the `aws-cdk-lib` in `uv.lock`). The server also needs a domain of yours with a hosted zone in Route 53, in the same account. Docker is not needed.

1. Once per account and region, bootstrap CDK:
   ```bash
   cdk bootstrap aws://<account-id>/eu-central-1
   ```
2. Create the file with your private values, which git ignores:
   ```bash
   cp infra/deploy.env.example infra/deploy.env
   ```
   Fill in all three. Every stack command needs all of them, also with `STACK=…`, and stops with the name of a missing one:
   - `OMNI_PILOT_ALERT_EMAIL`: the email address for the budget, the daily check and its alarm.
   - `OMNI_PILOT_MCP_HOSTNAME`: the hostname of the MCP server, exactly one level below the domain of your hosted zone, such as `mcp.example.com`.
   - `OMNI_PILOT_HOSTED_ZONE_ID`: the ID of the Route 53 hosted zone for that domain (`example.com`).

   The stack makes the wildcard certificate (`*.example.com`) and the DNS record of the hostname itself, in your own hosted zone. There is nothing to prepare there.
3. Review what will change. This first builds one package per function (`infra/build.sh`):
   ```bash
   make infra-diff                       # all three stacks
   make infra-diff STACK=OmniPilotData   # only one
   ```
4. Deploy, with the same choice:
   ```bash
   make infra-deploy
   ```
   `OmniPilotData` has the bucket, so it has to exist before the other two are useful. If you deploy one stack at a time, start with it. The first deploy of `OmniPilotServer` waits some minutes until AWS has checked the new certificate through DNS.

   `OmniPilotIngest` and `OmniPilotServer` both have the code that works out the nutrients. After a change to it, deploy both, or `make analyze-cloud` and Claude give different answers.
5. In the AWS console, open IAM → Users → `omni-pilot-app` → Security credentials and create one access key. Paste it into the `s3` section of `config/settings.yaml` on the Mac and on the iPhone (and into the `OMNI_PILOT_S3_*` variables of a cloud environment). The stack deliberately creates no key, so the secret never lands in CloudFormation.
6. In the same place, create one access key for `omni-pilot-phone` and type it into `My Workouts` on the iPhone, under **Automatic export… → Set up S3…**, with the bucket `omni-pilot-data` and the region `eu-central-1`. **Check** has to say "Connected". Keep the key nowhere else: if it gets lost, create a new one and delete the old one.
7. After the first deploy of `OmniPilotIngest`, Amazon sends an email to confirm the address for the daily check. **Don't click its link.** An address confirmed that way can be unsubscribed by anyone who opens the unsubscribe link in a later email, also by a mail scanner. Instead:
   1. Copy the link "Confirm subscription" from the email.
   2. In the AWS console, open SNS → Topics → `omni-pilot-alerts`, and choose the subscription.
   3. Choose "Confirm subscription" and paste the link.

   Unsubscribing then needs an AWS login. Until the address is confirmed, `make ingest-check` fails with `no email address is confirmed for the alerts` when it has something to send.

Destroying the data stack keeps the bucket and its data.

### Keys for the Food Lookups

The ingest function can look up new foods by itself, with a USDA key and a Gemini key that AWS stores encrypted (SSM parameters under `/omni-pilot/secrets/`). This is switched off for now (`MICRONUTRIENTS_SWITCHED_ON` in `infra/app.py`), and until it is on, the function doesn't read the keys.

1. If an AI agent works in your AWS account with an IAM user of its own, here `claude`, keep the keys from it **before** you store them. In the AWS console, open IAM → Users → `claude` → Permissions → Add permissions → Create inline policy → JSON, and paste this with your account ID:
   ```json
   {
     "Version": "2012-10-17",
     "Statement": [
       {
         "Effect": "Deny",
         "Action": ["ssm:GetParameter", "ssm:GetParameters", "ssm:GetParameterHistory", "ssm:PutParameter",
                    "ssm:DeleteParameter", "ssm:DeleteParameters"],
         "Resource": ["arn:aws:ssm:eu-central-1:<account-id>:parameter/omni-pilot/secrets",
                      "arn:aws:ssm:eu-central-1:<account-id>:parameter/omni-pilot/secrets/*"]
       },
       {
         "Effect": "Deny",
         "Action": "ssm:GetParametersByPath",
         "Resource": ["arn:aws:ssm:eu-central-1:<account-id>:parameter/",
                      "arn:aws:ssm:eu-central-1:<account-id>:parameter/omni-pilot",
                      "arn:aws:ssm:eu-central-1:<account-id>:parameter/omni-pilot/",
                      "arn:aws:ssm:eu-central-1:<account-id>:parameter/omni-pilot/secrets",
                      "arn:aws:ssm:eu-central-1:<account-id>:parameter/omni-pilot/secrets/*"]
       }
     ]
   }
   ```
   Listing is denied at every level, because AWS checks only the path that is asked for: who may list `/` or `/omni-pilot` also gets the values of everything below it, even of parameters they are denied. The `Deny` holds only while `claude` can't change its own IAM policies, or the code or the role of the ingest function.
2. Store the keys, in a terminal of your own and with your own AWS login, not the one of `claude`:
   ```bash
   make set-api-keys
   ```
   It asks for the USDA key and then for the Gemini key, and shows neither. An empty answer keeps the stored key, so you can also replace only one. The Gemini key has to belong to a project with billing, or Google may use the names of your foods to train its models.
3. Check that `claude` can't get at the keys, with the AWS CLI profile of that user (here also `claude`):
   ```bash
   aws ssm get-parameter --profile claude --region eu-central-1 --name /omni-pilot/secrets/usda_api_key --query Parameter.Name
   aws ssm get-parameter --profile claude --region eu-central-1 --name /omni-pilot/secrets/gemini_api_key --query Parameter.Name
   aws ssm get-parameters --profile claude --region eu-central-1 --names /omni-pilot/secrets/usda_api_key /omni-pilot/secrets/gemini_api_key --query 'Parameters[].Name'
   aws ssm get-parameter-history --profile claude --region eu-central-1 --name /omni-pilot/secrets/usda_api_key --query 'Parameters[].Name'
   aws ssm get-parameter-history --profile claude --region eu-central-1 --name /omni-pilot/secrets/gemini_api_key --query 'Parameters[].Name'
   aws ssm get-parameters-by-path --profile claude --region eu-central-1 --recursive --path / --query 'Parameters[].Name'
   aws ssm get-parameters-by-path --profile claude --region eu-central-1 --recursive --path /omni-pilot --query 'Parameters[].Name'
   aws ssm get-parameters-by-path --profile claude --region eu-central-1 --recursive --path /omni-pilot/ --query 'Parameters[].Name'
   aws ssm get-parameters-by-path --profile claude --region eu-central-1 --recursive --path /omni-pilot/secrets --query 'Parameters[].Name'
   ```
   Each one has to fail with `AccessDeniedException` and "with an explicit deny". If one prints names instead (never a key), the policy is not right yet.

---

## Development & Testing

- **Run unit and integration tests:**
  ```bash
  make test
  # or
  uv run pytest
  ```
- **Run the tests of the cloud backend and the AWS stacks** (they never talk to AWS; the first run downloads packages):
  ```bash
  make test-cloud
  ```
- **Recompile requirements:**
  ```bash
  uv pip compile pyproject.toml -o requirements.txt
  ```

---

## License

Released under the [MIT License](LICENSE).
