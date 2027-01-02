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

import io
from datetime import datetime
from typing import Any

import pandas as pd
import pytest
from openpyxl import load_workbook, Workbook

from superset.utils.excel_conditional import write_explore_xlsx
from superset.utils.excel_display import (
    apply_column_display,
    attach_datasource_formats,
    d3_number_to_excel,
    d3_time_to_excel,
    detected_currency_from_frame,
    ExcelColumnDisplay,
    metric_currency_formats,
    stamp_column_display,
    styles_from_pivot_form_data,
    styles_from_table_form_data,
)
from tests.conftest import with_config


def test_d3_number_to_excel_common_specifiers() -> None:
    """Common d3 number formats map to Excel numFmt, including currency wrappers."""
    assert d3_number_to_excel(",.2f") == "#,##0.00"
    assert d3_number_to_excel(".0%") == "0%"
    assert d3_number_to_excel(",.1%") == "#,##0.0%"
    assert d3_number_to_excel("d") == "0"
    assert d3_number_to_excel(".3s") is None
    assert d3_number_to_excel("SMART_NUMBER") is None
    assert d3_number_to_excel(".2n") is None
    assert d3_number_to_excel(".3r") is None
    assert (
        d3_number_to_excel(",.2f", {"symbol": "EUR", "symbolPosition": "prefix"})
        == '"€"#,##0.00'
    )
    assert (
        d3_number_to_excel(".2f", {"symbol": "USD", "symbolPosition": "suffix"})
        == '0.00"$"'
    )


@pytest.mark.parametrize(
    ("legacy_format", "excel_format"),
    [
        (",f", "#,##0"),
        ("f", "#,##0"),
        ("0f", "#,##0"),
        ("0%", "0%"),
        ("1%", "0%"),
        (",%", "#,##0%"),
        (",0", "#,##0.####"),
        (".", "0.####"),
    ],
)
def test_d3_number_to_excel_applies_legacy_shims(
    legacy_format: str, excel_format: str
) -> None:
    """Deprecated formats render as the replacement the chart uses."""
    assert d3_number_to_excel(legacy_format) == excel_format


def test_d3_number_to_excel_significant_digits_keep_full_value() -> None:
    """No type and ``g`` count significant digits, so they are not rounded."""
    euro = {"symbol": "EUR", "symbolPosition": "prefix"}
    assert d3_number_to_excel("~g") == "General"
    assert d3_number_to_excel("~G") == "General"
    assert d3_number_to_excel(".3") == "General"
    assert d3_number_to_excel("+~g") == "+General;-General"
    assert d3_number_to_excel("(~g") == "General;(General)"
    assert d3_number_to_excel("~g", euro) == '"€"General'
    # General has no thousands separator
    assert d3_number_to_excel("+,~g") == "+#,##0.00;-#,##0.00"
    assert d3_number_to_excel(",~g") == "#,##0.00"


def test_d3_number_to_excel_keeps_currency_on_both_signs() -> None:
    prefix = {"symbol": "EUR", "symbolPosition": "prefix"}
    suffix = {"symbol": "EUR", "symbolPosition": "suffix"}
    assert d3_number_to_excel("+,.2f", prefix) == '"€"+#,##0.00;"€"-#,##0.00'
    assert d3_number_to_excel("+,.2f", suffix) == '+#,##0.00"€";-#,##0.00"€"'
    assert d3_number_to_excel("(,.2f", prefix) == '"€"#,##0.00;"€"(#,##0.00)'


def test_d3_time_to_excel_common_patterns() -> None:
    """Common strftime patterns map to Excel date formats; unsupported stay None."""
    assert d3_time_to_excel("%Y-%m-%d") == "yyyy-mm-dd"
    assert d3_time_to_excel("%Y-%m-%d %H:%M:%S") == "yyyy-mm-dd hh:mm:ss"
    assert d3_time_to_excel("%d/%m/%Y") == "dd/mm/yyyy"
    assert d3_time_to_excel("%Q") is None


@pytest.mark.parametrize(
    ("d3_format", "excel_format"),
    [
        ("%d de %B de %Y", 'dd "de" mmmm "de" yyyy'),
        ("%B %d at %H:%M", 'mmmm dd "at" hh:mm'),
        ("%Y-%m-%dT%H:%M:%S", 'yyyy-mm-dd"T"hh:mm:ss'),
        ("%Hh%M", 'hh"h"mm'),
        ("%Y年%m月%d日", 'yyyy"年"mm"月"dd"日"'),
        ("%Y [%m]", 'yyyy "["mm"]"'),
        ('%d "%b"', 'dd \\"mmm\\"'),
        ("%d.%m.%Y, %I:%M %p", "dd.mm.yyyy, hh:mm AM/PM"),
    ],
)
def test_d3_time_to_excel_quotes_text(d3_format: str, excel_format: str) -> None:
    """Text in a date format is quoted, or Excel reads its letters as codes."""
    assert d3_time_to_excel(d3_format) == excel_format


def test_d3_time_to_excel_unsupported_directives() -> None:
    """A directive without an Excel code leaves the cell format alone."""
    assert d3_time_to_excel("%d %%") is None
    assert d3_time_to_excel("%Y%") is None
    assert d3_time_to_excel("week %W") is None


@pytest.mark.parametrize(
    "d3_format",
    [
        "local!%Y-%m-%d %H:%M:%S",
        "local!%d-%m-%Y %H:%M:%S",
        "local!%H:%M:%S",
        # The chart trims the format, so this one is in the viewer's time too
        " local!%H:%M",
    ],
)
def test_d3_time_to_excel_skips_viewer_local_formats(d3_format: str) -> None:
    """The viewer's time zone is unknown, so the cell keeps its default format."""
    assert d3_time_to_excel(d3_format) is None
    assert styles_from_table_form_data(
        ["when", "day"],
        {
            "column_config": {
                "when": {"d3TimeFormat": d3_format, "horizontalAlign": "right"},
                "day": {"d3TimeFormat": d3_format},
            }
        },
    ) == {"when": ExcelColumnDisplay(number_format=None, alignment="right")}


def test_styles_from_table_form_data_generated_config() -> None:
    """Table column_config yields formats and alignment only for listed headers."""
    styles = styles_from_table_form_data(
        ["revenue", "when"],
        {
            "column_config": {
                "revenue": {
                    "d3NumberFormat": ",.2f",
                    "horizontalAlign": "right",
                    "currencyFormat": {"symbol": "USD", "symbolPosition": "prefix"},
                },
                "when": {"d3TimeFormat": "%Y-%m-%d", "horizontalAlign": "center"},
                "ignored": {"d3NumberFormat": ".2f"},
            }
        },
    )
    assert styles["revenue"].number_format == '"$"#,##0.00'
    assert styles["revenue"].alignment == "right"
    assert styles["when"].number_format == "yyyy-mm-dd"
    assert "ignored" not in styles


def test_styles_from_table_form_data_uses_datasource_formats() -> None:
    """Dataset columnFormats/currencyFormats apply when column_config is empty."""
    styles = styles_from_table_form_data(
        ["revenue", "qty"],
        {
            "columnFormats": {"revenue": ",.2f"},
            "currencyFormats": {
                "revenue": {"symbol": "EUR", "symbolPosition": "prefix"}
            },
        },
    )
    assert styles["revenue"].number_format == '"€"#,##0.00'
    assert "qty" not in styles


def test_styles_from_table_form_data_column_config_overrides_dataset() -> None:
    """Explore column_config wins over datasource-level d3 formats."""
    styles = styles_from_table_form_data(
        ["revenue"],
        {
            "column_config": {"revenue": {"d3NumberFormat": ",.0f"}},
            "columnFormats": {"revenue": ",.2f"},
        },
    )
    assert styles["revenue"].number_format == "#,##0"


def test_styles_from_table_form_data_verbose_label_collides_with_raw_name() -> None:
    """A verbose label equal to another column's raw name keeps its own config."""
    styles = styles_from_table_form_data(
        ["count", "Order count"],
        {
            "column_config": {
                "sales": {"horizontalAlign": "right", "d3NumberFormat": ",.0f"},
                "count": {"horizontalAlign": "left", "d3NumberFormat": ",.2f"},
            }
        },
        verbose_map={"sales": "count", "count": "Order count"},
    )
    assert styles["count"].alignment == "right"
    assert styles["count"].number_format == "#,##0"
    assert styles["Order count"].alignment == "left"
    assert styles["Order count"].number_format == "#,##0.00"


def test_styles_from_table_form_data_verbose_dataset_format() -> None:
    """Formats keyed by the physical column still match a verbose header."""
    styles = styles_from_table_form_data(
        ["Revenue"],
        {"column_formats": {"sales": ",.1f"}},
        verbose_map={"sales": "Revenue"},
    )
    assert styles["Revenue"].number_format == "#,##0.0"


def test_attach_datasource_formats_fills_omitted_chart_maps() -> None:
    """Dataset maps are copied only when the chart payload left them empty."""
    merged = attach_datasource_formats(
        {"viz_type": "table"},
        {
            "column_formats": {"sales": ",.2f"},
            "currency_formats": {"sales": {"symbol": "USD"}},
        },
    )
    assert merged["columnFormats"] == {"sales": ",.2f"}
    assert merged["currencyFormats"] == {"sales": {"symbol": "USD"}}
    unchanged = attach_datasource_formats(
        {"columnFormats": {"sales": ".0f"}},
        {"column_formats": {"sales": ",.2f"}},
    )
    assert unchanged["columnFormats"] == {"sales": ".0f"}


def test_attach_datasource_formats_reads_metric_currencies() -> None:
    """A currency saved on a dataset metric reaches the Table styles."""
    merged = attach_datasource_formats(
        {"viz_type": "table"},
        {
            "column_formats": {"sales": ",.2f"},
            "metrics": [
                {"metric_name": "sales", "currency": {"symbol": "USD"}},
                {"metric_name": "orders", "currency": None},
                {"metric_name": "rate", "currency": {"symbolPosition": "prefix"}},
            ],
        },
    )
    assert merged["currencyFormats"] == {"sales": {"symbol": "USD"}}
    styles = styles_from_table_form_data(["sales", "orders", "rate"], merged)
    assert list(styles) == ["sales"]
    assert styles["sales"].number_format == '"$"#,##0.00'


def test_attach_datasource_formats_metric_currency_wins_over_map() -> None:
    """Metric currencies are added to a currency map and replace its entries."""
    merged = attach_datasource_formats(
        {"viz_type": "table"},
        {
            "currency_formats": {
                "sales": {"symbol": "EUR"},
                "refunds": {"symbol": "GBP"},
            },
            "metrics": [
                {"metric_name": "sales", "currency": {"symbol": "USD"}},
                {"metric_name": "tax", "currency": {"symbol": "USD"}},
            ],
        },
    )
    assert merged["currencyFormats"] == {
        "sales": {"symbol": "USD"},
        "refunds": {"symbol": "GBP"},
        "tax": {"symbol": "USD"},
    }


@pytest.mark.parametrize(
    "datasource_data",
    [
        {"metrics": ["sales"]},
        {"metrics": [{"currency": {"symbol": "USD"}}]},
        {"metrics": [{"metric_name": "sales", "currency": "USD"}]},
        {"currency_formats": ["sales"]},
        {"currency_formats": {"sales": "USD"}},
        {"currency_formats": {1: {"symbol": "USD"}}},
    ],
)
def test_metric_currency_formats_skips_malformed_entries(
    datasource_data: dict[str, Any],
) -> None:
    """A malformed metric or currency is left out instead of raising."""
    assert metric_currency_formats(datasource_data) == {}


def test_styles_from_table_form_data_percentage_metrics() -> None:
    """Percentage metrics default to ",.3%" and take no currency, like the chart."""
    styles = styles_from_table_form_data(
        ["sales", "%sales", "%SUM(qty)", "%cost", "%other"],
        {
            "percent_metrics": [
                "sales",
                {
                    "label": "SUM(qty)",
                    "expressionType": "SQL",
                    "sqlExpression": "SUM(qty)",
                },
                "cost",
            ],
            "column_config": {
                "%SUM(qty)": {"d3NumberFormat": ".1%"},
                "%cost": {
                    "currencyFormat": {"symbol": "USD", "symbolPosition": "prefix"}
                },
            },
        },
    )
    assert {header: style.number_format for header, style in styles.items()} == {
        "%sales": "#,##0.000%",
        "%SUM(qty)": "0.0%",
        "%cost": "#,##0.000%",
    }


@pytest.mark.parametrize(
    ("verbose_map", "expected"),
    [
        (
            {"points": "%sales", "%sales": "Revenue share"},
            {"%sales": '"$"#,##0.00', "Revenue share": "#,##0.000%"},
        ),
        (
            {"sales_share": "%sales"},
            {"points": '"$"#,##0.00', "%sales": "#,##0.000%"},
        ),
        ({"points": "%sales"}, {"%sales": '"$"#,##0.00'}),
    ],
)
def test_styles_from_table_form_data_renamed_percentage_metric(
    verbose_map: dict[str, str], expected: dict[str, str]
) -> None:
    """Labels that clash do not put the percentage format on a regular metric."""
    styles = styles_from_table_form_data(
        [verbose_map.get(column, column) for column in ("points", "%sales")],
        {
            "metrics": ["points"],
            "percent_metrics": ["sales"],
            "currencyFormats": {
                "points": {"symbol": "USD", "symbolPosition": "prefix"}
            },
        },
        verbose_map=verbose_map,
    )
    assert {header: style.number_format for header, style in styles.items()} == expected


def test_styles_from_pivot_form_data_matches_flattened_metric() -> None:
    """Per-metric columnFormats win over valueFormat on flattened pivot headers."""
    styles = styles_from_pivot_form_data(
        ["2024 SUM(num)", "state"],
        {"valueFormat": ".1%", "columnFormats": {"SUM(num)": ",.0f"}},
    )
    assert styles["2024 SUM(num)"].number_format == "#,##0"


def test_styles_from_pivot_form_data_prefers_longer_metric() -> None:
    """A shorter metric does not take the format of a longer name that contains it."""
    styles = styles_from_pivot_form_data(
        ["SUM(num)", "num"],
        {"columnFormats": {"num": ".0f", "SUM(num)": ",.2f"}},
    )
    assert styles["SUM(num)"].number_format == "#,##0.00"
    assert styles["num"].number_format == "0"


def test_styles_from_table_form_data_resolves_auto_currency() -> None:
    """AUTO uses one detected currency code and stays plain when currencies mix."""
    styles = styles_from_table_form_data(
        ["revenue"],
        {
            "column_config": {
                "revenue": {
                    "d3NumberFormat": ",.2f",
                    "currencyFormat": {"symbol": "AUTO", "symbolPosition": "prefix"},
                }
            }
        },
        detected_currency="USD",
    )
    assert styles["revenue"].number_format == '"$"#,##0.00'
    plain = styles_from_table_form_data(
        ["revenue"],
        {
            "column_config": {
                "revenue": {
                    "d3NumberFormat": ",.2f",
                    "currencyFormat": {"symbol": "AUTO"},
                }
            }
        },
    )
    assert plain["revenue"].number_format == "#,##0.00"


def test_detected_currency_uses_renamed_column_not_colliding_label() -> None:
    """A verbose label equal to the currency column's raw name is not that column."""
    frame = pd.DataFrame({"currency": ["not-a-code"], "Money": ["USD"]})
    code = detected_currency_from_frame(
        frame,
        {"currency_code_column": "currency"},
        verbose_map={"fx": "currency", "currency": "Money"},
    )
    assert code == "USD"


def test_apply_column_display_on_generated_workbook() -> None:
    """Number formats and horizontal alignment are stamped onto matching data cells."""
    workbook = Workbook()
    sheet = workbook.active
    sheet["A1"] = "revenue"
    sheet["B1"] = "label"
    sheet["A2"] = 1234.5
    sheet["B2"] = "west"
    raw = io.BytesIO()
    workbook.save(raw)

    styled = apply_column_display(
        raw.getvalue(),
        {
            "revenue": ExcelColumnDisplay(number_format="#,##0.00", alignment="right"),
            "label": ExcelColumnDisplay(alignment="left"),
        },
    )
    result = load_workbook(io.BytesIO(styled)).active
    assert result["A2"].number_format == "#,##0.00"
    assert result["A2"].alignment.horizontal == "right"
    assert result["B2"].alignment.horizontal == "left"
    assert result["B2"].value == "west"


def test_apply_column_display_formats_datetimes() -> None:
    """Datetime cells keep their value and receive the configured Excel date format."""
    workbook = Workbook()
    sheet = workbook.active
    sheet["A1"] = "ds"
    sheet["A2"] = datetime(2024, 1, 15, 8, 30)
    raw = io.BytesIO()
    workbook.save(raw)
    styled = apply_column_display(
        raw.getvalue(),
        {"ds": ExcelColumnDisplay(number_format="yyyy-mm-dd hh:mm:ss")},
    )
    cell = load_workbook(io.BytesIO(styled)).active["A2"]
    assert cell.number_format == "yyyy-mm-dd hh:mm:ss"
    assert cell.value == datetime(2024, 1, 15, 8, 30)


def test_d3_number_to_excel_keeps_dollar_without_currency() -> None:
    assert d3_number_to_excel("$,.2f") == '"$"#,##0.00'
    assert d3_number_to_excel("$,.2f", {"symbol": ""}) == '"$"#,##0.00'
    assert d3_number_to_excel("+$,.2f") == '+"$"#,##0.00;-"$"#,##0.00'
    assert d3_number_to_excel("($,.2f") == '"$"#,##0.00;("$"#,##0.00)'
    euro = {"symbol": "EUR", "symbolPosition": "prefix"}
    assert d3_number_to_excel("$,.2f", euro) == '"€"#,##0.00'


@with_config({"D3_FORMAT": {"currency": ["", " €"]}})
def test_d3_number_to_excel_dollar_follows_d3_format_config() -> None:
    assert d3_number_to_excel("$,.2f") == '#,##0.00" €"'


def test_d3_number_to_excel_drops_dollar_before_shim_with_currency() -> None:
    """The chart looks up the replacement without ``$`` when a currency is set."""
    assert d3_number_to_excel("$,0f", {"symbol": "EUR"}) == '"€"#,##0'


@pytest.mark.parametrize(
    "value,expected",
    [(1234, "#,##0"), (1234.00001, "#,##0"), (1234.5, "#,##0.####")],
)
def test_stamp_column_display_whole_numbers_have_no_bare_point(
    value: float, expected: str
) -> None:
    """Optional decimals are dropped when the value would show none."""
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["sales"])
    sheet.append([value])
    stamp_column_display(
        sheet, {"sales": ExcelColumnDisplay(number_format="#,##0.####")}
    )
    assert sheet["A2"].number_format == expected


def test_styles_from_pivot_form_data_unresolved_auto_currency_keeps_dollar() -> None:
    """An unresolved AUTO falls back to the plain formatter, so ``$`` stays."""
    form_data = {
        "valueFormat": "$,0f",
        "currencyFormat": {"symbol": "AUTO", "symbolPosition": "prefix"},
    }
    styles = styles_from_pivot_form_data(["SUM(revenue)"], form_data)
    assert styles["SUM(revenue)"].number_format == '"$"#,##0.0000'
    euro = styles_from_pivot_form_data(
        ["SUM(revenue)"], form_data, detected_currency="EUR"
    )
    assert euro["SUM(revenue)"].number_format == '"€"#,##0'


def test_styles_from_table_form_data_unresolved_auto_currency_drops_dollar() -> None:
    """Table strips ``$`` before the shim lookup even for an unresolved AUTO."""
    form_data = {
        "column_config": {
            "revenue": {
                "d3NumberFormat": "$,0f",
                "currencyFormat": {"symbol": "AUTO", "symbolPosition": "prefix"},
            }
        }
    }
    styles = styles_from_table_form_data(["revenue"], form_data)
    assert styles["revenue"].number_format == "#,##0"
    euro = styles_from_table_form_data(["revenue"], form_data, detected_currency="EUR")
    assert euro["revenue"].number_format == '"€"#,##0'


def test_write_explore_xlsx_whole_numbers_have_no_bare_point() -> None:
    """The default download path drops optional decimals for whole values too."""
    frame = pd.DataFrame({"sales": [1234, 1234.5]})
    payload = write_explore_xlsx(
        frame,
        {
            "viz_type": "table",
            "show_cell_bars": False,
            "conditional_formatting": [],
            "column_config": {"sales": {"d3NumberFormat": ",0"}},
        },
        include_index=False,
        number_format=None,
        export_kwargs={"index": False},
    )
    sheet = load_workbook(io.BytesIO(payload)).active
    assert sheet["A2"].number_format == "#,##0"
    assert sheet["A3"].number_format == "#,##0.####"


@pytest.mark.parametrize(
    ("export_columns", "expected_headers", "expected_rows"),
    [
        (["profit"], ["profit"], [[12], [13]]),
        (
            ["profit", "sales"],
            ["profit", "sales"],
            [[12, 1234], [13, 1234.5]],
        ),
    ],
)
def test_write_explore_xlsx_exported_columns_keep_their_values(
    export_columns: list[str],
    expected_headers: list[str],
    expected_rows: list[list[Any]],
) -> None:
    """A subset or reordered export must not restamp another column's values."""
    frame = pd.DataFrame({"sales": [1234, 1234.5], "profit": [12, 13]})
    payload = write_explore_xlsx(
        frame,
        {
            "viz_type": "table",
            "show_cell_bars": False,
            "conditional_formatting": [],
            "column_config": {"sales": {"d3NumberFormat": ",0"}},
        },
        include_index=False,
        number_format=None,
        export_kwargs={"index": False, "columns": export_columns},
    )
    sheet = load_workbook(io.BytesIO(payload)).active
    rows = [[cell.value for cell in row] for row in sheet.iter_rows()]
    assert rows[0] == expected_headers
    assert rows[1:] == expected_rows


def test_write_explore_xlsx_whole_numbers_keep_float_format_rounding() -> None:
    """Restamping a whole number keeps the rounding ``float_format`` applied."""
    payload = write_explore_xlsx(
        pd.DataFrame({"sales": [1.00001, 2.346]}),
        {
            "viz_type": "table",
            "show_cell_bars": False,
            "conditional_formatting": [],
            "column_config": {"sales": {"d3NumberFormat": ",0"}},
        },
        include_index=False,
        number_format=None,
        export_kwargs={"index": False, "float_format": "%.2f"},
    )
    sheet = load_workbook(io.BytesIO(payload)).active
    assert [sheet["A2"].value, sheet["A3"].value] == [1, 2.35]
