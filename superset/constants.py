# Licensed to the Apache Software Foundation (ASF) under one
# or more contributor license agreements.  See the NOTICE file
# distributed with this work for additional information
# regarding copyright ownership.  The ASF licenses this file
# to you under the Apache License, Version 2.0 (the
# "License"); you may not use this file except in compliance
# with the License.  You may obtain a copy of the License at
#
#   http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing,
# software distributed under the License is distributed on an
# "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
# KIND, either express or implied.  See the License for the
# specific language governing permissions and limitations
# under the License.

# ATTENTION: If you change any constants, make sure to also change utils/common.js

# string to use when None values *need* to be converted to/from strings
from collections.abc import Iterable
from enum import Enum

from superset.utils.backports import StrEnum

DEFAULT_USER_AGENT = "Apache Superset"

NULL_STRING = "<NULL>"
EMPTY_STRING = "<empty string>"

CHANGE_ME_SECRET_KEY = "CHANGE_ME_TO_A_COMPLEX_RANDOM_SECRET"  # noqa: S105
CHANGE_ME_GUEST_TOKEN_JWT_SECRET = "test-guest-secret-change-me"  # noqa: S105
CHANGE_ME_WEBSOCKET_JWT_SECRET = "test-ws-secret-change-me"  # noqa: S105

SKIP_VISIBILITY_FILTER_CLASSES = "_skip_visibility_filter_classes"

# UUID for the examples database
EXAMPLES_DB_UUID = "a2dc77af-e654-49bb-b321-40f6b559a1ee"

PASSWORD_MASK = "X" * 10

# Key under which a connection's embedded-guest fallback credential is stored in
# ``encrypted_extra``, and the name of the matching connection-dialog parameter.
# Shared rather than per-engine: the frontend's ``FORM_FIELD_MAP`` and
# ``FormFieldOrder`` key off the same name, so an engine that renamed it would
# store a credential the dialog could never render or edit.
EMBEDDED_CREDENTIALS_KEY = "embedded_credentials"

# ``python_date_format`` values that mark an integer column as a Unix epoch,
# mapped to the number of units per second. The pandas resolution is the
# suffix after ``epoch_`` (``s``/``ms``/``us``).
EPOCH_FORMATS: dict[str, int] = {
    "epoch_s": 1,
    "epoch_ms": 1_000,
    "epoch_us": 1_000_000,
}

NO_TIME_RANGE = "No filter"
# Form data key with the column an MCP generated chart binds its dashboard time
# filter to: the chart's declared Time Column (see ``get_chart_time_scope``).
MCP_DASHBOARD_TIME_FILTER_SUBJECT = "_mcp_dashboard_time_filter_subject"

# Keep in sync with superset-frontend/src/utils/common.ts; select-filter masks
# and dataMask hydration use this exact predicate to recognize an explicit clear.
EMPTY_FILTER_SQL_EXPRESSION = "1 = 0"

QUERY_CANCEL_KEY = "cancel_query"
QUERY_EARLY_CANCEL_KEY = "early_cancel_query"
# Set once execute_sql_statements() has opened a DB connection and asked the
# engine spec for a cancel handle, regardless of whether one came back. Lets
# cancel_query() tell "hasn't been dispatched to the engine yet" (safe to
# fabricate a stop) apart from "this engine just has no cancel support"
# (must fail honestly) when no cancel ID is on record.
QUERY_DISPATCHED_KEY = "query_dispatched"
QUERY_TARGET_COMMITTED_KEY = "target_committed"
QUERY_EXECUTED_SCRIPT_KEY = "executed_script"
# `MUTATE_AFTER_SPLIT` as it was when the script was stored: whether the stored
# statements are as submitted (True, the replay mutates them) or already mutated.
QUERY_EXECUTED_SCRIPT_MUTATE_AFTER_SPLIT_KEY = "executed_script_mutate_after_split"
# The statements as submitted, before `SQL_QUERY_MUTATOR`. The access re-check
# reads these (plus `executed_sql`) so a statement the mutator adds, such as
# `SET ROLE`, is not parsed as part of the user's query.
QUERY_EXECUTED_SCRIPT_SUBMITTED_KEY = "executed_script_submitted"

LRU_CACHE_MAX_SIZE = 256


# Used when calculating the time shift for time comparison
class InstantTimeComparison(StrEnum):
    INHERITED = "r"
    YEAR = "y"
    MONTH = "m"
    WEEK = "w"


class RouteMethod:  # pylint: disable=too-few-public-methods
    """
    Route methods are a FAB concept around ModelView and RestModelView
    classes in FAB. Derivatives can define `include_route_method` and
    `exclude_route_methods` class attribute as a set of methods that
    will or won't get exposed.

    This class is a collection of static constants to reference common
    route methods, namely the ones defined in the base classes in FAB
    """

    # ModelView specific
    ACTION = "action"
    ACTION_POST = "action_post"
    ADD = "add"
    API_CREATE = "api_create"
    API_DELETE = "api_delete"
    API_GET = "api_get"
    API_READ = "api_read"
    API_UPDATE = "api_update"
    DELETE = "delete"
    DOWNLOAD = "download"
    EDIT = "edit"
    LIST = "list"
    SHOW = "show"
    INFO = "info"

    # RestModelView specific
    EXPORT = "export"
    IMPORT = "import_"
    GET = "get"
    GET_LIST = "get_list"
    POST = "post"
    PUT = "put"
    RELATED = "related"
    DISTINCT = "distinct"

    # Commonly used sets
    API_SET = {API_CREATE, API_DELETE, API_GET, API_READ, API_UPDATE}
    CRUD_SET = {ADD, LIST, EDIT, DELETE, ACTION_POST, SHOW}
    RELATED_VIEW_SET = {ADD, LIST, EDIT, DELETE}
    REST_MODEL_VIEW_CRUD_SET = {DELETE, GET, GET_LIST, POST, PUT, INFO}


MODEL_VIEW_RW_METHOD_PERMISSION_MAP = {
    "add": "write",
    "api": "read",
    "api_column_add": "write",
    "api_column_edit": "write",
    "api_create": "write",
    "api_delete": "write",
    "api_get": "read",
    "api_read": "read",
    "api_readvalues": "read",
    "api_update": "write",
    "annotation": "read",
    "delete": "write",
    "download": "read",
    "download_dashboards": "read",
    "edit": "write",
    "list": "read",
    "muldelete": "write",
    "mulexport": "read",
    "show": "read",
    "new": "write",
    "yaml_export": "read",
    "refresh": "write",
}

MODEL_API_RW_METHOD_PERMISSION_MAP = {
    "bulk_delete": "write",
    "delete": "write",
    "distinct": "read",
    "get": "read",
    "get_list": "read",
    "info": "read",
    "post": "write",
    "put": "write",
    "related": "read",
    "related_objects": "read",
    "bulk_related_objects": "read",
    "tables": "read",
    "schemas": "read",
    "catalogs": "read",
    "select_star": "read",
    "table_metadata": "read",
    "table_metadata_deprecated": "read",
    "table_extra_metadata": "read",
    "table_extra_metadata_deprecated": "read",
    "test_connection": "write",
    "validate_parameters": "write",
    "favorite_status": "read",
    "add_favorite": "read",
    "remove_favorite": "read",
    "thumbnail": "read",
    "import_": "write",
    "refresh": "write",
    "cache_screenshot": "read",
    "screenshot": "read",
    "data": "read",
    "data_from_cache": "read",
    "get_charts": "read",
    "get_datasets": "read",
    "get_tabs": "read",
    "function_names": "read",
    "available": "read",
    "validate_sql": "read",
    "get_data": "read",
    "samples": "read",
    "delete_ssh_tunnel": "write",
    "get_updated_since": "read",
    "stop_query": "read",
    "get_user_slices": "read",
    "schemas_access_for_file_upload": "read",
    "get_objects": "read",
    "get_all_objects": "read",
    "add_objects": "write",
    "delete_object": "write",
    "copy_dash": "write",
    "get_connection": "write",
    "encrypted_extra_hints": "write",
    "upload_metadata": "upload",
    "slack_channels": "write",
    "put_filters": "write",
    "put_colors": "write",
    "get_time_range_limits": "read",
    "get_time_range_limits_charts": "read",
    "put_time_range_limits": "write",
    "sync_permissions": "write",
    "restore": "write",
    "list_versions": "read",
    "get_version": "read",
    "activity": "read",
}

EXTRA_FORM_DATA_APPEND_KEYS = {
    "adhoc_filters",
    "filters",
    "interactive_groupby",
    "interactive_highlight",
    "interactive_drilldown",
    "custom_form_data",
}

EXTRA_FORM_DATA_OVERRIDE_REGULAR_MAPPINGS = {
    "granularity_sqla": "granularity",
    "time_column": "time_column",
    "time_grain": "time_grain",
    "time_range": "time_range",
    "time_grain_sqla": "time_grain_sqla",
}

EXTRA_FORM_DATA_OVERRIDE_EXTRA_KEYS = {
    "relative_start",
    "relative_end",
}

EXTRA_FORM_DATA_OVERRIDE_KEYS = (
    set(EXTRA_FORM_DATA_OVERRIDE_REGULAR_MAPPINGS.values())
    | EXTRA_FORM_DATA_OVERRIDE_EXTRA_KEYS
)


class TimeGrain(StrEnum):
    SECOND = "PT1S"
    FIVE_SECONDS = "PT5S"
    THIRTY_SECONDS = "PT30S"
    MINUTE = "PT1M"
    FIVE_MINUTES = "PT5M"
    TEN_MINUTES = "PT10M"
    FIFTEEN_MINUTES = "PT15M"
    THIRTY_MINUTES = "PT30M"
    HALF_HOUR = "PT0.5H"
    HOUR = "PT1H"
    SIX_HOURS = "PT6H"
    DAY = "P1D"
    WEEK = "P1W"
    WEEK_STARTING_SUNDAY = "1969-12-28T00:00:00Z/P1W"
    WEEK_STARTING_MONDAY = "1969-12-29T00:00:00Z/P1W"
    WEEK_ENDING_SATURDAY = "P1W/1970-01-03T00:00:00Z"
    WEEK_ENDING_SUNDAY = "P1W/1970-01-04T00:00:00Z"
    MONTH = "P1M"
    QUARTER = "P3M"
    QUARTER_YEAR = "P0.25Y"
    YEAR = "P1Y"


class PandasAxis(int, Enum):
    ROW = 0
    COLUMN = 1


class ShowValuesAs(StrEnum):
    """
    Pivot table "Show values as" modes.

    Mirrors ``ShowValuesAsEnum`` in the pivot table plugin's ``types.ts``. The
    value reaches the backend verbatim in the chart's form data, and is honored
    by both the pandas postprocessing ``pivot`` operator and the server-side
    render of the chart used for exports and reports.
    """

    ACTUAL = "actual"
    PERCENT_OF_ROW = "percent_row"
    PERCENT_OF_COLUMN = "percent_col"
    PERCENT_OF_TOTAL = "percent_total"


# The modes that transform values; ``ACTUAL`` (like ``None``) is a no-op.
SHOW_VALUES_AS_PERCENT_MODES = frozenset(ShowValuesAs) - {ShowValuesAs.ACTUAL}


class PandasPostprocessingCompare(StrEnum):
    DIFF = "difference"
    PCT = "percentage"
    RAT = "ratio"


class CacheRegion(StrEnum):
    DEFAULT = "default"
    DATA = "data"
    THUMBNAIL = "thumbnail"


# Cache timeout constants
CACHE_DISABLED_TIMEOUT = -1  # Special value indicating no caching should occur


class SemanticCacheStatus(StrEnum):
    """Containment-cache provenance of a semantic query result.

    A single chart query can fan out into several semantic queries (a main
    query plus one per time offset), each served independently. ``HIT`` means
    every one of them came from containment, ``MISS`` that none did, and
    ``MIXED`` that provenance differs across them.
    """

    HIT = "HIT"
    MISS = "MISS"
    MIXED = "MIXED"

    @classmethod
    def from_hits(cls, hits: Iterable[bool]) -> "SemanticCacheStatus":
        """Roll per-semantic-query hit flags up to one status."""
        outcomes: tuple[bool, ...] = tuple(hits)
        if outcomes and all(outcomes):
            return cls.HIT
        if any(outcomes):
            return cls.MIXED
        return cls.MISS

    @classmethod
    def combine(cls, statuses: Iterable[object]) -> "SemanticCacheStatus":
        """Roll per-query statuses up to a response-level status.

        Queries without a status (non-semantic datasources, failures) count as
        misses so a response is only a ``HIT`` when everything in it was.
        """
        values: tuple[object, ...] = tuple(statuses)
        if values and all(value == cls.HIT for value in values):
            return cls.HIT
        if any(value in (cls.HIT, cls.MIXED) for value in values):
            return cls.MIXED
        return cls.MISS
