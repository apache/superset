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
"""Bounded, explicit checks of partition transforms against stored row pairs."""

from __future__ import annotations

import math
from datetime import datetime, time, timedelta
from decimal import Decimal
from typing import Any, cast, TYPE_CHECKING

import pandas as pd
from flask_babel import gettext as _

from superset.common.query_context_factory import QueryContextFactory
from superset.connectors.sqla.partition_mapping import (
    _declined_for_reading_by_type,
    _native_generic_type,
    _probe_input,
    _to_python_scalar,
    epoch_mapping_refusal,
    evaluate_transform,
    has_active_advanced_data_type,
    is_unmirrorable,
    raw_instant_refusal,
    stored_expression_error,
    validate_partition_mapping,
)
from superset.utils.core import (
    FilterOperator,
    GenericDataType,
    QueryStatus,
    remove_duplicates,
)

if TYPE_CHECKING:
    from superset.connectors.sqla.models import SqlaTable

# How far from the example's day its neighbouring keys are looked for: an hour
# first, so hourly keys get the adjacent hours, then a day.
_NEIGHBOUR_STEPS = (timedelta(hours=1), timedelta(days=1))


def validate_partition_data(
    datasource: SqlaTable,
    *,
    mapped_column: str,
    partition_column: str | None,
    value_transform: str | None,
    partition_values: list[str] | None = None,
    example_value: str | None = None,
) -> dict[str, Any]:
    """Compare fresh transform outputs with keys from the same authorized rows.

    Each row's own stored key is the reference, never the transform's output:
    an output found in another partition is still wrong for this row. Without
    ``partition_values``, the partitions read are the ones around
    ``example_value`` (`_example_partition_keys`). Sampling is diagnostic,
    never a persistent or universal mirror verdict.
    """
    result: dict[str, Any] = {
        "status": "inconclusive",
        "checked_rows": 0,
        "skipped_rows": 0,
        "mismatch_count": 0,
        "partitions_checked": 0,
        "partitions_requested": len(set(partition_values or [])),
        "examples": [],
    }
    target_name = partition_column or datasource.partition_column
    if declined := _declined_before_sampling(
        datasource, mapped_column, target_name, value_transform
    ):
        result["status"], result["message"] = declined
        return result
    # Declined above when empty.
    transform = cast(str, value_transform)

    # After the declines: they vet the transform before the engine sees it.
    keys = (
        remove_duplicates(int(value) for value in partition_values)
        if partition_values is not None
        else _example_partition_keys(
            datasource, mapped_column, transform, example_value
        )
    )
    if not keys:
        result["message"] = _("Couldn't work out partition keys from the example.")
        return result
    result["partitions_requested"] = len(keys)
    context = QueryContextFactory().create(
        datasource={"type": datasource.type, "id": datasource.id},
        queries=[
            {
                "columns": [mapped_column, target_name],
                "filters": [{"col": target_name, "op": "==", "val": key}],
                "row_limit": 50,
                "time_range": "No filter",
                "orderby": [],
            }
            for key in keys
        ],
        force=True,
    )
    # Editorship alone does not authorize reading the underlying data.
    context.raise_for_access()
    empty_keys: list[int] = []
    failed_keys: list[int] = []
    for key, query in zip(keys, context.queries, strict=True):
        try:
            # The raw datasource result retains exact integers and stored
            # timestamps, before display offsets/JSON datetime normalization.
            # Query assembly retains RLS; no chart cache or COUNT(*) is used.
            sample = datasource.query(query.to_dict())
            if sample.status != QueryStatus.SUCCESS:
                failed_keys.append(key)
                continue
            pairs = [
                (_to_python_scalar(value), _to_python_scalar(key))
                for value, key in sample.df[[mapped_column, target_name]]
                .head(50)
                .itertuples(index=False, name=None)
            ]
            checked = _check_row_pairs(datasource, transform, pairs, result)
            if checked is None:
                empty_keys.append(key)
            elif checked:
                result["partitions_checked"] += 1
            else:
                failed_keys.append(key)
        except Exception:  # pylint: disable=broad-except
            # Never turn an engine failure or incomplete sample into success.
            failed_keys.append(key)
    _record_verdict(result, keys, empty_keys, failed_keys)
    return result


def _record_verdict(
    result: dict[str, Any],
    keys: list[int],
    empty_keys: list[int],
    failed_keys: list[int],
) -> None:
    """Set the status and message for the checked ``keys``."""
    if unchecked := [key for key in keys if key in empty_keys + failed_keys]:
        result["inconclusive_keys"] = [str(key) for key in unchecked]
    if result["mismatch_count"]:
        result["status"] = "mismatch"
        result["message"] = _("The conversion doesn't match the stored partition keys.")
    elif failed_keys:
        result["message"] = _(
            "Couldn't read or convert the rows of partition keys %(keys)s.",
            keys=", ".join(str(key) for key in failed_keys),
        )
    elif not result["partitions_checked"]:
        result["status"] = "no_data"
        result["message"] = _(
            "No rows to check in partition keys %(keys)s.",
            keys=", ".join(str(key) for key in empty_keys),
        )
    else:
        # A partition with no rows neither supports nor contradicts the
        # conversion -- a neighbour past the end of the data has none -- so
        # the partitions that have rows decide.
        result["status"] = "matched"
        result["message"] = _("Matched the sampled rows, not the whole dataset.")


def _example_partition_keys(
    datasource: SqlaTable,
    mapped_column: str,
    transform: str,
    example_value: str | None,
) -> list[int]:
    """The keys to check when none are given: around the example's key.

    A date example is taken at the start of its day, a boundary of hourly and
    daily buckets alike, so a conversion that buckets by the hour where the
    table is keyed by the day still lands on a stored key, and its rows show
    the mismatch rather than an empty partition. Either side, the neighbour is
    the nearest different key an hour or a day away: the adjacent hours for
    hourly keys, the adjacent days for daily ones. Any other example gives its
    own key alone.

    Probed as the preview probes, in the column's stored representation, in
    one round trip. Empty where the conversion gives no whole-number key.
    """
    # Imported here: `superset.models.helpers` imports `partition_mapping`.
    from superset.models.helpers import (  # pylint: disable=import-outside-toplevel
        _instant_from_filter_value,
    )

    if example_value is None:
        return []
    # Present: `_declined_before_sampling` has checked.
    source = next(c for c in datasource.columns if c.column_name == mapped_column)
    instant = _instant_from_filter_value(example_value) if source.is_dttm else None
    if instant is not None and instant.tzinfo is None:
        day = datetime.combine(instant.date(), time.min)
        offsets = [-step for step in reversed(_NEIGHBOUR_STEPS)]
        offsets += [timedelta(0), *_NEIGHBOUR_STEPS]
        inputs = [
            datasource._mirror_probe_value(day + offset, source)  # noqa: SLF001
            for offset in offsets
        ]
    else:
        value = _probe_input(datasource, source, FilterOperator.EQUALS, [example_value])
        if value is None or is_unmirrorable(value):
            return []
        inputs = [value]
    answers = evaluate_transform(
        datasource.database,
        datasource.catalog,
        datasource.schema,
        transform,
        inputs,
        fresh=True,
    )
    if answers is None:
        return []
    found = [_whole_number(answer) for answer in answers]
    middle = len(found) // 2
    if (key := found[middle]) is None:
        return []

    def nearest(candidates: list[int | None]) -> int | None:
        return next((k for k in candidates if k is not None and k != key), None)

    before = nearest(found[:middle][::-1])
    after = nearest(found[middle + 1 :])
    return remove_duplicates(k for k in (before, key, after) if k is not None)


def _whole_number(value: Any) -> int | None:
    """``value`` as a 64-bit partition key, or `None` if it is not one."""
    value = _to_python_scalar(value)
    if isinstance(value, bool):
        return None
    if isinstance(value, (float, Decimal)) and math.isfinite(value):
        value = int(value) if value == int(value) else None
    if isinstance(value, int) and -(2**63) <= value < 2**63:
        return value
    return None


def _declined_before_sampling(
    datasource: SqlaTable,
    mapped_column: str,
    target_name: str | None,
    value_transform: str | None,
) -> tuple[str, str] | None:
    """The status and message when no rows should be read, else ``None``."""
    columns = {col.column_name: col for col in datasource.columns}
    source = columns.get(mapped_column)
    target = columns.get(target_name) if target_name else None
    if (
        datasource.sql
        or source is None
        or target is None
        or source.expression
        or target.expression
        or has_active_advanced_data_type(source)
        or _native_generic_type(target) != GenericDataType.NUMERIC
    ):
        return "inconclusive", _(
            "Checking needs physical columns and a numeric partition key."
        )
    issues = validate_partition_mapping(
        column_names=set(columns),
        partition_column=target_name,
        partition_mapped_column=mapped_column,
        main_dttm_col=datasource.main_dttm_col,
        transform=value_transform,
        engine=datasource.database.backend,
    )
    if issues or not value_transform:
        return "inconclusive", _("Fix the expression before checking.")
    if error := stored_expression_error(
        datasource.database, datasource.catalog, datasource.schema, value_transform
    ):
        return "inconclusive", str(error)
    # Rows on the hour boundary match a raw-instant transform exactly, so a
    # sample could report as matched a transform the mirror refuses.
    if refusal := epoch_mapping_refusal(
        datasource, mapped_column, target_name, value_transform
    ) or raw_instant_refusal(
        datasource, mapped_column, target_name, value_transform, probe=True
    ):
        return "refused", refusal["message"]
    return None


def _check_row_pairs(
    datasource: SqlaTable,
    transform: str,
    pairs: list[tuple[Any, Any]],
    result: dict[str, Any],
) -> bool | None:
    """Record mismatches; whether the rows were checked, `None` if none could be.

    `None` for a partition with no rows that have both values, `False` when the
    conversion could not be evaluated on them.
    """
    checkable = []
    for value, key in pairs:
        if pd.isna(value) or pd.isna(key):
            result["skipped_rows"] += 1
        else:
            checkable.append((value, key))
    if not checkable:
        return None
    inputs = [value for value, _key in checkable]
    text_answers: list[tuple[int, Any]] = []
    answers = evaluate_transform(
        datasource.database,
        datasource.catalog,
        datasource.schema,
        transform,
        inputs,
        text_answers=text_answers,
        fresh=True,
    )
    if answers is None or _declined_for_reading_by_type(
        inputs, answers, text_answers, []
    ):
        return False
    for (value, key), answer in zip(checkable, answers, strict=True):
        result["checked_rows"] += 1
        if answer != key:
            result["mismatch_count"] += 1
            if len(result["examples"]) < 5:
                result["examples"].append(
                    {
                        "source_value": str(value),
                        "stored_key": str(key),
                        "transformed_value": None if answer is None else str(answer),
                    }
                )
    return True
