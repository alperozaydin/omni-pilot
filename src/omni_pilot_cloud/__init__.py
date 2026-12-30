"""Omni Pilot's cloud backend. It may use the app's code; the app never imports it.

The names below are shared with the CDK stacks, so this file imports nothing.
"""

REGION = "eu-central-1"
BUCKET_NAME = "omni-pilot-data"
FUNCTION_NAME = "omni-pilot-ingest"
SERVER_FUNCTION_NAME = "omni-pilot-server"
# SSM: the keys of the two services that new foods are looked up with
USDA_KEY_PARAMETER = "/omni-pilot/secrets/usda_api_key"
GEMINI_KEY_PARAMETER = "/omni-pilot/secrets/gemini_api_key"
# Environment variable of both functions, the switch: only with `on` does the server offer get_micronutrients, and
# the ingest function look up new foods and answer `make analyze`.
MICRONUTRIENTS_SETTING = "MICRONUTRIENTS"
GEMINI_MODEL_SETTING = "GEMINI_MODEL"  # environment variable of the ingest function: which model translates new foods

EXPORT_INBOX_PREFIX = "macrofactor/"
DELETED_INBOX_PREFIX = "deleted/"  # Deletion Notices: which workouts were deleted in Apple Health
# The Upload Inbox. The notices come last, so the Ingest Check processes a missed one after the uploads.
INBOX_PREFIXES = ("workouts/", "manual/", EXPORT_INBOX_PREFIX, DELETED_INBOX_PREFIX)
ARCHIVE_PREFIX = "archive/workouts/"
DELETED_PREFIX = "archive/deleted/"  # each notice again, as the permanent marker that its workout stays deleted
EXPORTS_PREFIX = "exports/"  # MacroFactor exports: the app writes and reads them here too
ALIASES_KEY = "exercise_aliases.yaml"  # old names of exercises, written and uploaded by the user
SUPPLEMENTS_KEY = "supplements.yaml"  # daily supplements, edited by the user with `make edit-config`
RANGES_KEY = "reference_ranges.yaml"  # targets and upper limits per nutrient, edited the same way
CONFIG_KEYS = (SUPPLEMENTS_KEY, RANGES_KEY)
USER_FILES = (ALIASES_KEY, *CONFIG_KEYS)  # indexed from where they are, not copied to the archive
# The app's food files. food_lookup.py writes the first two, and nothing in this package writes the recipes.
FOOD_DB_KEY = "food_db.json"  # lookup texts and USDA matches
MAPPINGS_KEY = "food_mappings.yaml"
RECIPES_KEY = "custom_foods.yaml"  # recipes, written by the user
# In the order they are read. Every writer uploads the database first, so read last it is never older than the others.
FOOD_FILES = (RECIPES_KEY, MAPPINGS_KEY, FOOD_DB_KEY)
IN_PLACE = (*USER_FILES, *FOOD_FILES)  # everything that is indexed without a copy in the archive
UNREADABLE_PREFIX = "archive/unreadable/"
INDEX_KEY = "index/health.sqlite"
STATUS_KEY = "index/status.json"  # the open problems the last Ingest Check found
# Never index/, or the function would start itself. Not the food database either: when it changes alone, the next
# Ingest Check picks it up.
TRIGGER_PREFIXES = (*INBOX_PREFIXES, ARCHIVE_PREFIX, EXPORTS_PREFIX, *USER_FILES, MAPPINGS_KEY, RECIPES_KEY)
