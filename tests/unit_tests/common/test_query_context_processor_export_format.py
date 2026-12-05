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
"""Integration tests for number-formatted CSV/XLSX export in get_data()."""

import io
from decimal import Decimal
from types import SimpleNamespace
from typing import Any, cast

import pandas as pd
import pytest

from superset.common.chart_data import ChartDataResultFormat, ChartDataResultType
from superset.common.query_context import QueryContext
from superset.common.query_context_processor import QueryContextProcessor
from superset.utils.core import GenericDataType
from tests.unit_tests.conftest import with_feature_flags


def _make_processor(
    result_format: ChartDataResultFormat,
    form_data: dict[str, Any],
    datasource_data: dict[str, Any] | None = None,
    result_type: ChartDataResultType = ChartDataResultType.FULL,
) -> QueryContextProcessor:
    datasource = SimpleNamespace(data=datasource_data or {})
    context = SimpleNamespace(
        datasource=datasource,
        result_format=result_format,
        result_type=result_type,
        form_data=form_data,
    )
    return QueryContextProcessor(cast(QueryContext, context))


def _csv_text(payload: str | bytes | list[dict[str, Any]]) -> str:
    # get_data() is typed as a union over export formats; the CSV branch always
    # returns bytes, so narrow before decoding.
    assert isinstance(payload, bytes)
    return payload.decode("utf-8-sig")


def _read_xlsx_column(
    payload: str | bytes | list[dict[str, Any]], column: str
) -> list[Any]:
    # The XLSX branch of get_data() always returns bytes; narrow the union.
    assert isinstance(payload, bytes)
    frame = pd.read_excel(io.BytesIO(payload))
    return frame[column].tolist()


def _read_xlsx_raw_cell(
    payload: str | bytes | list[dict[str, Any]], row: int, col: int
) -> tuple[Any, str]:
    # Read the stored value *and* its cell type straight from the workbook, so a
    # formatted string that XLSX re-serialization turned back into a number is
    # distinguishable from one kept as text (openpyxl data_type "s" vs "n").
    from openpyxl import load_workbook

    assert isinstance(payload, bytes)
    worksheet = load_workbook(io.BytesIO(payload)).active
    cell = worksheet.cell(row=row, column=col)
    return cell.value, cell.data_type


# @AC-FR001-01
@with_feature_flags(EXPORT_FORMATTED_NUMBERS=True)
def test_csv_export_applies_configured_number_format(app_context: None) -> None:
    processor = _make_processor(
        ChartDataResultFormat.CSV,
        {"column_config": {"amount": {"d3NumberFormat": ",.1f"}}},
    )
    df = pd.DataFrame({"amount": [19.7999992]})

    result = processor.get_data(df, [GenericDataType.NUMERIC])

    text = _csv_text(result)
    assert "19.8" in text
    assert "19.7999992" not in text


# @AC-FR001-03
@with_feature_flags(EXPORT_FORMATTED_NUMBERS=True)
def test_csv_export_unformattable_value_takes_fixed_point_fallback(
    app_context: None,
) -> None:
    processor = _make_processor(ChartDataResultFormat.CSV, {})
    df = pd.DataFrame({"amount": [Decimal("19.7999992")]})

    result = processor.get_data(df, [GenericDataType.NUMERIC])

    text = _csv_text(result)
    # Exact fixed-point text, never a float repr / scientific notation.
    assert "19.7999992" in text
    assert "e" not in text.lower().split("amount")[-1]


# @AC-FR002-01
@with_feature_flags(EXPORT_FORMATTED_NUMBERS=True)
def test_xlsx_export_matches_csv_for_shared_column(app_context: None) -> None:
    form_data = {"column_config": {"amount": {"d3NumberFormat": ",.1f"}}}

    csv_processor = _make_processor(ChartDataResultFormat.CSV, form_data)
    csv_result = csv_processor.get_data(
        pd.DataFrame({"amount": [19.7999992]}), [GenericDataType.NUMERIC]
    )
    csv_value = _csv_text(csv_result).splitlines()[1].strip()

    xlsx_processor = _make_processor(ChartDataResultFormat.XLSX, form_data)
    xlsx_result = xlsx_processor.get_data(
        pd.DataFrame({"amount": [19.7999992]}), [GenericDataType.NUMERIC]
    )
    xlsx_value = _read_xlsx_column(xlsx_result, "amount")[0]

    # Both formats display 19.8 for the same source value; the formatted text is
    # now kept as a string in XLSX too, so the configured decimals survive.
    assert str(xlsx_value) == csv_value == "19.8"


# @AC-FR004-01
@with_feature_flags(EXPORT_FORMATTED_NUMBERS=True)
def test_csv_escapes_formatted_formula_prefixed_value(app_context: None) -> None:
    processor = _make_processor(
        ChartDataResultFormat.CSV,
        {"column_config": {"amount": {"d3NumberFormat": "+,.1f"}}},
    )
    df = pd.DataFrame({"amount": [19.7999992]})

    result = processor.get_data(df, [GenericDataType.NUMERIC])

    text = _csv_text(result)
    # The formatter emits "+19.8"; escaping (which runs after formatting)
    # must prefix the formula-like value with a single quote.
    assert "'+19.8" in text


# @AC-FR004-02
@with_feature_flags(EXPORT_FORMATTED_NUMBERS=True)
def test_xlsx_quotes_formatted_formula_prefixed_value(app_context: None) -> None:
    processor = _make_processor(
        ChartDataResultFormat.XLSX,
        {"column_config": {"amount": {"d3NumberFormat": "+,.2f"}}},
    )
    df = pd.DataFrame({"amount": [1234567.891]})

    result = processor.get_data(df, [GenericDataType.NUMERIC])

    # The formatter emits "+1,234,567.89"; formula-quoting (which runs after
    # formatting) must prefix the formula-like value with a single quote.
    value = _read_xlsx_column(result, "amount")[0]
    assert value == "'+1,234,567.89"


# @AC-FR004-02
@with_feature_flags(EXPORT_FORMATTED_NUMBERS=True)
def test_xlsx_does_not_quote_formatted_negative_number(app_context: None) -> None:
    # A formatted negative number must stay a plain negative, not be escaped into
    # the literal text "'-3.50". The XLSX formula guard mirrors the CSV writer's
    # ``_is_negative_number`` exemption, so a leading minus sign is left intact.
    processor = _make_processor(
        ChartDataResultFormat.XLSX,
        {"column_config": {"amount": {"d3NumberFormat": ",.2f"}}},
    )
    df = pd.DataFrame({"amount": [-3.5]})

    result = processor.get_data(df, [GenericDataType.NUMERIC])

    value, data_type = _read_xlsx_raw_cell(result, row=2, col=1)
    # Kept as text (so the trailing decimal survives) but without a quote prefix.
    assert data_type == "s"
    assert value == "-3.50"


# @AC-FR004-02
@with_feature_flags(EXPORT_FORMATTED_NUMBERS=True)
def test_csv_does_not_escape_formatted_negative_number(app_context: None) -> None:
    # CSV/XLSX parity: the same formatted negative is not escaped in CSV either.
    processor = _make_processor(
        ChartDataResultFormat.CSV,
        {"column_config": {"amount": {"d3NumberFormat": ",.2f"}}},
    )
    df = pd.DataFrame({"amount": [-3.5]})

    result = processor.get_data(df, [GenericDataType.NUMERIC])

    amount_cells = pd.read_csv(io.StringIO(_csv_text(result)), dtype=str)[
        "amount"
    ].tolist()
    assert amount_cells == ["-3.50"]


# @AC-FR004-02
@with_feature_flags(EXPORT_FORMATTED_NUMBERS=True)
def test_xlsx_still_quotes_warehouse_formula_string(app_context: None) -> None:
    # The negative-number exemption must not weaken the formula-injection guard:
    # a genuine warehouse string that starts with a formula prefix is still
    # quoted. ``label`` is a STRING column, so it is not number-formatted.
    processor = _make_processor(
        ChartDataResultFormat.XLSX,
        {"column_config": {"amount": {"d3NumberFormat": ",.2f"}}},
    )
    df = pd.DataFrame({"label": ["=1+1"], "amount": [-3.5]})

    result = processor.get_data(df, [GenericDataType.STRING, GenericDataType.NUMERIC])

    label_value, label_type = _read_xlsx_raw_cell(result, row=2, col=1)
    assert label_type == "s"
    assert label_value == "'=1+1"


# @AC-FR006-02
def test_flag_off_csv_and_xlsx_byte_identical(app_context: None) -> None:
    form_data = {"column_config": {"amount": {"d3NumberFormat": ",.1f"}}}

    csv_processor = _make_processor(ChartDataResultFormat.CSV, form_data)
    csv_result = csv_processor.get_data(
        pd.DataFrame({"amount": [19.7999992]}), [GenericDataType.NUMERIC]
    )
    # Flag defaults to False: the raw float survives unformatted.
    assert b"19.7999992" in csv_result
    assert b"19.8" not in csv_result

    xlsx_processor = _make_processor(ChartDataResultFormat.XLSX, form_data)
    xlsx_result = xlsx_processor.get_data(
        pd.DataFrame({"amount": [19.7999992]}), [GenericDataType.NUMERIC]
    )
    assert _read_xlsx_column(xlsx_result, "amount")[0] == 19.7999992


# @AC-FR005-01
@with_feature_flags(EXPORT_FORMATTED_NUMBERS=True)
def test_json_result_unchanged_by_formatting_stage(app_context: None) -> None:
    processor = _make_processor(
        ChartDataResultFormat.JSON,
        {"column_config": {"amount": {"d3NumberFormat": ",.1f"}}},
    )
    df = pd.DataFrame({"amount": [19.7999992]})

    result = processor.get_data(df, [GenericDataType.NUMERIC])

    # JSON path returns records before the table_like formatting stage.
    assert result == [{"amount": 19.7999992}]


# @AC-FR001-02
@with_feature_flags(EXPORT_FORMATTED_NUMBERS=True)
def test_csv_export_de_locale_formats_consistently(app_context: None, mocker) -> None:
    # A ``de`` request locale drives the currency symbol position; the d3 number
    # grammar itself is locale-independent, matching the frontend d3-format.
    mocker.patch("superset.utils.number_format.get_locale", return_value="de_DE")
    processor = _make_processor(
        ChartDataResultFormat.CSV,
        {
            "column_config": {
                "amount": {
                    "d3NumberFormat": ",.2f",
                    "currencyFormat": {"symbol": "EUR", "symbolPosition": None},
                }
            }
        },
    )
    df = pd.DataFrame({"amount": [1234.5]})

    result = processor.get_data(df, [GenericDataType.NUMERIC])

    text = _csv_text(result)
    # Consistent localized currency text: no raw float survives, and the value
    # is not coerced to a date.
    assert "€" in text
    assert "1234.5" not in text
    assert "1,234.50" in text
    assert "Mai" not in text


# @AC-FR002-02
@with_feature_flags(EXPORT_FORMATTED_NUMBERS=True)
def test_xlsx_export_de_locale_value_not_date_coerced(
    app_context: None, mocker
) -> None:
    # A localized currency value stays a string through the XLSX text path;
    # ``apply_column_types`` cannot re-coerce it to a number (or a date).
    mocker.patch("superset.utils.number_format.get_locale", return_value="de_DE")
    processor = _make_processor(
        ChartDataResultFormat.XLSX,
        {
            "column_config": {
                "amount": {
                    "d3NumberFormat": ",.2f",
                    "currencyFormat": {"symbol": "EUR", "symbolPosition": None},
                }
            }
        },
    )
    df = pd.DataFrame({"amount": [1234.5]})

    result = processor.get_data(df, [GenericDataType.NUMERIC])

    value = _read_xlsx_column(result, "amount")[0]
    # The cell is the formatted string, never a datetime and never "03. Mai".
    assert isinstance(value, str)
    assert "€" in value
    assert "1,234.50" in value
    assert not isinstance(value, pd.Timestamp)
    assert "Mai" not in value


# @AC-FR005-01
@with_feature_flags(EXPORT_FORMATTED_NUMBERS=True)
def test_arrow_result_byte_identical_with_flag_on(app_context: None) -> None:
    form_data = {"column_config": {"amount": {"d3NumberFormat": ",.1f"}}}
    source = pd.DataFrame({"amount": [19.7999992]})

    on_processor = _make_processor(ChartDataResultFormat.ARROW, form_data)
    on_bytes = on_processor.get_data(source.copy(), [GenericDataType.NUMERIC])

    # Re-serialize the untouched frame independently: the formatting stage runs
    # only on the table_like branch, so Arrow must be byte-for-byte identical.
    reference = QueryContextProcessor._to_arrow_ipc(source.copy())

    assert isinstance(on_bytes, bytes)
    assert on_bytes == reference


# @AC-FR005-01
def test_arrow_result_identical_regardless_of_flag(app_context: None) -> None:
    # The flag-off Arrow bytes equal the independently serialized reference too,
    # confirming the stage never touches the Arrow branch in either state.
    form_data = {"column_config": {"amount": {"d3NumberFormat": ",.1f"}}}
    source = pd.DataFrame({"amount": [19.7999992]})

    off_processor = _make_processor(ChartDataResultFormat.ARROW, form_data)
    off_bytes = off_processor.get_data(source.copy(), [GenericDataType.NUMERIC])
    reference = QueryContextProcessor._to_arrow_ipc(source.copy())

    assert off_bytes == reference


# @AC-FR005-02
def test_sql_lab_decimal_formatting_path_is_untouched() -> None:
    # Scope guard: the SQL Lab export never routes through the chart-export
    # number formatting.
    import inspect

    from superset.commands.sql_lab import export as sql_lab_export

    source = inspect.getsource(sql_lab_export)
    assert "apply_export_number_formats" not in source
    assert "EXPORT_FORMATTED_NUMBERS" not in source


# @AC-FR003-01
@with_feature_flags(EXPORT_FORMATTED_NUMBERS=True)
def test_csv_export_null_nan_inf_pass_through(app_context: None) -> None:
    # Edge values through the full export path: no raise, nulls stay blank, and
    # a configured column still renders its finite cells.
    processor = _make_processor(
        ChartDataResultFormat.CSV,
        {"column_config": {"amount": {"d3NumberFormat": ",.1f"}}},
    )
    df = pd.DataFrame(
        {
            "label": ["ok", None, "z"],
            "amount": [19.75, float("nan"), float("inf")],
        }
    )

    result = processor.get_data(df, [GenericDataType.STRING, GenericDataType.NUMERIC])

    text = _csv_text(result)
    # The finite cell is formatted; the frame still has three data rows.
    assert "19.8" in text
    assert len(text.strip().splitlines()) == 1 + 3


# @AC-FR003-02
@with_feature_flags(EXPORT_FORMATTED_NUMBERS=True)
def test_csv_export_unformattable_decimal_edge_values(app_context: None) -> None:
    # Fixed-point fallback over a column with no config: finite decimals become
    # exact text, non-finite decimals and None pass through without raising.
    processor = _make_processor(ChartDataResultFormat.CSV, {})
    df = pd.DataFrame(
        {"amount": [Decimal("19.7999992"), Decimal("NaN"), None]},
        dtype=object,
    )

    result = processor.get_data(df, [GenericDataType.NUMERIC])

    text = _csv_text(result)
    assert "19.7999992" in text
    # No scientific notation leaked into the serialized decimal.
    assert "e+" not in text.lower()


# @AC-FR002-01
@with_feature_flags(EXPORT_FORMATTED_NUMBERS=True)
def test_xlsx_export_keeps_configured_trailing_decimals(app_context: None) -> None:
    # A ",.2f" format renders 3.5 as "3.50"; the XLSX cell must stay text so the
    # trailing zero is not coerced back to the number 3.5 by apply_column_types.
    # (pd.read_excel would re-infer a numeric-looking string, so read the raw
    # cell via openpyxl to observe what was actually stored.)
    from openpyxl import load_workbook

    processor = _make_processor(
        ChartDataResultFormat.XLSX,
        {"column_config": {"amount": {"d3NumberFormat": ",.2f"}}},
    )
    df = pd.DataFrame({"amount": [3.5]})

    result = processor.get_data(df, [GenericDataType.NUMERIC])

    assert isinstance(result, bytes)
    cell = load_workbook(io.BytesIO(result)).active["A2"]
    assert cell.data_type == "s"
    assert cell.value == "3.50"


# @AC-FR001-01
@with_feature_flags(EXPORT_FORMATTED_NUMBERS=True)
def test_chart_config_format_wins_over_saved_datasource_format(
    app_context: None,
) -> None:
    # A chart's column_config override must win over the datasource's saved
    # per-metric format and currency, pinning the config.get(...) precedence in
    # apply_export_number_formats (a saved ",.2f"/USD would otherwise leak).
    processor = _make_processor(
        ChartDataResultFormat.CSV,
        {
            "column_config": {
                "amount": {
                    "d3NumberFormat": ",.1f",
                    "currencyFormat": {"symbol": "EUR", "symbolPosition": None},
                }
            }
        },
        datasource_data={
            "column_formats": {"amount": ",.2f"},
            "currency_formats": {"amount": {"symbol": "USD"}},
        },
    )
    df = pd.DataFrame({"amount": [1234.5]})

    result = processor.get_data(df, [GenericDataType.NUMERIC])

    text = _csv_text(result)
    # The chart override (one decimal, EUR) wins over the saved format.
    assert "€" in text
    assert "1,234.5" in text
    assert "1,234.50" not in text
    assert "$" not in text


# @AC-FR001-01
@with_feature_flags(EXPORT_FORMATTED_NUMBERS=True)
def test_small_number_format_forwarded_to_export(app_context: None) -> None:
    # The column's d3SmallNumberFormat is applied per cell: a sub-one value takes
    # it while larger values keep the column's normal format, matching the chart.
    processor = _make_processor(
        ChartDataResultFormat.CSV,
        {
            "column_config": {
                "amount": {
                    "d3NumberFormat": ",.0f",
                    "d3SmallNumberFormat": ",.1%",
                }
            }
        },
    )
    df = pd.DataFrame({"amount": [0.125, 5.0]})

    result = processor.get_data(df, [GenericDataType.NUMERIC])

    text = _csv_text(result)
    # Parse the column so the assertion pins both cells exactly: the sub-one
    # value takes the small-number format and the larger value the main format.
    # (A bare ``"5" in text`` would already be satisfied by the ``12.5%`` cell.)
    amount_cells = pd.read_csv(io.StringIO(text), dtype=str)["amount"].tolist()
    assert amount_cells == ["12.5%", "5"]


# @AC-FR001-01
@with_feature_flags(EXPORT_FORMATTED_NUMBERS=True)
def test_post_processed_export_skips_pre_pivot_formatting(app_context: None) -> None:
    # A POST_PROCESSED export for a post-processor viz_type (table/pivot_table_v2)
    # is re-parsed and pivoted by apply_client_processing, so get_data must leave
    # the raw numbers here to avoid turning a formatted thousands string into NaN;
    # formatting happens after post-processing.
    processor = _make_processor(
        ChartDataResultFormat.CSV,
        {
            "viz_type": "pivot_table_v2",
            "column_config": {"amount": {"d3NumberFormat": ",.1f"}},
        },
        result_type=ChartDataResultType.POST_PROCESSED,
    )
    df = pd.DataFrame({"amount": [19.7999992]})

    result = processor.get_data(df, [GenericDataType.NUMERIC])

    text = _csv_text(result)
    # Raw value survives: the pre-pivot formatting stage was skipped.
    assert "19.7999992" in text
    assert "19.8" not in text


# @AC-FR001-01
@with_feature_flags(EXPORT_FORMATTED_NUMBERS=True)
def test_post_processed_export_without_post_processor_is_formatted(
    app_context: None,
) -> None:
    # A POST_PROCESSED export for a viz_type with no post-processor (e.g. a
    # bar chart, as scheduled reports/alerts request) is returned unchanged by
    # apply_client_processing, so get_data must still format it here.
    processor = _make_processor(
        ChartDataResultFormat.CSV,
        {
            "viz_type": "echarts_timeseries_bar",
            "column_config": {"amount": {"d3NumberFormat": ",.1f"}},
        },
        result_type=ChartDataResultType.POST_PROCESSED,
    )
    df = pd.DataFrame({"amount": [19.7999992]})

    result = processor.get_data(df, [GenericDataType.NUMERIC])

    text = _csv_text(result)
    assert "19.8" in text
    assert "19.7999992" not in text


# @AC-FR001-01
@with_feature_flags(EXPORT_FORMATTED_NUMBERS=True)
def test_post_processed_export_formatted_by_client_processing(
    app_context: None,
) -> None:
    # Round trip: get_data skips the pre-pivot stage for a post-processor
    # viz_type, so the numbers must be formatted by apply_client_processing after
    # the pivot/table arithmetic. This fails if that post-processing formatting
    # branch regresses -- get_data alone would ship an unformatted aggregate.
    from superset.charts.client_processing import apply_client_processing

    form_data = {
        "viz_type": "table",
        "column_config": {"amount": {"d3NumberFormat": ",.2f"}},
    }
    processor = _make_processor(
        ChartDataResultFormat.CSV,
        form_data,
        result_type=ChartDataResultType.POST_PROCESSED,
    )
    df = pd.DataFrame({"amount": [2234.5]})

    raw = processor.get_data(df, [GenericDataType.NUMERIC])
    # Pre-pivot formatting was skipped: the aggregate is still unformatted here.
    assert "2,234.50" not in _csv_text(raw)

    result = {
        "queries": [{"result_format": ChartDataResultFormat.CSV, "data": raw}],
    }
    processed = apply_client_processing(result, form_data, None)

    assert "2,234.50" in processed["queries"][0]["data"]


# @AC-FR002-01
@with_feature_flags(EXPORT_FORMATTED_NUMBERS=True)
def test_xlsx_export_keeps_configured_decimals_as_text(app_context: None) -> None:
    # The export gate also fires for XLSX. 3.5 with ",.2f" renders to "3.50";
    # without treating the formatted column as text, apply_column_types would
    # coerce it back to the number 3.5 and drop the trailing zero. Read the raw
    # cell so a re-numericized value (data_type "n", 3.5) fails the assertion.
    processor = _make_processor(
        ChartDataResultFormat.XLSX,
        {"column_config": {"amount": {"d3NumberFormat": ",.2f"}}},
    )
    df = pd.DataFrame({"amount": [3.5]})

    result = processor.get_data(df, [GenericDataType.NUMERIC])

    value, data_type = _read_xlsx_raw_cell(result, row=2, col=1)
    assert value == "3.50"
    assert data_type == "s"


@with_feature_flags(EXPORT_FORMATTED_NUMBERS=True)
def test_xlsx_export_keeps_unformatted_numeric_columns_as_numbers(
    app_context: None,
) -> None:
    # Only a column that resolved a format becomes text. One with nothing
    # configured keeps numeric cells, so sums and charts still work in Excel.
    processor = _make_processor(
        ChartDataResultFormat.XLSX,
        {"column_config": {"amount": {"d3NumberFormat": ",.2f"}}},
    )
    df = pd.DataFrame({"amount": [1234.5], "count": [7]})

    result = processor.get_data(df, [GenericDataType.NUMERIC, GenericDataType.NUMERIC])

    assert _read_xlsx_raw_cell(result, row=2, col=1) == ("1,234.50", "s")
    assert _read_xlsx_raw_cell(result, row=2, col=2) == (7, "n")


@with_feature_flags(EXPORT_FORMATTED_NUMBERS=True)
def test_csv_export_metrics_sharing_a_verbose_name_keep_their_formats(
    app_context: None,
) -> None:
    # get_data renames both metrics to one verbose label; each still takes the
    # format saved for its own metric rather than one shared between them.
    processor = _make_processor(
        ChartDataResultFormat.CSV,
        {},
        datasource_data={
            "verbose_map": {"revenue": "Total", "share": "Total"},
            "column_formats": {"revenue": ",.2f", "share": ".1%"},
        },
    )
    df = pd.DataFrame({"revenue": [1234.5], "share": [0.25]})

    result = processor.get_data(df, [GenericDataType.NUMERIC, GenericDataType.NUMERIC])

    lines = _csv_text(result).splitlines()
    assert lines[0] == "Total,Total"
    assert lines[1] == '"1,234.50",25.0%'


@with_feature_flags(EXPORT_FORMATTED_NUMBERS=True)
def test_post_processed_ag_grid_export_is_formatted_in_get_data(
    app_context: None,
) -> None:
    # The AG Grid table has a post-processor, but apply_client_processing hands
    # its CSV back as it came in, so get_data must not skip formatting for it:
    # otherwise a ``,.1f`` report writes the raw 1234.56 instead of 1,234.6.
    from superset.charts.client_processing import apply_client_processing

    form_data = {
        "viz_type": "ag-grid-table",
        "column_config": {"amount": {"d3NumberFormat": ",.1f"}},
    }
    processor = _make_processor(
        ChartDataResultFormat.CSV,
        form_data,
        result_type=ChartDataResultType.POST_PROCESSED,
    )
    df = pd.DataFrame({"amount": [1234.56]})

    raw = processor.get_data(df, [GenericDataType.NUMERIC])
    result = {
        "queries": [{"result_format": ChartDataResultFormat.CSV, "data": raw}],
    }
    processed = apply_client_processing(result, form_data, None)

    data = processed["queries"][0]["data"]
    cells = pd.read_csv(io.StringIO(_csv_text(data)), dtype=str)
    assert cells["amount"].tolist() == ["1,234.6"]


@pytest.mark.parametrize(
    "result_format", [ChartDataResultFormat.CSV, ChartDataResultFormat.XLSX]
)
@pytest.mark.parametrize(
    ("d3_format", "value", "expected"),
    [
        (",.2f", -1234.5, "-1,234.50"),
        (".1%", -0.125, "-12.5%"),
        ("$,.2f", -0.125, "-$0.13"),
        (",.3s", -1234567, "-1.23M"),
    ],
)
@with_feature_flags(EXPORT_FORMATTED_NUMBERS=True)
def test_formatted_negative_is_not_formula_quoted(
    app_context: None,
    result_format: ChartDataResultFormat,
    d3_format: str,
    value: float,
    expected: str,
) -> None:
    # A formatted negative carries grouping, a percent sign, a currency symbol
    # or an SI suffix; its leading ``-`` is still a sign, not a formula.
    processor = _make_processor(
        result_format, {"column_config": {"amount": {"d3NumberFormat": d3_format}}}
    )
    df = pd.DataFrame({"amount": [value]})

    result = processor.get_data(df, [GenericDataType.NUMERIC])

    if result_format == ChartDataResultFormat.CSV:
        cells = pd.read_csv(io.StringIO(_csv_text(result)), dtype=str)
        assert cells["amount"].tolist() == [expected]
    else:
        assert _read_xlsx_raw_cell(result, row=2, col=1) == (expected, "s")


@pytest.mark.parametrize(
    "result_format", [ChartDataResultFormat.CSV, ChartDataResultFormat.XLSX]
)
@with_feature_flags(EXPORT_FORMATTED_NUMBERS=True)
def test_post_processed_table_negative_is_not_formula_quoted(
    app_context: None, result_format: ChartDataResultFormat
) -> None:
    # A table report is formatted by apply_client_processing, whose writers must
    # also see the formatted columns: -1,234.50 is written as is in CSV and XLSX.
    from superset.charts.client_processing import apply_client_processing

    form_data = {
        "viz_type": "table",
        "metrics": ["amount"],
        "column_config": {"amount": {"d3NumberFormat": ",.2f"}},
    }
    processor = _make_processor(
        result_format, form_data, result_type=ChartDataResultType.POST_PROCESSED
    )
    df = pd.DataFrame({"amount": [-1234.5]})

    raw = processor.get_data(df, [GenericDataType.NUMERIC])
    result = {"queries": [{"result_format": result_format, "data": raw}]}
    data = apply_client_processing(result, form_data, None)["queries"][0]["data"]

    if result_format == ChartDataResultFormat.CSV:
        cells = pd.read_csv(io.StringIO(data), dtype=str)
        assert cells["amount"].tolist() == ["-1,234.50"]
    else:
        assert _read_xlsx_raw_cell(data, row=2, col=1) == ("-1,234.50", "s")


@with_feature_flags(EXPORT_FORMATTED_NUMBERS=True)
def test_formatted_column_still_quotes_formula_shaped_negative(
    app_context: None,
) -> None:
    # Only the number shape is exempt: a warehouse string in a formatted column
    # that reads as a formula after its ``-`` is still escaped.
    processor = _make_processor(
        ChartDataResultFormat.CSV,
        {"column_config": {"amount": {"d3NumberFormat": ",.2f"}}},
    )
    injected = "-2+3+cmd|" + chr(39) + " /C calc" + chr(39) + "!A0"
    df = pd.DataFrame({"amount": ["-1+1", injected]}, dtype=object)

    result = processor.get_data(df, [GenericDataType.NUMERIC])

    cells = pd.read_csv(io.StringIO(_csv_text(result)), dtype=str)["amount"].tolist()
    assert all(cell.startswith(chr(39)) for cell in cells)


@with_feature_flags(EXPORT_FORMATTED_NUMBERS=True)
def test_csv_fallback_uses_configured_decimal_separator(
    app_context: None, mocker
) -> None:
    # The fallback replaces numbers ``to_csv`` would have written with
    # ``CSV_EXPORT["decimal"]``, so it writes that separator too.
    from flask import current_app

    mocker.patch.dict(current_app.config["CSV_EXPORT"], {"decimal": ",", "sep": ";"})
    processor = _make_processor(ChartDataResultFormat.CSV, {})
    df = pd.DataFrame({"amount": [19.75, 1e-07]})

    result = processor.get_data(df, [GenericDataType.NUMERIC])

    cells = pd.read_csv(io.StringIO(_csv_text(result)), sep=";", dtype=str)
    assert cells["amount"].tolist() == ["19,75", "0,0000001"]


@with_feature_flags(EXPORT_FORMATTED_NUMBERS=True)
def test_csv_fallback_keeps_float32_precision(app_context: None) -> None:
    # A float32 cell reaches the fallback widened to float64; it is written with
    # its own shortest repr, as ``to_csv`` writes it with the flag off.
    processor = _make_processor(ChartDataResultFormat.CSV, {})
    df = pd.DataFrame({"amount": pd.Series([19.8, None], dtype="float32")})

    result = processor.get_data(df, [GenericDataType.NUMERIC])

    cells = pd.read_csv(io.StringIO(_csv_text(result)), dtype=str)
    assert cells["amount"].tolist()[0] == "19.8"


@pytest.mark.parametrize("viz_type", ["table", "ag-grid-table"])
@with_feature_flags(EXPORT_FORMATTED_NUMBERS=True)
def test_unconfigured_table_metric_matches_report(
    app_context: None, viz_type: str
) -> None:
    # A download and a scheduled report of one Table chart write the same text:
    # an unconfigured metric defaults to SMART_NUMBER on both routes, as the
    # chart shows it. A plain numeric column keeps the fixed-point fallback.
    from superset.charts.client_processing import apply_client_processing

    form_data = {"viz_type": viz_type, "metrics": ["amount"]}
    df = pd.DataFrame({"amount": [1234567.5], "id": [1234567.5]})
    coltypes = [GenericDataType.NUMERIC, GenericDataType.NUMERIC]

    download = _make_processor(ChartDataResultFormat.CSV, form_data).get_data(
        df.copy(), coltypes
    )
    report_raw = _make_processor(
        ChartDataResultFormat.CSV,
        form_data,
        result_type=ChartDataResultType.POST_PROCESSED,
    ).get_data(df.copy(), coltypes)
    report = apply_client_processing(
        {"queries": [{"result_format": ChartDataResultFormat.CSV, "data": report_raw}]},
        form_data,
        None,
    )["queries"][0]["data"]
    report_text = report if isinstance(report, str) else _csv_text(report)

    download_cells = pd.read_csv(io.StringIO(_csv_text(download)), dtype=str)
    report_cells = pd.read_csv(io.StringIO(report_text), dtype=str)
    assert download_cells["amount"].tolist() == ["1.23M"]
    assert report_cells["amount"].tolist() == ["1.23M"]
    assert download_cells["id"].tolist() == ["1234567.5"]


@pytest.mark.parametrize("viz_type", ["table", "ag-grid-table"])
@with_feature_flags(EXPORT_FORMATTED_NUMBERS=True)
def test_xlsx_download_keeps_unconfigured_table_metric_numeric(
    app_context: None, viz_type: str
) -> None:
    # The SMART_NUMBER default is a CSV concern: in XLSX an unconfigured metric
    # stays a number cell, so Excel can still sum it and no digits are lost.
    processor = _make_processor(
        ChartDataResultFormat.XLSX, {"viz_type": viz_type, "metrics": ["amount"]}
    )
    df = pd.DataFrame({"amount": [1234567.5]})

    result = processor.get_data(df, [GenericDataType.NUMERIC])

    assert _read_xlsx_raw_cell(result, row=2, col=1) == (1234567.5, "n")


@with_feature_flags(EXPORT_FORMATTED_NUMBERS=True)
def test_report_metrics_sharing_a_verbose_name_keep_their_formats(
    app_context: None,
) -> None:
    # A report re-reads the serialized CSV, whose headers are verbose labels;
    # table() resolves formats from the query's own column names, so two
    # metrics labelled "Total" are each formatted with their own config.
    import csv as csv_module

    from superset.charts.client_processing import apply_client_processing

    form_data = {
        "viz_type": "table",
        "metrics": ["revenue", "share"],
        "column_config": {
            "revenue": {"d3NumberFormat": ",.2f"},
            "share": {"d3NumberFormat": ".1%"},
        },
    }
    processor = _make_processor(
        ChartDataResultFormat.CSV,
        form_data,
        {"verbose_map": {"revenue": "Total", "share": "Total"}},
        result_type=ChartDataResultType.POST_PROCESSED,
    )
    df = pd.DataFrame({"revenue": [1234.5], "share": [0.125]})

    raw = processor.get_data(df, [GenericDataType.NUMERIC, GenericDataType.NUMERIC])
    result = {
        "queries": [
            {
                "result_format": ChartDataResultFormat.CSV,
                "data": raw,
                "colnames": ["revenue", "share"],
            }
        ]
    }
    data = apply_client_processing(result, form_data, None)["queries"][0]["data"]

    rows = list(csv_module.reader(io.StringIO(data)))
    assert rows[1] == ["1,234.50", "12.5%"]


@with_feature_flags(EXPORT_FORMATTED_NUMBERS=True)
def test_csv_float_format_applies_to_unconfigured_columns(
    app_context: None, mocker
) -> None:
    # With ``CSV_EXPORT["float_format"]`` set, an unconfigured column is left to
    # ``to_csv``, which applies it exactly as with the flag off.
    from flask import current_app

    mocker.patch.dict(current_app.config["CSV_EXPORT"], {"float_format": "%.2f"})
    processor = _make_processor(ChartDataResultFormat.CSV, {})
    df = pd.DataFrame({"amount": [19.7999992, 1e-07]})

    result = processor.get_data(df, [GenericDataType.NUMERIC])

    cells = pd.read_csv(io.StringIO(_csv_text(result)), dtype=str)
    assert cells["amount"].tolist() == ["19.80", "0.00"]


@with_feature_flags(EXPORT_FORMATTED_NUMBERS=True)
def test_unconfigured_numeric_column_matches_between_download_and_report(
    app_context: None,
) -> None:
    # A non-metric numeric column takes the fixed-point fallback on both routes,
    # not ``1e-07`` from a report and ``0.0000001`` from a download.
    from superset.charts.client_processing import apply_client_processing

    form_data = {"viz_type": "table", "metrics": ["amount"]}
    df = pd.DataFrame({"amount": [5.0], "ratio": [1e-07]})
    coltypes = [GenericDataType.NUMERIC, GenericDataType.NUMERIC]

    download = _make_processor(ChartDataResultFormat.CSV, form_data).get_data(
        df.copy(), coltypes
    )
    report_raw = _make_processor(
        ChartDataResultFormat.CSV,
        form_data,
        result_type=ChartDataResultType.POST_PROCESSED,
    ).get_data(df.copy(), coltypes)
    report = apply_client_processing(
        {
            "queries": [
                {
                    "result_format": ChartDataResultFormat.CSV,
                    "data": report_raw,
                    "colnames": ["amount", "ratio"],
                }
            ]
        },
        form_data,
        None,
    )["queries"][0]["data"]

    download_cells = pd.read_csv(io.StringIO(_csv_text(download)), dtype=str)
    report_cells = pd.read_csv(io.StringIO(report), dtype=str)
    assert download_cells["ratio"].tolist() == ["0.0000001"]
    assert report_cells["ratio"].tolist() == ["0.0000001"]


@pytest.mark.parametrize(
    ("currency", "expected"),
    [("XOF", "-1,234.50 F CFA"), ("XCG", "-1,234.50 Cg.")],
)
@with_feature_flags(EXPORT_FORMATTED_NUMBERS=True)
def test_suffix_currency_with_space_or_dot_is_not_formula_quoted(
    app_context: None, currency: str, expected: str
) -> None:
    processor = _make_processor(
        ChartDataResultFormat.CSV,
        {
            "column_config": {
                "amount": {
                    "d3NumberFormat": ",.2f",
                    "currencyFormat": {"symbol": currency, "symbolPosition": "suffix"},
                }
            }
        },
    )
    df = pd.DataFrame({"amount": [-1234.5]})

    result = processor.get_data(df, [GenericDataType.NUMERIC])

    cells = pd.read_csv(io.StringIO(_csv_text(result)), dtype=str)
    assert cells["amount"].tolist() == [expected]


def _report_data(
    result_format: ChartDataResultFormat,
    form_data: dict[str, Any],
    df: pd.DataFrame,
    coltypes: list[GenericDataType],
    detected_currency: str | None = None,
) -> Any:
    # A report fetches a POST_PROCESSED export and hands it, with the query's
    # own column names and detected currency, to ``apply_client_processing``.
    from superset.charts.client_processing import apply_client_processing

    columns = [str(column) for column in df.columns]
    raw = _make_processor(
        result_format, form_data, result_type=ChartDataResultType.POST_PROCESSED
    ).get_data(df, coltypes)
    query = {
        "result_format": result_format,
        "data": raw,
        "colnames": columns,
        "detected_currency": detected_currency,
    }
    return apply_client_processing({"queries": [query]}, form_data, None)["queries"][0][
        "data"
    ]


@with_feature_flags(EXPORT_FORMATTED_NUMBERS=True)
def test_auto_currency_without_currency_column_matches_report(
    app_context: None,
) -> None:
    # The currency-code column is not selected, so the frame cannot tell the
    # currency; the one the query detected is used on both routes.
    form_data = {
        "viz_type": "table",
        "metrics": ["amount"],
        "column_config": {
            "amount": {
                "d3NumberFormat": ",.2f",
                "currencyFormat": {"symbol": "AUTO", "symbolPosition": "prefix"},
            }
        },
    }
    coltypes = [GenericDataType.NUMERIC]

    download = _make_processor(ChartDataResultFormat.CSV, form_data).get_data(
        pd.DataFrame({"amount": [1234.5]}), coltypes, "USD"
    )
    report = _report_data(
        ChartDataResultFormat.CSV,
        form_data,
        pd.DataFrame({"amount": [1234.5]}),
        coltypes,
        detected_currency="USD",
    )

    download_cells = pd.read_csv(io.StringIO(_csv_text(download)), dtype=str)
    report_cells = pd.read_csv(io.StringIO(report), dtype=str)
    assert download_cells["amount"].tolist() == report_cells["amount"].tolist()
    assert "$" in download_cells["amount"][0]
    assert "1,234.50" in download_cells["amount"][0]


@with_feature_flags(EXPORT_FORMATTED_NUMBERS=True)
def test_xlsx_report_keeps_unconfigured_table_metric_numeric(
    app_context: None,
) -> None:
    form_data = {"viz_type": "table", "metrics": ["amount"]}

    report = _report_data(
        ChartDataResultFormat.XLSX,
        form_data,
        pd.DataFrame({"amount": [1234567.5]}),
        [GenericDataType.NUMERIC],
    )

    assert _read_xlsx_raw_cell(report, row=2, col=1) == (1234567.5, "n")


@with_feature_flags(EXPORT_FORMATTED_NUMBERS=True)
def test_float_format_report_matches_download(app_context: None, mocker) -> None:
    # With ``float_format`` set, an unconfigured metric is left to ``to_csv`` on
    # both routes, and a configured column is formatted from the exact value
    # rather than one the intermediate CSV already rounded.
    from flask import current_app

    mocker.patch.dict(current_app.config["CSV_EXPORT"], {"float_format": "%.2f"})
    form_data = {
        "viz_type": "table",
        "metrics": ["amount"],
        "column_config": {"ratio": {"d3NumberFormat": ",.4f"}},
    }
    coltypes = [GenericDataType.NUMERIC, GenericDataType.NUMERIC]

    def frame() -> pd.DataFrame:
        return pd.DataFrame({"amount": [1234567.5], "ratio": [1.23456]})

    download = _make_processor(ChartDataResultFormat.CSV, form_data).get_data(
        frame(), coltypes
    )
    report = _report_data(ChartDataResultFormat.CSV, form_data, frame(), coltypes)

    download_cells = pd.read_csv(io.StringIO(_csv_text(download)), dtype=str)
    report_cells = pd.read_csv(io.StringIO(report), dtype=str)
    assert download_cells.iloc[0].tolist() == ["1234567.50", "1.2346"]
    assert report_cells.iloc[0].tolist() == ["1234567.50", "1.2346"]


@with_feature_flags(EXPORT_FORMATTED_NUMBERS=True)
def test_report_fallback_negative_with_comma_decimal_is_not_formula_quoted(
    app_context: None, mocker
) -> None:
    from flask import current_app

    mocker.patch.dict(current_app.config["CSV_EXPORT"], {"sep": ";", "decimal": ","})
    form_data = {"viz_type": "table", "metrics": ["amount"]}
    coltypes = [GenericDataType.NUMERIC, GenericDataType.NUMERIC]

    def frame() -> pd.DataFrame:
        return pd.DataFrame({"amount": [5.0], "ratio": [-19.75]})

    download = _make_processor(ChartDataResultFormat.CSV, form_data).get_data(
        frame(), coltypes
    )
    report = _report_data(ChartDataResultFormat.CSV, form_data, frame(), coltypes)

    download_cells = pd.read_csv(io.StringIO(_csv_text(download)), sep=";", dtype=str)
    report_cells = pd.read_csv(io.StringIO(report), sep=";", dtype=str)
    assert download_cells["ratio"].tolist() == ["-19,75"]
    assert report_cells["ratio"].tolist() == ["-19,75"]


@with_feature_flags(EXPORT_FORMATTED_NUMBERS=True)
def test_metric_without_format_does_not_borrow_its_label_siblings(
    app_context: None,
) -> None:
    # Only revenue has a saved format; share shares its verbose label but must
    # not take revenue's ``,.2f`` (0.13) through that label.
    processor = _make_processor(
        ChartDataResultFormat.CSV,
        {},
        datasource_data={
            "verbose_map": {"revenue": "Total", "share": "Total"},
            "column_formats": {"revenue": ",.2f"},
        },
    )
    df = pd.DataFrame({"revenue": [1234.5], "share": [0.125]})

    result = processor.get_data(df, [GenericDataType.NUMERIC, GenericDataType.NUMERIC])

    assert _csv_text(result).splitlines()[1] == '"1,234.50",0.125'


@with_feature_flags(EXPORT_FORMATTED_NUMBERS=True)
def test_xlsx_report_keeps_unconfigured_pivot_metric_numeric(
    app_context: None,
) -> None:
    # As for the Table chart, an unconfigured pivot metric stays a number in
    # XLSX rather than the text 1.23M, so Excel can still sum it.
    from openpyxl import load_workbook

    form_data = {
        "viz_type": "pivot_table_v2",
        "metrics": ["amount"],
        "groupbyRows": ["country"],
        "groupbyColumns": [],
    }

    report = _report_data(
        ChartDataResultFormat.XLSX,
        form_data,
        pd.DataFrame({"country": ["FR"], "amount": [1234567.5]}),
        [GenericDataType.STRING, GenericDataType.NUMERIC],
    )

    cells = [
        (cell.value, cell.data_type)
        for row in load_workbook(io.BytesIO(report)).active.iter_rows()
        for cell in row
    ]
    assert (1234567.5, "n") in cells
    assert not any(value == "1.23M" for value, _ in cells)


def test_json_table_report_keeps_formats_of_metrics_sharing_a_label(
    app_context: None,
) -> None:
    # With the flag off, a JSON report still formats the table. Two metrics
    # renamed to one verbose label each keep their own saved format.
    import warnings
    from types import SimpleNamespace

    from superset.charts.client_processing import apply_client_processing

    form_data = {"viz_type": "table", "metrics": ["revenue", "share"]}
    datasource = SimpleNamespace(
        data={
            "verbose_map": {"revenue": "Total", "share": "Total"},
            "column_formats": {"revenue": ",.2f", "share": ".1%"},
        },
        columns=[],
        metrics=[],
    )
    result = {
        "queries": [
            {
                "result_format": ChartDataResultFormat.JSON,
                "data": [{"revenue": 1234.5, "share": 0.125}],
                "colnames": ["revenue", "share"],
            }
        ]
    }

    with warnings.catch_warnings():
        # ``to_dict`` keeps only the last of two columns with one label.
        warnings.simplefilter("ignore", UserWarning)
        data = apply_client_processing(result, form_data, datasource)["queries"][0][
            "data"
        ]

    assert data["Total"][0] == "12.5%"
