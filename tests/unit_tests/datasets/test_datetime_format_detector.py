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
"""Tests for datetime format detector."""

import logging
from typing import Any
from unittest.mock import MagicMock

import pandas as pd
import pytest

from superset.connectors.sqla.models import SqlaTable, TableColumn
from superset.datasets.datetime_format_detector import DatetimeFormatDetector
from superset.utils.pandas import AmbiguousDatetimeFormatError


@pytest.fixture
def mock_dataset() -> MagicMock:
    """Create a mock dataset for testing."""
    dataset = MagicMock(spec=SqlaTable)
    dataset.table_name = "test_table"
    dataset.schema = "test_schema"
    dataset.catalog = None
    dataset.is_virtual = False

    # Mock the database engine and dialect for identifier quoting
    mock_engine = MagicMock()
    mock_dialect = MagicMock()
    mock_dialect.identifier_preparer.quote = lambda x: f'"{x}"'
    mock_engine.dialect = mock_dialect

    # Mock the context manager returned by get_sqla_engine()
    dataset.database.get_sqla_engine.return_value.__enter__.return_value = mock_engine
    dataset.database.get_sqla_engine.return_value.__exit__.return_value = None

    # Mock apply_limit_to_sql to return SQL with LIMIT
    dataset.database.apply_limit_to_sql = (
        lambda sql, limit, force: f"{sql} LIMIT {limit}"
    )

    # Mirror the real retry semantics: run the SQL unchanged first, and only
    # on a read-limit rejection retry once with the ClickHouse-shaped
    # bounded-read suffix.
    def is_read_limit_error(ex: Exception) -> bool:
        message = str(ex)
        return "TOO_MANY_ROWS" in message or "Code: 158" in message

    def run_with_retry(sql: str, run: Any) -> Any:
        try:
            return run(sql)
        except Exception as ex:
            if not is_read_limit_error(ex):
                raise
            try:
                return run(f"{sql}\nSETTINGS read_overflow_mode='break'")
            except Exception as retry_ex:
                # Mirror Database.run_with_sampling_read_limit_retry: a failed
                # retry surfaces the original read-limit error.
                raise ex from retry_ex

    dataset.database.run_with_sampling_read_limit_retry = run_with_retry

    return dataset


@pytest.fixture
def mock_column() -> MagicMock:
    """Create a mock datetime column for testing."""
    column = MagicMock(spec=TableColumn)
    column.column_name = "date_column"
    column.is_temporal = True
    column.datetime_format = None
    column.expression = None  # Not an expression column
    return column


def test_detect_column_format_success(
    mock_dataset: MagicMock, mock_column: MagicMock
) -> None:
    """Test successful format detection for a column."""
    # Create sample data with known format
    sample_data = pd.DataFrame(
        {"date_column": ["2023-01-01", "2023-01-02", "2023-01-03"]}
    )

    # Mock database query
    mock_dataset.database.get_df.return_value = sample_data

    detector = DatetimeFormatDetector(sample_size=100)
    detected_format = detector.detect_column_format(mock_dataset, mock_column)

    assert detected_format == "%Y-%m-%d"
    mock_dataset.database.get_df.assert_called_once()


def test_detect_column_format_ambiguous_day_month_order(
    mock_dataset: MagicMock, mock_column: MagicMock
) -> None:
    """A sample that fits both month-first and day-first is not a failure."""
    mock_dataset.database.get_df.return_value = pd.DataFrame(
        {"date_column": ["01/02/2026", "02/02/2026"]}
    )

    detector = DatetimeFormatDetector(sample_size=100)

    with pytest.raises(AmbiguousDatetimeFormatError):
        detector.detect_column_format(mock_dataset, mock_column)


@pytest.mark.parametrize(
    "stored,expected",
    [
        # Nothing stored: the guess is not stored either
        (None, None),
        # May have been a guess
        ("%m/%d/%Y", None),
        # Doesn't fit the sample
        ("%Y-%m-%d", None),
        ("%d-%m-%Y", None),
        # Only stored when month-first didn't fit
        ("%d/%m/%Y", "%d/%m/%Y"),
    ],
)
def test_detect_all_formats_force_ambiguous(
    mock_dataset: MagicMock,
    mock_column: MagicMock,
    stored: str | None,
    expected: str | None,
) -> None:
    """A forced run clears a stored format that an ambiguous sample can't confirm."""
    mock_column.datetime_format = stored
    mock_dataset.columns = [mock_column]
    mock_dataset.database.get_df.return_value = pd.DataFrame(
        {"date_column": ["01/02/2026", "02/02/2026"]}
    )

    results = DatetimeFormatDetector().detect_all_formats(mock_dataset, force=True)

    assert mock_column.datetime_format == expected
    assert results == {"date_column": expected}


@pytest.mark.parametrize(
    "query_result",
    [
        Exception("connection lost"),
        [pd.DataFrame({"date_column": []})],
        [pd.DataFrame({"date_column": ["n/a", "unknown"]})],
    ],
    ids=["query failed", "no rows", "no format fits"],
)
def test_detect_all_formats_force_keeps_format_without_result(
    mock_dataset: MagicMock, mock_column: MagicMock, query_result: Any
) -> None:
    """A forced run that detects nothing leaves the stored format alone."""
    mock_column.datetime_format = "%m/%d/%Y"
    mock_dataset.columns = [mock_column]
    mock_dataset.database.get_df.side_effect = query_result

    DatetimeFormatDetector().detect_all_formats(mock_dataset, force=True)

    assert mock_column.datetime_format == "%m/%d/%Y"


def test_detect_column_format_non_temporal(
    mock_dataset: MagicMock, mock_column: MagicMock
) -> None:
    """Test that non-temporal columns are skipped."""
    mock_column.is_temporal = False

    detector = DatetimeFormatDetector()
    detected_format = detector.detect_column_format(mock_dataset, mock_column)

    assert detected_format is None
    mock_dataset.database.get_df.assert_not_called()


def test_detect_column_format_empty_data(
    mock_dataset: MagicMock, mock_column: MagicMock
) -> None:
    """Test format detection with empty data."""
    # Return empty DataFrame
    mock_dataset.database.get_df.return_value = pd.DataFrame()

    detector = DatetimeFormatDetector()
    detected_format = detector.detect_column_format(mock_dataset, mock_column)

    assert detected_format is None


def test_detect_column_format_error_handling(
    mock_dataset: MagicMock, mock_column: MagicMock, caplog: pytest.LogCaptureFixture
) -> None:
    """Test error handling during format detection.

    A failure while querying the target database (bad connection config,
    transient outage, permission errors, etc.) is expected and already
    fully handled -- it must not be captured as an ERROR-level exception,
    since that floods error monitoring with noise for every sample query a
    misconfigured/unreachable database rejects.
    """
    # Simulate database error
    mock_dataset.database.get_df.side_effect = Exception("Database error")

    detector = DatetimeFormatDetector()
    with caplog.at_level(logging.WARNING):
        detected_format = detector.detect_column_format(mock_dataset, mock_column)

    assert detected_format is None
    assert not any(record.levelno >= logging.ERROR for record in caplog.records)
    assert any(
        record.levelno == logging.WARNING and "Could not query column" in record.message
        for record in caplog.records
    )


def test_detect_column_format_internal_error_still_logs_at_error(
    mock_dataset: MagicMock, mock_column: MagicMock, caplog: pytest.LogCaptureFixture
) -> None:
    """A genuine internal bug (not a database-query failure) should still be
    logged at ERROR so it remains visible/actionable, unlike the expected
    database-query failure case above."""
    mock_dataset.database.get_sqla_engine.side_effect = RuntimeError(
        "unexpected internal error"
    )

    detector = DatetimeFormatDetector()
    with caplog.at_level(logging.WARNING):
        detected_format = detector.detect_column_format(mock_dataset, mock_column)

    assert detected_format is None
    assert any(record.levelno >= logging.ERROR for record in caplog.records)
    mock_dataset.database.get_df.assert_not_called()


def test_detect_all_formats(mock_dataset: MagicMock) -> None:
    """Test detecting formats for all temporal columns."""
    # Create mock columns
    col1 = MagicMock(spec=TableColumn)
    col1.column_name = "date1"
    col1.is_temporal = True
    col1.datetime_format = None
    col1.expression = None

    col2 = MagicMock(spec=TableColumn)
    col2.column_name = "date2"
    col2.is_temporal = True
    col2.datetime_format = None
    col2.expression = None

    col3 = MagicMock(spec=TableColumn)
    col3.column_name = "text_col"
    col3.is_temporal = False
    col3.expression = None

    mock_dataset.columns = [col1, col2, col3]

    # Mock database queries
    sample_data1 = pd.DataFrame({"date1": ["2023-01-01", "2023-01-02"]})
    sample_data2 = pd.DataFrame({"date2": ["01/15/2023", "01/16/2023"]})

    mock_dataset.database.get_df.side_effect = [sample_data1, sample_data2]

    detector = DatetimeFormatDetector()
    results = detector.detect_all_formats(mock_dataset)

    assert "date1" in results
    assert "date2" in results
    assert "text_col" not in results
    assert results["date1"] == "%Y-%m-%d"
    assert results["date2"] == "%m/%d/%Y"


def test_detect_all_formats_skip_existing(mock_dataset: MagicMock) -> None:
    """Test that columns with existing formats are skipped unless forced."""
    # Create column with existing format
    col1 = MagicMock(spec=TableColumn)
    col1.column_name = "date1"
    col1.is_temporal = True
    col1.datetime_format = "%Y-%m-%d"
    col1.expression = None

    mock_dataset.columns = [col1]

    detector = DatetimeFormatDetector()
    results = detector.detect_all_formats(mock_dataset, force=False)

    assert results["date1"] == "%Y-%m-%d"
    mock_dataset.database.get_df.assert_not_called()


def test_detect_all_formats_force_redetection(mock_dataset: MagicMock) -> None:
    """Test forced re-detection of formats."""
    # Create column with existing format
    col1 = MagicMock(spec=TableColumn)
    col1.column_name = "date1"
    col1.is_temporal = True
    col1.datetime_format = "%Y-%m-%d"
    col1.expression = None

    mock_dataset.columns = [col1]
    mock_dataset.table_name = "test_table"

    # Return different format
    sample_data = pd.DataFrame({"date1": ["01/15/2023", "01/16/2023"]})
    mock_dataset.database.get_df.return_value = sample_data

    detector = DatetimeFormatDetector()
    results = detector.detect_all_formats(mock_dataset, force=True)

    assert results["date1"] == "%m/%d/%Y"
    assert col1.datetime_format == "%m/%d/%Y"


def test_detect_column_format_virtual_dataset(
    mock_dataset: MagicMock, mock_column: MagicMock
) -> None:
    """Test that virtual datasets are skipped."""
    mock_dataset.is_virtual = True

    detector = DatetimeFormatDetector()
    detected_format = detector.detect_column_format(mock_dataset, mock_column)

    assert detected_format is None
    mock_dataset.database.get_df.assert_not_called()


def test_detect_column_format_expression_column(
    mock_dataset: MagicMock, mock_column: MagicMock
) -> None:
    """Test that expression columns are skipped."""
    mock_column.expression = "DATE_ADD(some_date, INTERVAL 1 DAY)"

    detector = DatetimeFormatDetector()
    detected_format = detector.detect_column_format(mock_dataset, mock_column)

    assert detected_format is None
    mock_dataset.database.get_df.assert_not_called()


def test_detect_column_format_query_has_no_is_not_null(
    mock_dataset: MagicMock, mock_column: MagicMock
) -> None:
    """The sampling query must not include a WHERE IS NOT NULL predicate.

    detect_datetime_format() already calls dropna(), so filtering NULLs
    in SQL is redundant. Worse, on engines like ClickHouse the predicate
    forces a full table scan even with LIMIT, triggering max_rows_to_read
    errors on large tables.
    """
    sample_data = pd.DataFrame(
        {"date_column": ["2023-01-01", "2023-01-02", "2023-01-03"]}
    )
    mock_dataset.database.get_df.return_value = sample_data

    captured_sql: list[str] = []
    original_get_df = mock_dataset.database.get_df

    def capture_sql(sql: str, catalog: str | None, schema: str | None) -> pd.DataFrame:
        captured_sql.append(sql)
        return original_get_df.return_value

    mock_dataset.database.get_df.side_effect = capture_sql

    detector = DatetimeFormatDetector(sample_size=100)
    detector.detect_column_format(mock_dataset, mock_column)

    assert len(captured_sql) == 1
    assert "IS NOT NULL" not in captured_sql[0], (
        f"Query should not contain IS NOT NULL predicate, got: {captured_sql[0]}"
    )


def test_detect_column_format_with_leading_null_samples(
    mock_dataset: MagicMock, mock_column: MagicMock
) -> None:
    """Leading NULL values are ignored during format detection."""
    sample_data = pd.DataFrame(
        {
            "date_column": [
                None,
                None,
                "2023-01-01",
                "2023-01-02",
                "2023-01-03",
            ]
        }
    )
    mock_dataset.database.get_df.return_value = sample_data

    detector = DatetimeFormatDetector(sample_size=5)
    detected_format = detector.detect_column_format(mock_dataset, mock_column)

    assert detected_format == "%Y-%m-%d"
    mock_dataset.database.get_df.assert_called_once()


def test_detect_column_format_runs_unmodified_sql_first(
    mock_dataset: MagicMock, mock_column: MagicMock
) -> None:
    """When the engine accepts the sample, no bounded-read override is used."""
    sample_data = pd.DataFrame({"date_column": ["2023-01-01"]})

    captured_sql: list[str] = []

    def capture_sql(sql: str, catalog: str | None, schema: str) -> pd.DataFrame:
        captured_sql.append(sql)
        return sample_data

    mock_dataset.database.get_df.side_effect = capture_sql

    detector = DatetimeFormatDetector(sample_size=100)
    detector.detect_column_format(mock_dataset, mock_column)

    assert len(captured_sql) == 1
    assert "SETTINGS" not in captured_sql[0]


def test_detect_column_format_retries_with_bounded_read_on_read_limit(
    mock_dataset: MagicMock, mock_column: MagicMock
) -> None:
    """A read-limit rejection is retried once with the bounded-read override."""
    sample_data = pd.DataFrame({"date_column": ["2023-01-01"]})

    captured_sql: list[str] = []

    def reject_then_succeed(sql: str, catalog: str | None, schema: str) -> pd.DataFrame:
        captured_sql.append(sql)
        if "SETTINGS" not in sql:
            raise Exception(  # noqa: TRY002
                "Code: 158. DB::Exception: Limit for rows (controlled by "
                "'max_rows_to_read' setting) exceeded. (TOO_MANY_ROWS)"
            )
        return sample_data

    mock_dataset.database.get_df.side_effect = reject_then_succeed

    detector = DatetimeFormatDetector(sample_size=100)
    detected_format = detector.detect_column_format(mock_dataset, mock_column)

    assert detected_format is not None
    assert len(captured_sql) == 2
    assert captured_sql[1].endswith("SETTINGS read_overflow_mode='break'")


def test_detect_column_format_read_limit_error_logs_warning(
    mock_dataset: MagicMock,
    mock_column: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A read limit still refusing the sample after the bounded-read retry
    is a database-query failure: logged at WARNING, never ERROR."""
    mock_dataset.database.get_df.side_effect = Exception(
        "Code: 158. DB::Exception: Limit for rows (controlled by "
        "'max_rows_to_read' setting) exceeded. (TOO_MANY_ROWS)"
    )

    detector = DatetimeFormatDetector()
    with caplog.at_level(logging.WARNING):
        detected_format = detector.detect_column_format(mock_dataset, mock_column)

    assert detected_format is None
    assert not any(record.levelno >= logging.ERROR for record in caplog.records)
    assert any(
        record.levelno == logging.WARNING and "Could not query column" in record.message
        for record in caplog.records
    )


def test_detect_column_format_failed_retry_surfaces_original_error(
    mock_dataset: MagicMock,
    mock_column: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """When the bounded-read retry itself fails (e.g. a readonly connection
    rejecting in-query SETTINGS), the WARNING carries the original read-limit
    error, not the retry failure."""

    def reject_both(sql: str, catalog: str | None, schema: str) -> pd.DataFrame:
        if "SETTINGS" in sql:
            raise Exception(  # noqa: TRY002
                "Code: 164. DB::Exception: Cannot modify 'read_overflow_mode' "
                "setting in readonly mode. (READONLY)"
            )
        raise Exception(  # noqa: TRY002
            "Code: 158. DB::Exception: Limit for rows exceeded. (TOO_MANY_ROWS)"
        )

    mock_dataset.database.get_df.side_effect = reject_both

    detector = DatetimeFormatDetector()
    with caplog.at_level(logging.WARNING):
        detected_format = detector.detect_column_format(mock_dataset, mock_column)

    assert detected_format is None
    warnings = [
        record.getMessage()
        for record in caplog.records
        if record.levelno == logging.WARNING
        and "Could not query column" in record.message
    ]
    assert len(warnings) == 1
    assert "TOO_MANY_ROWS" in warnings[0]
    assert "READONLY" not in warnings[0]


def test_detect_all_formats_summary_reports_detected_of_attempted(
    mock_dataset: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The summary reports detected vs attempted counts."""
    col1 = MagicMock(spec=TableColumn)
    col1.column_name = "date1"
    col1.is_temporal = True
    col1.datetime_format = None
    col1.expression = None

    col2 = MagicMock(spec=TableColumn)
    col2.column_name = "date2"
    col2.is_temporal = True
    col2.datetime_format = None
    col2.expression = None

    mock_dataset.columns = [col1, col2]

    sample_data = pd.DataFrame({"date1": ["2023-01-01", "2023-01-02"]})
    mock_dataset.database.get_df.side_effect = [
        sample_data,
        Exception("TOO_MANY_ROWS"),
    ]

    detector = DatetimeFormatDetector()
    with caplog.at_level("INFO"):
        results = detector.detect_all_formats(mock_dataset)

    assert results == {"date1": "%Y-%m-%d", "date2": None}
    summary = [
        record
        for record in caplog.records
        if "Detected formats for" in record.getMessage()
    ]
    assert len(summary) == 1
    assert "1 of 2 temporal columns" in summary[0].getMessage()


def test_detect_all_formats_zero_detected_is_not_logged_as_success(
    mock_dataset: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A 0-of-N run logs a WARNING summary, not a success-looking INFO."""
    col1 = MagicMock(spec=TableColumn)
    col1.column_name = "date1"
    col1.is_temporal = True
    col1.datetime_format = None
    col1.expression = None

    mock_dataset.columns = [col1]
    mock_dataset.database.get_df.side_effect = Exception("TOO_MANY_ROWS")

    detector = DatetimeFormatDetector()
    with caplog.at_level("INFO"):
        results = detector.detect_all_formats(mock_dataset)

    assert results == {"date1": None}
    summary = [
        record
        for record in caplog.records
        if "Detected formats for" in record.getMessage()
    ]
    assert len(summary) == 1
    assert summary[0].levelname == "WARNING"
    assert "0 of 1 temporal columns" in summary[0].getMessage()
