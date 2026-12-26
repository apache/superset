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
from datetime import timedelta
from decimal import Decimal
from typing import Any, cast, NamedTuple, TYPE_CHECKING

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

# How far either side of the example the one-click check reads rows: enough to
# find some, and clear of midnight, where day and hour buckets meet.
_EXAMPLE_WINDOW = timedelta(hours=1)


class _Read(NamedTuple):
    """One sampling query, and how messages name what it read."""

    filters: list[dict[str, Any]]
    label: str
    #: A time column and the range of it to read, as a chart's time range.
    window: tuple[str, str] | None = None


def _equals(column: str, key: int) -> dict[str, Any]:
    return {"col": column, "op": "==", "val": key}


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
    ``partition_values``, the rows read are the ones near ``example_value``
    (`_example_reads`). Sampling is diagnostic, never a persistent or
    universal mirror verdict.
    """
    result: dict[str, Any] = {
        "status": "inconclusive",
        "checked_rows": 0,
        "skipped_rows": 0,
        "mismatch_count": 0,
        "partitions_checked": 0,
        "partitions_requested": 0,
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
    target = cast(str, target_name)

    # After the declines: they vet the transform before the engine sees it.
    if partition_values is not None:
        keys = remove_duplicates(int(value) for value in partition_values)
        result["partitions_requested"] = len(keys)
        reads = [_Read([_equals(target, key)], str(key)) for key in keys]
    else:
        reads = _example_reads(
            datasource, mapped_column, target, transform, example_value
        )
    if not reads:
        result["message"] = _("Couldn't work out partition keys from the example.")
        return result
    context = QueryContextFactory().create(
        datasource={"type": datasource.type, "id": datasource.id},
        queries=[
            {
                "columns": [mapped_column, target],
                "filters": read.filters,
                "row_limit": 50,
                "granularity": read.window[0] if read.window else None,
                "time_range": read.window[1] if read.window else "No filter",
                "orderby": [],
            }
            for read in reads
        ],
        force=True,
    )
    # Editorship alone does not authorize reading the underlying data.
    context.raise_for_access()
    stored_keys: set[Any] = set()
    empty: list[str] = []
    failed: list[str] = []
    for read, query in zip(reads, context.queries, strict=True):
        try:
            # The raw datasource result retains exact integers and stored
            # timestamps, before display offsets/JSON datetime normalization.
            # Query assembly retains RLS; no chart cache or COUNT(*) is used.
            sample = datasource.query(query.to_dict())
            if sample.status != QueryStatus.SUCCESS:
                failed.append(read.label)
                continue
            pairs = [
                (_to_python_scalar(value), _to_python_scalar(key))
                for value, key in sample.df[[mapped_column, target]]
                .head(50)
                .itertuples(index=False, name=None)
            ]
            checked = _check_row_pairs(
                datasource, transform, pairs, result, stored_keys
            )
            if checked is None:
                empty.append(read.label)
            elif not checked:
                failed.append(read.label)
        except Exception:  # pylint: disable=broad-except
            # Never turn an engine failure or incomplete sample into success.
            failed.append(read.label)
    result["partitions_checked"] = len(stored_keys)
    _record_verdict(result, empty, failed)
    return result


def _record_verdict(
    result: dict[str, Any],
    empty: list[str],
    failed: list[str],
) -> None:
    """Set the status and message, given what had no rows and what failed."""
    if empty or failed:
        result["inconclusive_keys"] = failed + empty
    if result["mismatch_count"]:
        result["status"] = "mismatch"
        result["message"] = _("The conversion doesn't match the stored partition keys.")
    elif failed:
        result["message"] = _(
            "Couldn't read or convert the rows of partition keys %(keys)s.",
            keys=", ".join(failed),
        )
    elif not result["partitions_checked"]:
        result["status"] = "no_data"
        result["message"] = _(
            "No rows to check in partition keys %(keys)s.",
            keys=", ".join(empty),
        )
    else:
        # A partition with no rows neither supports nor contradicts the
        # conversion -- a key past the end of the data has none -- so the
        # partitions that have rows decide.
        result["status"] = "matched"
        result["message"] = _("Matched the sampled rows, not the whole dataset.")


def _example_reads(
    datasource: SqlaTable,
    mapped_column: str,
    target: str,
    transform: str,
    example_value: str | None,
) -> list[_Read]:
    """What to read when no keys are given: rows near the example.

    For a date example, the rows within an hour of it, from the partitions
    whose keys lie between what the conversion gives a day before and a day
    after it. Rows are picked by their own time, not by the conversion's
    output: the partitions a conversion names hold the rows it gets right. A
    day's key on an hourly table names the midnight hour, whose rows all
    convert to it, while rows at 10:47 sit in the 10:00 partition and show
    the mismatch -- as do the rows of a table keyed by another timezone's
    days. The key range keeps the read to about two days of partitions.

    Any other example reads the partition of its own key. Probed as the
    preview probes, in the column's stored representation, in one round
    trip. Empty where the conversion gives no whole-number key.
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
        day = timedelta(days=1)
        inputs = [
            datasource._mirror_probe_value(at, source)  # noqa: SLF001
            for at in (instant - day, instant, instant + day)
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
    keys = [_whole_number(answer) for answer in answers or []]
    if not keys or (key := keys[len(keys) // 2]) is None:
        return []
    if instant is None:
        return [_Read([_equals(target, key)], str(key))]
    low, high = keys[0], keys[-1]
    if low is None or high is None or not low <= key <= high:
        # Not in date order around the example: its own key alone.
        low = high = key
    return [
        _Read(
            [
                {"col": target, "op": ">=", "val": low},
                {"col": target, "op": "<=", "val": high},
            ],
            _(
                "%(low)s to %(high)s, within an hour of %(example)s",
                low=low,
                high=high,
                example=example_value,
            ),
            (
                mapped_column,
                f"{(instant - _EXAMPLE_WINDOW).isoformat()} : "
                f"{(instant + _EXAMPLE_WINDOW).isoformat()}",
            ),
        )
    ]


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
    stored_keys: set[Any],
) -> bool | None:
    """Record mismatches; whether the rows were checked, `None` if none could be.

    `None` for a read with no rows that have both values, `False` when the
    conversion could not be evaluated on them. The keys of the rows checked
    go into ``stored_keys``.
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
        stored_keys.add(key)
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
