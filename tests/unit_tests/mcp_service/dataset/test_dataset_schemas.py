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
Unit tests for MCP dataset schema validation.
"""

from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from superset.mcp_service.dataset.schemas import (
    DatasetFilter,
    DatasetInfo,
    GetDatasetInfoRequest,
    ListDatasetsRequest,
)


class TestRequestSchemaAliasChoices:
    """Test that LLM-friendly field name variants are accepted on the
    dataset MCP tool request schemas, so callers sending 'id'/'dataset_id'
    instead of 'identifier' (or 'columns' instead of 'select_columns')
    don't silently have the field dropped."""

    def test_get_dataset_info_identifier_id_alias(self) -> None:
        req = GetDatasetInfoRequest.model_validate({"id": 42})
        assert req.identifier == 42

    def test_get_dataset_info_identifier_dataset_id_alias(self) -> None:
        req = GetDatasetInfoRequest.model_validate({"dataset_id": 42})
        assert req.identifier == 42

    def test_get_dataset_info_identifier_still_works(self) -> None:
        req = GetDatasetInfoRequest.model_validate({"identifier": 42})
        assert req.identifier == 42

    def test_get_dataset_info_select_columns_columns_alias(self) -> None:
        req = GetDatasetInfoRequest.model_validate(
            {"id": 42, "columns": ["id", "table_name"]}
        )
        assert req.select_columns == ["id", "table_name"]

    def test_list_datasets_select_columns_columns_alias(self) -> None:
        req = ListDatasetsRequest.model_validate({"columns": ["id", "table_name"]})
        assert req.select_columns == ["id", "table_name"]

    def test_list_datasets_search_and_filters_conflict_validation(self) -> None:
        """search and filters are mutually exclusive on ListDatasetsRequest,
        inherited from PaginatedListRequest.validate_search_and_filters."""
        with pytest.raises(
            ValueError,
            match="Cannot use both 'search' and 'filters' parameters simultaneously",
        ):
            ListDatasetsRequest(
                search="sample",
                filters=[DatasetFilter(col="table_name", opr="sw", value="test")],
            )


class TestPartitionMappingFieldsAreServed:
    """Schema discovery enumerates the dataset model's own columns, so the two
    partition references are advertised as selectable automatically. They have
    to come back when a client selects them."""

    def test_discovery_advertises_them(self) -> None:
        from superset.connectors.sqla.models import SqlaTable
        from superset.mcp_service.common.schema_discovery import (
            DATASET_DEFAULT_COLUMNS,
            get_columns_from_model,
        )

        names = {
            column.name
            for column in get_columns_from_model(SqlaTable, DATASET_DEFAULT_COLUMNS)
        }

        assert {"partition_column", "partition_mapped_column"} <= names

    def test_the_serializer_returns_them(self) -> None:
        """
        A client that follows discovery and selects these got neither field
        back and no error, because `DatasetInfo` and the serializer did not
        carry them.
        """
        from types import SimpleNamespace

        from superset.mcp_service.dataset.schemas import serialize_dataset_object

        dataset = SimpleNamespace(
            id=1,
            table_name="orders",
            schema="main",
            database=SimpleNamespace(database_name="examples"),
            description=None,
            certified_by=None,
            certification_details=None,
            changed_on=None,
            created_on=None,
            tags=[],
            editors=[],
            is_virtual=False,
            database_id=1,
            uuid=None,
            deleted_at=None,
            schema_perm=None,
            sql=None,
            main_dttm_col="event_time",
            partition_column="dt_epoch",
            partition_mapped_column="event_time",
            offset=0,
            cache_timeout=0,
            params=None,
            template_params=None,
            extra=None,
            columns=[],
            metrics=[],
        )

        info = serialize_dataset_object(dataset)

        assert info is not None
        assert info.partition_column == "dt_epoch"
        assert info.partition_mapped_column == "event_time"

    def test_a_dataset_without_a_mapping_reports_neither(self) -> None:
        """Both are null on any dataset that has no mapping, which is most."""
        from types import SimpleNamespace

        from superset.mcp_service.dataset.schemas import serialize_dataset_object

        dataset = SimpleNamespace(
            id=1,
            table_name="orders",
            schema="main",
            database=SimpleNamespace(database_name="examples"),
            description=None,
            certified_by=None,
            certification_details=None,
            changed_on=None,
            created_on=None,
            tags=[],
            editors=[],
            is_virtual=False,
            database_id=1,
            uuid=None,
            deleted_at=None,
            schema_perm=None,
            sql=None,
            main_dttm_col=None,
            partition_column=None,
            partition_mapped_column=None,
            offset=0,
            cache_timeout=0,
            params=None,
            template_params=None,
            extra=None,
            columns=[],
            metrics=[],
        )

        info = serialize_dataset_object(dataset)

        assert info is not None
        assert info.partition_column is None
        assert info.partition_mapped_column is None


def _dataset_with_extra(extra: object) -> SimpleNamespace:
    """Minimal fake SqlaTable for serialize_dataset_object.

    Deliberately carries no ``certified_by``/``certification_details``
    attributes: ``SqlaTable`` does not define them, and the serializer must
    not depend on them.
    """
    return SimpleNamespace(
        id=1,
        table_name="vw_ai_quotes",
        schema="claero",
        database=SimpleNamespace(database_name="CLAERO Quantum Live"),
        description=None,
        changed_on=None,
        created_on=None,
        tags=[],
        editors=[],
        is_virtual=False,
        database_id=1,
        uuid=None,
        deleted_at=None,
        schema_perm=None,
        sql=None,
        main_dttm_col=None,
        partition_column=None,
        partition_mapped_column=None,
        offset=0,
        cache_timeout=0,
        params=None,
        template_params=None,
        extra=extra,
        columns=[],
        metrics=[],
    )


class TestDatasetCertificationIsServed:
    """Dataset certification lives in ``extra`` as
    ``{"certification": {"certified_by": ..., "details": ...}}``, not in
    ``SqlaTable`` attributes (see ``CertificationMixin`` and
    ``DatasetCertifiedFilter``). The serializer must surface it through the
    top-level ``certified_by`` / ``certification_details`` fields."""

    def test_certification_read_from_extra_json_string(self) -> None:
        from superset.mcp_service.dataset.schemas import serialize_dataset_object

        extra = (
            '{"certification": {"certified_by": "Data Analytics Team",'
            ' "details": "Source of Truth for quotes."}}'
        )

        info = serialize_dataset_object(_dataset_with_extra(extra))

        assert info is not None
        assert info.certified_by == "Data Analytics Team"
        assert info.certification_details == "Source of Truth for quotes."
        assert info.extra == {
            "certification": {
                "certified_by": "Data Analytics Team",
                "details": "Source of Truth for quotes.",
            }
        }

    def test_certification_read_from_parsed_extra(self) -> None:
        from superset.mcp_service.dataset.schemas import serialize_dataset_object

        info = serialize_dataset_object(
            _dataset_with_extra(
                {"certification": {"certified_by": "Team", "details": "Verified"}}
            )
        )

        assert info is not None
        assert info.certified_by == "Team"
        assert info.certification_details == "Verified"

    def test_stored_details_key_maps_to_certification_details(self) -> None:
        from superset.mcp_service.dataset.schemas import serialize_dataset_object

        info = serialize_dataset_object(
            _dataset_with_extra({"certification": {"details": "only details"}})
        )

        assert info is not None
        assert info.certified_by is None
        assert info.certification_details == "only details"

    def test_extra_without_certification_block(self) -> None:
        from superset.mcp_service.dataset.schemas import serialize_dataset_object

        info = serialize_dataset_object(
            _dataset_with_extra({"warning_markdown": "handle with care"})
        )

        assert info is not None
        assert info.certified_by is None
        assert info.certification_details is None

    def test_no_extra(self) -> None:
        from superset.mcp_service.dataset.schemas import serialize_dataset_object

        info = serialize_dataset_object(_dataset_with_extra(None))

        assert info is not None
        assert info.certified_by is None
        assert info.certification_details is None

    def test_malformed_extra_json_degrades_to_none(self) -> None:
        from superset.mcp_service.dataset.schemas import serialize_dataset_object

        info = serialize_dataset_object(_dataset_with_extra("{not valid json"))

        assert info is not None
        assert info.certified_by is None
        assert info.certification_details is None
        assert info.extra is None

    def test_certification_not_a_dict(self) -> None:
        from superset.mcp_service.dataset.schemas import serialize_dataset_object

        info = serialize_dataset_object(_dataset_with_extra({"certification": "yes"}))

        assert info is not None
        assert info.certified_by is None
        assert info.certification_details is None

    def test_non_string_certification_values_ignored(self) -> None:
        from superset.mcp_service.dataset.schemas import serialize_dataset_object

        info = serialize_dataset_object(
            _dataset_with_extra(
                '{"certification": {"certified_by": 123, "details": ["x"]}}'
            )
        )

        assert info is not None
        assert info.certified_by is None
        assert info.certification_details is None


def test_dataset_info_carries_a_fractional_hours_offset() -> None:
    """A dataset with a 3.5 hour offset must still serialize."""
    assert DatasetInfo.model_validate({"offset": 3.5}).offset == 3.5


@pytest.mark.parametrize("symbol", ["USD", "EUR", "AUTO", "credits"])
def test_dataset_serializer_exposes_saved_metric_currency(symbol: str) -> None:
    """Full dataset reads retain the saved format and symbol, without inference."""
    from superset.connectors.sqla.models import SqlMetric
    from superset.mcp_service.dataset.schemas import serialize_dataset_object

    dataset = _dataset_with_extra(None)
    dataset.metrics = [
        SqlMetric(
            metric_name="amount",
            expression="SUM(amount)",
            d3format=",.2f",
            currency={"symbol": symbol},
        )
    ]
    result = serialize_dataset_object(dataset)
    assert result is not None
    metric = result.model_dump(mode="json")["metrics"][0]
    assert metric["d3format"] == ",.2f"
    assert metric["currency"]["symbol"] == symbol


class TestDatasetFilterCertificationColumns:
    """The generic filters interface accepts the certified filter column."""

    @pytest.mark.parametrize("value", [True, False])
    def test_certified_filter_is_accepted(self, value: bool) -> None:
        dataset_filter = DatasetFilter.model_validate(
            {"col": "certified", "opr": "eq", "value": value}
        )

        assert dataset_filter.col == "certified"
        assert dataset_filter.value is value

    @pytest.mark.parametrize("value", ["true", 1, 0, [True]])
    def test_certified_filter_requires_boolean(self, value: object) -> None:
        with pytest.raises(ValidationError, match="must be true or false") as excinfo:
            DatasetFilter.model_validate(
                {"col": "certified", "opr": "eq", "value": value}
            )
        assert excinfo.value.errors()[0]["type"] == "bool_type"

    @pytest.mark.parametrize("opr", ["ne", "like", "in", "is_null"])
    def test_certified_filter_rejects_other_operators(self, opr: str) -> None:
        with pytest.raises(ValidationError, match="only supports 'eq'") as excinfo:
            DatasetFilter.model_validate(
                {"col": "certified", "opr": opr, "value": True}
            )
        assert excinfo.value.errors()[0]["type"] == "literal_error"

    @pytest.mark.parametrize("col", ["certified_by", "certification_owner"])
    def test_unknown_filter_column_still_rejected(self, col: str) -> None:
        with pytest.raises(ValueError, match="literal_error"):
            DatasetFilter.model_validate({"col": col, "opr": "eq", "value": "x"})
