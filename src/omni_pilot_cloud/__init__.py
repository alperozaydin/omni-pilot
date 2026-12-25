"""Omni Pilot's cloud backend. It may use the app's code; the app never imports it.

The names below are shared with the CDK stacks, so this file imports nothing.
"""

REGION = "eu-central-1"
BUCKET_NAME = "omni-pilot-data"
FUNCTION_NAME = "omni-pilot-ingest"
SERVER_FUNCTION_NAME = "omni-pilot-server"
TOKEN_PATH = "/omni-pilot/mcp-tokens"  # SSM: one parameter per client below it

EXPORT_INBOX_PREFIX = "macrofactor/"
INBOX_PREFIXES = ("workouts/", "manual/", EXPORT_INBOX_PREFIX)  # the Upload Inbox
ARCHIVE_PREFIX = "archive/workouts/"
EXPORTS_PREFIX = "exports/"  # MacroFactor exports: the app writes and reads them here too
ALIASES_KEY = "exercise_aliases.yaml"  # old names of exercises, written and uploaded by the user
SUPPLEMENTS_KEY = "supplements.yaml"  # daily supplements, edited by the user with `make edit-config`
RANGES_KEY = "reference_ranges.yaml"  # targets and upper limits per nutrient, edited the same way
CONFIG_KEYS = (SUPPLEMENTS_KEY, RANGES_KEY)
USER_FILES = (ALIASES_KEY, *CONFIG_KEYS)  # indexed from where they are, not copied to the archive
UNREADABLE_PREFIX = "archive/unreadable/"
INDEX_KEY = "index/health.sqlite"
STATUS_KEY = "index/status.json"  # the open problems the last Ingest Check found
# Never index/, or the function would start itself.
TRIGGER_PREFIXES = (*INBOX_PREFIXES, ARCHIVE_PREFIX, EXPORTS_PREFIX, *USER_FILES)
