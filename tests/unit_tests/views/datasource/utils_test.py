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
"""Tests for superset.views.datasource.utils module."""

from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from flask import current_app

from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import SupersetSecurityException
from superset.views.datasource.utils import get_limit_clause


@patch("superset.views.datasource.utils.get_limit_clause")
def test_get_samples_raises_security_exception_when_access_denied(
    mock_get_limit_clause: MagicMock,
):
    """
    Test that get_samples() enforces access control by calling raise_for_access().
    This verifies the fix for issue #31944 where users with "can samples on Datasource"
    permission could read samples from datasets they don't have access to.
    """
    mock_get_limit_clause.return_value = {"row_offset": 0, "row_limit": 100}

    mock_datasource = MagicMock()
    mock_datasource.type = "table"
    mock_datasource.id = 1
    mock_datasource.columns = []

    mock_samples_context = MagicMock()
    mock_count_context = MagicMock()

    # Simulate security exception when raise_for_access is called
    mock_samples_context.raise_for_access.side_effect = SupersetSecurityException(
        SupersetError(
            message="Access denied",
            error_type=SupersetErrorType.DATASOURCE_SECURITY_ACCESS_ERROR,
            level=ErrorLevel.WARNING,
        )
    )

    with (
        patch(
            "superset.views.datasource.utils.DatasourceDAO.get_datasource",
            return_value=mock_datasource,
        ),
        patch(
            "superset.views.datasource.utils.QueryContextFactory"
        ) as mock_factory_class,
    ):
        mock_factory = MagicMock()
        mock_factory_class.return_value = mock_factory

        # Return different mock contexts for samples vs count queries
        mock_factory.create.side_effect = [mock_samples_context, mock_count_context]

        from superset.views.datasource.utils import get_samples

        with pytest.raises(SupersetSecurityException) as exc_info:
            get_samples(
                datasource_type="table",
                datasource_id=1,
                force=False,
                page=1,
                per_page=100,
            )

        assert exc_info.value.error.error_type == (
            SupersetErrorType.DATASOURCE_SECURITY_ACCESS_ERROR
        )
        # Verify raise_for_access was called on the samples context
        mock_samples_context.raise_for_access.assert_called_once()


@patch("superset.views.datasource.utils.get_limit_clause")
def test_get_samples_calls_raise_for_access_on_both_contexts(
    mock_get_limit_clause: MagicMock,
):
    """
    Test that get_samples() calls raise_for_access() on both the samples
    and count_star query contexts before fetching data.
    """
    mock_get_limit_clause.return_value = {"row_offset": 0, "row_limit": 100}

    mock_datasource = MagicMock()
    mock_datasource.type = "table"
    mock_datasource.id = 1
    mock_datasource.columns = []

    mock_samples_context = MagicMock()
    mock_count_context = MagicMock()

    # Set up successful access check
    mock_samples_context.raise_for_access.return_value = None
    mock_count_context.raise_for_access.return_value = None

    # Set up successful payload responses
    mock_count_context.get_payload.return_value = {
        "queries": [{"data": [{"COUNT(*)": 100}], "status": "success"}]
    }
    mock_samples_context.get_payload.return_value = {
        "queries": [
            {
                "data": [{"col1": "val1"}],
                "status": "success",
                "cache_key": "test_key",
            }
        ]
    }

    with (
        patch(
            "superset.views.datasource.utils.DatasourceDAO.get_datasource",
            return_value=mock_datasource,
        ),
        patch(
            "superset.views.datasource.utils.QueryContextFactory"
        ) as mock_factory_class,
    ):
        mock_factory = MagicMock()
        mock_factory_class.return_value = mock_factory

        # Return different mock contexts for samples vs count queries
        mock_factory.create.side_effect = [mock_samples_context, mock_count_context]

        from superset.views.datasource.utils import get_samples

        result = get_samples(
            datasource_type="table",
            datasource_id=1,
            force=False,
            page=1,
            per_page=100,
        )

        # Verify both contexts had raise_for_access called
        mock_samples_context.raise_for_access.assert_called_once()
        mock_count_context.raise_for_access.assert_called_once()

        # Verify the result contains expected data
        assert result["data"] == [{"col1": "val1"}]
        assert result["total_count"] == 100


@patch("superset.views.datasource.utils.get_limit_clause")
def test_get_samples_count_star_access_denied(mock_get_limit_clause: MagicMock):
    """
    Test that get_samples() raises security exception when access to count_star
    query context is denied.
    """
    mock_get_limit_clause.return_value = {"row_offset": 0, "row_limit": 100}

    mock_datasource = MagicMock()
    mock_datasource.type = "table"
    mock_datasource.id = 1
    mock_datasource.columns = []

    mock_samples_context = MagicMock()
    mock_count_context = MagicMock()

    # Samples context allows access
    mock_samples_context.raise_for_access.return_value = None

    # Count context denies access
    mock_count_context.raise_for_access.side_effect = SupersetSecurityException(
        SupersetError(
            message="Access denied to count query",
            error_type=SupersetErrorType.DATASOURCE_SECURITY_ACCESS_ERROR,
            level=ErrorLevel.WARNING,
        )
    )

    with (
        patch(
            "superset.views.datasource.utils.DatasourceDAO.get_datasource",
            return_value=mock_datasource,
        ),
        patch(
            "superset.views.datasource.utils.QueryContextFactory"
        ) as mock_factory_class,
    ):
        mock_factory = MagicMock()
        mock_factory_class.return_value = mock_factory

        mock_factory.create.side_effect = [mock_samples_context, mock_count_context]

        from superset.views.datasource.utils import get_samples

        with pytest.raises(SupersetSecurityException) as exc_info:
            get_samples(
                datasource_type="table",
                datasource_id=1,
                force=False,
                page=1,
                per_page=100,
            )

        assert exc_info.value.error.error_type == (
            SupersetErrorType.DATASOURCE_SECURITY_ACCESS_ERROR
        )
        # Verify samples context was checked first
        mock_samples_context.raise_for_access.assert_called_once()
        # Verify count context was also checked
        mock_count_context.raise_for_access.assert_called_once()


@patch("superset.views.datasource.utils.get_limit_clause")
def test_get_samples_forwards_orderby_to_data_query_only(
    mock_get_limit_clause: MagicMock,
):
    """
    get_samples() should forward a caller-supplied ``orderby`` to the drill-detail
    data query, but omit it from the COUNT(*) query (ordering a bare count by a
    data column is meaningless and errors on stricter databases).
    """
    mock_get_limit_clause.return_value = {"row_offset": 0, "row_limit": 100}

    mock_datasource = MagicMock()
    mock_datasource.type = "table"
    mock_datasource.id = 1
    mock_datasource.columns = []

    mock_samples_context = MagicMock()
    mock_count_context = MagicMock()
    mock_samples_context.raise_for_access.return_value = None
    mock_count_context.raise_for_access.return_value = None
    mock_count_context.get_payload.return_value = {
        "queries": [{"data": [{"COUNT(*)": 1}], "status": "success"}]
    }
    mock_samples_context.get_payload.return_value = {
        "queries": [{"data": [{"col1": "val1"}], "status": "success", "cache_key": "k"}]
    }

    orderby = [["col1", True]]

    with (
        patch(
            "superset.views.datasource.utils.DatasourceDAO.get_datasource",
            return_value=mock_datasource,
        ),
        patch(
            "superset.views.datasource.utils.QueryContextFactory"
        ) as mock_factory_class,
    ):
        mock_factory = MagicMock()
        mock_factory_class.return_value = mock_factory
        mock_factory.create.side_effect = [mock_samples_context, mock_count_context]

        from superset.views.datasource.utils import get_samples

        get_samples(
            datasource_type="table",
            datasource_id=1,
            force=False,
            page=1,
            per_page=100,
            payload={"filters": [], "orderby": orderby},
        )

    # The samples (drill-detail) context is created first, the COUNT(*) second.
    samples_call, count_call = mock_factory.create.call_args_list
    samples_query = samples_call.kwargs["queries"][0]
    count_query = count_call.kwargs["queries"][0]

    # The data query carries the caller's orderby...
    assert samples_query["orderby"] == orderby
    # ...while the COUNT(*) query does not.
    assert "orderby" not in count_query


@pytest.mark.parametrize("per_page", [5000, 10000])
def test_get_limit_clause_honors_per_page_above_samples_row_limit(
    per_page: int,
) -> None:
    """Regression guard: the Explore Data panel "Samples" tab silently caps at
    ``SAMPLES_ROW_LIMIT`` (config default 1000).

    The samples row-limit dropdown offers 5k/10k options and the samples
    endpoint's ``SamplesRequestSchema`` accepts ``per_page`` up to 10000, yet
    ``get_limit_clause`` resets any ``per_page`` above ``SAMPLES_ROW_LIMIT``
    back down to it. A user who selects 5k/10k therefore silently receives at
    most 1000 rows, with no signal that the requested limit was overridden.

    The rows a user is allowed to request and the rows actually returned must
    stay consistent: a ``per_page`` the endpoint accepts must not be silently
    reduced below the request.
    """
    assert get_limit_clause(page=1, per_page=per_page) == {
        "row_offset": 0,
        "row_limit": per_page,
    }


@pytest.mark.parametrize(
    "per_page,expected_row_limit",
    [
        (0, 0),
        (-1, 1000),
    ],
)
def test_get_limit_clause_preserves_zero_and_negative_per_page(
    per_page: int,
    expected_row_limit: int,
) -> None:
    assert get_limit_clause(page=1, per_page=per_page) == {
        "row_offset": 0,
        "row_limit": expected_row_limit,
    }


def test_get_limit_clause_caps_per_page_at_sql_max_row(
    app_context: None,
) -> None:
    """When an operator configures ``SQL_MAX_ROW`` below the schema's
    ``per_page`` maximum, ``apply_max_row_limit`` still reduces the
    requested limit, and the offset for subsequent pages must be computed
    from that reduced (effective) limit, not the raw request.
    """
    with patch.dict(current_app.config, {"SQL_MAX_ROW": 2000}):
        assert get_limit_clause(page=1, per_page=10000) == {
            "row_offset": 0,
            "row_limit": 2000,
        }
        assert get_limit_clause(page=2, per_page=10000) == {
            "row_offset": 2000,
            "row_limit": 2000,
        }


@patch("superset.views.datasource.utils.extract_dataframe_dtypes")
def test_fetch_samples_via_cursor_returns_column_labels(
    mock_dtypes: MagicMock,
) -> None:
    """Cursor-paged samples carry the same display labels as page 1."""
    from superset.views.datasource.utils import _fetch_samples_via_cursor

    mock_dtypes.return_value = []
    datasource = MagicMock()
    datasource.columns = [
        {"column_name": "rev", "verbose_name": "Revenue"},
        {"column_name": "region", "verbose_name": None},
    ]
    datasource.metrics = []
    datasource.database.db_engine_spec.fetch_data_with_cursor.return_value = (
        [(1, "east")],
        ["rev", "region"],
    )
    samples_instance = MagicMock()
    samples_instance.datasource.get_query_str.return_value = "SELECT rev, region"

    result = _fetch_samples_via_cursor(
        datasource, samples_instance, {}, page_index=1, page_size=10
    )

    assert result["colnames"] == ["rev", "region"]
    assert result["collabels"] == ["Revenue", "region"]


@patch("superset.views.datasource.utils.get_limit_clause")
def test_get_samples_exposes_url_params_to_jinja(mock_get_limit_clause: MagicMock):
    """
    Drill to detail must render ``url_param()`` with the dashboard's URL
    params, so they are lifted out of the payload into the form data that
    ``set_query_context_form_data`` exposes to the Jinja macros.
    """
    mock_get_limit_clause.return_value = {"row_offset": 0, "row_limit": 100}

    mock_datasource = MagicMock()
    mock_datasource.type = "table"
    mock_datasource.id = 1
    mock_datasource.columns = []

    mock_samples_context = MagicMock()
    mock_count_context = MagicMock()
    mock_count_context.get_payload.return_value = {
        "queries": [{"data": [{"COUNT(*)": 1}], "status": "success"}]
    }
    mock_samples_context.get_payload.return_value = {
        "queries": [{"data": [{"col1": "val1"}], "status": "success"}]
    }

    with (
        patch(
            "superset.views.datasource.utils.DatasourceDAO.get_datasource",
            return_value=mock_datasource,
        ),
        patch(
            "superset.views.datasource.utils.QueryContextFactory"
        ) as mock_factory_class,
        patch(
            "superset.views.datasource.utils.set_query_context_form_data"
        ) as mock_set_form_data,
    ):
        mock_factory = MagicMock()
        mock_factory_class.return_value = mock_factory
        mock_factory.create.side_effect = [mock_samples_context, mock_count_context]

        from superset.views.datasource.utils import get_samples

        get_samples(
            datasource_type="table",
            datasource_id=1,
            page=1,
            per_page=100,
            payload={
                "filters": [],
                "url_params": {"tenant": "zenda"},
            },
            dashboard_id=7,
        )

        samples_call, count_call = mock_factory.create.call_args_list
        for call in (samples_call, count_call):
            assert call.kwargs["form_data"] == {
                "dashboardId": 7,
                "url_params": {"tenant": "zenda"},
            }
            assert "url_params" not in call.kwargs["queries"][0]
        mock_set_form_data.assert_called_once_with(mock_samples_context, 1, "table")


@patch("superset.views.datasource.utils.get_limit_clause")
def test_get_samples_gives_each_query_its_own_extras(
    mock_get_limit_clause: MagicMock,
):
    """
    The samples query and the count query must not share one ``extras`` dict.

    ``QueryObject`` keeps the ``extras`` mapping it is handed rather than
    copying it, and ``QueryObject._sanitize_filters`` rewrites ``extras`` in
    place (Jinja rendering, comment normalization) while the samples context is
    validated - which happens before the count context is access-checked. A
    shared dict therefore hands the count query a rewritten clause in place of
    the one the request actually sent.
    """
    mock_get_limit_clause.return_value = {"row_offset": 0, "row_limit": 100}

    mock_datasource = MagicMock()
    mock_datasource.type = "table"
    mock_datasource.id = 1
    mock_datasource.columns = []

    with (
        patch(
            "superset.views.datasource.utils.DatasourceDAO.get_datasource",
            return_value=mock_datasource,
        ),
        patch(
            "superset.views.datasource.utils.QueryContextFactory"
        ) as mock_factory_class,
    ):
        mock_factory = MagicMock()
        mock_factory_class.return_value = mock_factory

        events: list[str] = []

        def _create(**kwargs: Any) -> MagicMock:
            events.append("create")
            context = MagicMock()
            context.raise_for_access.side_effect = lambda: events.append(
                "raise_for_access"
            )
            return context

        mock_factory.create.side_effect = _create

        from superset.views.datasource.utils import get_samples

        get_samples(
            datasource_type="table",
            datasource_id=1,
            force=False,
            page=1,
            per_page=100,
            payload={"filters": [], "extras": {"where": "(num > 1)"}},
            dashboard_id=10,
        )

    extras = [
        call.kwargs["queries"][0]["extras"]
        for call in mock_factory.create.call_args_list
    ]
    assert len(extras) == 2
    assert extras[0] == extras[1] == {"where": "(num > 1)"}
    assert extras[0] is not extras[1]
    # The copy only helps while both query objects are built before anything is
    # validated: a context constructed after the samples query was sanitized
    # would faithfully copy the already-rewritten clause.
    assert events[: events.index("raise_for_access")] == ["create", "create"]
