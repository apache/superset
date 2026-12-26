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
"""
The named partition value transforms each engine offers the dataset editor.

A preset is picked with one click and declares order preservation on the
owner's behalf, so it has to be a transform the save path accepts as written
and one the unbucketed-epoch refusal leaves alone.
"""

from unittest.mock import patch, PropertyMock

import pytest
from flask import Flask

from superset.connectors.sqla.partition_mapping import (
    epoch_mapping_refusal,
    normalize_transform,
    validate_partition_mapping,
)
from superset.db_engine_specs.base import BaseEngineSpec
from superset.db_engine_specs.databricks import DatabricksHiveEngineSpec
from superset.db_engine_specs.hive import HiveEngineSpec
from superset.db_engine_specs.impala import ImpalaEngineSpec
from superset.db_engine_specs.spark import SparkEngineSpec
from superset.models.core import Database
from tests.unit_tests.models.partition_mirroring_test import _table

SPECS_WITH_PRESETS = [
    HiveEngineSpec,
    ImpalaEngineSpec,
    SparkEngineSpec,
    DatabricksHiveEngineSpec,
]

PRESETS = [
    pytest.param(spec, preset, id=f"{spec.__name__}-{preset['key']}")
    for spec in SPECS_WITH_PRESETS
    for preset in spec.partition_value_transform_presets
]


def test_engines_without_mapping_support_offer_no_presets() -> None:
    assert BaseEngineSpec.partition_value_transform_presets == []
    assert BaseEngineSpec.get_public_information()[
        "partition_value_transform_presets"
    ] == ([])


@pytest.mark.parametrize("spec", SPECS_WITH_PRESETS)
def test_presets_are_exposed_to_the_editor(spec: type[BaseEngineSpec]) -> None:
    info = spec.get_public_information()

    assert info["supports_partition_filter_mapping"] is True
    assert info["partition_value_transform_presets"] == (
        spec.partition_value_transform_presets
    )
    keys = [preset["key"] for preset in spec.partition_value_transform_presets]
    assert len(keys) == len(set(keys))


@pytest.mark.parametrize("spec", SPECS_WITH_PRESETS)
def test_the_first_preset_is_the_temporal_default(
    spec: type[BaseEngineSpec],
) -> None:
    """The editor pre-fills the first temporal preset on setup."""
    first = spec.partition_value_transform_presets[0]

    assert first["key"] == "epoch_seconds_day"
    assert first["temporal_only"] is True
    assert any(
        not preset["temporal_only"] for preset in spec.partition_value_transform_presets
    )


@pytest.mark.parametrize("spec,preset", PRESETS)
def test_every_preset_passes_the_save_validation(
    spec: type[BaseEngineSpec], preset: dict[str, object]
) -> None:
    issues = validate_partition_mapping(
        column_names={"event_time", "dt_epoch"},
        partition_column="dt_epoch",
        partition_mapped_column="event_time",
        main_dttm_col="event_time",
        transform=str(preset["expression"]),
        engine=spec.engine,
    )

    assert issues == []
    assert preset["monotonic"] is True


@pytest.mark.parametrize("spec,preset", PRESETS)
def test_no_preset_is_refused_as_an_unbucketed_epoch(
    app: Flask, spec: type[BaseEngineSpec], preset: dict[str, object]
) -> None:
    """
    Temporal source, numeric key on a Hive-family engine: exactly the shape the
    refusal of bare `unix_timestamp(:value)` guards. Every epoch preset floors
    to an hour or a day, so none of them may trip it.
    """
    expression = str(preset["expression"])
    table = _table(transform=expression)
    with (
        app.app_context(),
        patch.object(
            Database, "db_engine_spec", new_callable=PropertyMock, return_value=spec
        ),
    ):
        assert (
            epoch_mapping_refusal(table, "event_time", "dt_epoch", expression) is None
        )


@pytest.mark.parametrize("spec,preset", PRESETS)
def test_a_date_preset_blocks_on_a_mapped_column_that_is_not_a_date(
    spec: type[BaseEngineSpec], preset: dict[str, object]
) -> None:
    """
    On text, a date preset's order is not the column's: `stamp >= '01/15/2026'`
    keeps every ISO-formatted row while the mirror keeps only the partitions
    from January 15 on. "Same value" is the way out, so it stays allowed.
    """
    issues = validate_partition_mapping(
        column_names={"stamp", "dt_epoch"},
        partition_column="dt_epoch",
        partition_mapped_column="stamp",
        main_dttm_col=None,
        transform=str(preset["expression"]),
        engine=spec.engine,
        mapped_column_is_temporal=False,
        is_monotonic=True,
        presets=spec.partition_value_transform_presets,
    )

    if preset["temporal_only"]:
        assert [(issue.field, issue.blocking) for issue in issues] == [
            ("partition_value_transform", True)
        ]
        assert "stamp isn't a date" in str(issues[0].message)
    else:
        assert issues == []


def test_a_date_preset_s_sql_without_its_ordering_is_the_owner_s_own() -> None:
    """Unticked, the same SQL mirrors only equality, which order cannot break."""
    preset = HiveEngineSpec.partition_value_transform_presets[0]

    assert (
        validate_partition_mapping(
            column_names={"stamp", "dt_epoch"},
            partition_column="dt_epoch",
            partition_mapped_column="stamp",
            main_dttm_col=None,
            transform=preset["expression"],
            engine=HiveEngineSpec.engine,
            mapped_column_is_temporal=False,
            is_monotonic=False,
            presets=HiveEngineSpec.partition_value_transform_presets,
        )
        == []
    )


@pytest.mark.parametrize(
    "transform,expected",
    [
        # Keyword case and runs of whitespace fold away...
        (
            "  CAST(Floor(:value)   AS BigInt) ",
            "cast(floor(:value) as bigint)",
        ),
        # ...but never a bind name: only `:value` is substituted.
        ("lower(:VALUE)", "lower(:VALUE)"),
        # Nor quoted text: `MM` and `mm` are different date patterns.
        ("DATE_FORMAT(:value, 'yyyy-MM-dd')", "date_format(:value, 'yyyy-MM-dd')"),
        ('"Quoted Col"', '"Quoted Col"'),
        # A PostgreSQL cast is not a bind parameter.
        ("(:value)::TIMESTAMP", "(:value)::timestamp"),
    ],
)
def test_normalize_transform_folds_only_what_cannot_change_meaning(
    transform: str, expected: str
) -> None:
    assert normalize_transform(transform) == expected
