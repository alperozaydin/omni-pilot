"""Omni Pilot's cloud backend. It may use the app's code; the app never imports it.

The names below are shared with the CDK stacks, so this file imports nothing.
"""

REGION = "eu-central-1"
BUCKET_NAME = "omni-pilot-data"
FUNCTION_NAME = "omni-pilot-ingest"
SERVER_FUNCTION_NAME = "omni-pilot-server"
TOKEN_PATH = "/omni-pilot/mcp-tokens"  # SSM: one parameter per client below it
MICRONUTRIENTS_SETTING = "MICRONUTRIENTS"  # environment variable of the server: `on` offers get_micronutrients

EXPORT_INBOX_PREFIX = "macrofactor/"
INBOX_PREFIXES = ("workouts/", "manual/", EXPORT_INBOX_PREFIX)  # the Upload Inbox
ARCHIVE_PREFIX = "archive/workouts/"
EXPORTS_PREFIX = "exports/"  # MacroFactor exports: the app writes and reads them here too
ALIASES_KEY = "exercise_aliases.yaml"  # old names of exercises, written and uploaded by the user
SUPPLEMENTS_KEY = "supplements.yaml"  # daily supplements, edited by the user with `make edit-config`
RANGES_KEY = "reference_ranges.yaml"  # targets and upper limits per nutrient, edited the same way
CONFIG_KEYS = (SUPPLEMENTS_KEY, RANGES_KEY)
USER_FILES = (ALIASES_KEY, *CONFIG_KEYS)  # indexed from where they are, not copied to the archive
# The app's food files. Nothing in this package writes them.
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
