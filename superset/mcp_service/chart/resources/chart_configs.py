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
Chart resources for valid ChartConfig examples and templates
"""

import logging

from superset.mcp_service.app import mcp
from superset.mcp_service.auth import mcp_auth_hook
from superset.mcp_service.chart.registry import get_registry

logger = logging.getLogger(__name__)


@mcp.resource("chart://configs")
@mcp_auth_hook
def get_chart_configs_resource() -> str:
    """
    Provide valid ChartConfig examples that match the exact schema.

    This resource gives LLMs access to:
    - Valid ChartConfig examples for XYChartConfig and TableChartConfig
    - Working configurations that pass schema validation
    - Examples with proper ColumnRef, FilterConfig, AxisConfig, and LegendConfig
    - Best practices for each chart type configuration
    - Guidance on when to use each enabled chart type and how to read it
    """

    # XY chart examples covering all chart kinds and features
    xy_chart_configs = {
        "line_chart": {
            "description": "Line chart with daily time grain",
            "config": {
                "chart_type": "xy",
                "kind": "line",
                "x": {"name": "order_date", "label": "Date"},
                "y": [
                    {
                        "name": "revenue",
                        "aggregate": "SUM",
                        "label": "Daily Revenue",
                    }
                ],
                "time_grain": "P1D",
            },
            "use_cases": ["Time series trends", "Growth tracking"],
        },
        "bar_chart": {
            "description": "Bar chart for category comparison with axis formatting",
            "config": {
                "chart_type": "xy",
                "kind": "bar",
                "x": {"name": "category", "label": "Category"},
                "y": [{"name": "sales", "aggregate": "SUM", "label": "Total Sales"}],
                "x_axis": {"title": "Product Categories"},
                "y_axis": {"title": "Revenue", "format": ",.0f"},
            },
            "use_cases": ["Category comparison", "Rankings"],
        },
        "stacked_bar": {
            "description": "Stacked bar chart with group_by dimension",
            "config": {
                "chart_type": "xy",
                "kind": "bar",
                "x": {"name": "quarter", "label": "Quarter"},
                "y": [
                    {"name": "revenue", "aggregate": "SUM", "label": "Revenue"},
                ],
                "group_by": [{"name": "region", "label": "Region"}],
                "stacked": True,
                "legend": {"show": True, "position": "right"},
            },
            "use_cases": ["Composition analysis", "Regional breakdown"],
        },
        "multi_metric_line": {
            "description": "Multi-metric line chart with filters and monthly grain",
            "config": {
                "chart_type": "xy",
                "kind": "line",
                "x": {"name": "order_date", "label": "Date"},
                "y": [
                    {"name": "revenue", "aggregate": "SUM", "label": "Revenue"},
                    {
                        "name": "customer_id",
                        "aggregate": "COUNT_DISTINCT",
                        "label": "Unique Customers",
                    },
                ],
                "time_grain": "P1M",
                "legend": {"show": True, "position": "top"},
                "filters": [{"column": "status", "op": "=", "value": "active"}],
            },
            "use_cases": ["KPI tracking", "Multi-dimensional analysis"],
        },
        "scatter_plot": {
            "description": "Scatter plot for correlation analysis",
            "config": {
                "chart_type": "xy",
                "kind": "scatter",
                "x": {
                    "name": "ad_spend",
                    "aggregate": "AVG",
                    "label": "Avg Ad Spend",
                },
                "y": [
                    {
                        "name": "conversion_rate",
                        "aggregate": "AVG",
                        "label": "Avg Conversion Rate",
                    }
                ],
                "group_by": [{"name": "campaign_type", "label": "Campaign"}],
                "x_axis": {"format": ",.0f"},
                "y_axis": {"format": ".2%"},
            },
            "use_cases": ["Correlation analysis", "Outlier detection"],
        },
        "horizontal_bar": {
            "description": "Horizontal bar chart for categories with long names",
            "config": {
                "chart_type": "xy",
                "kind": "bar",
                "orientation": "horizontal",
                "x": {"name": "department", "label": "Department"},
                "y": [
                    {
                        "name": "headcount",
                        "aggregate": "SUM",
                        "label": "Headcount",
                    }
                ],
                "y_axis": {"title": "Department"},
                "x_axis": {"title": "Number of Employees"},
            },
            "use_cases": [
                "Long category labels",
                "Rankings and leaderboards",
                "Survey results",
            ],
        },
        "stacked_area": {
            "description": "Stacked area chart for volume composition over time",
            "config": {
                "chart_type": "xy",
                "kind": "area",
                "x": {"name": "order_date", "label": "Date"},
                "y": [{"name": "signups", "aggregate": "SUM", "label": "Signups"}],
                "group_by": [{"name": "channel", "label": "Channel"}],
                "stacked": True,
                "time_grain": "P1W",
            },
            "use_cases": ["Volume trends", "Channel attribution"],
        },
    }

    # Bullet chart examples
    bullet_chart_configs = {
        "attainment_against_targets": {
            "description": (
                "Revenue attainment against qualitative thresholds and a plan marker"
            ),
            "config": {
                "chart_type": "bullet",
                "metric": {
                    "name": "revenue",
                    "aggregate": "SUM",
                    "label": "Revenue",
                },
                "ranges": [100000, 250000, 500000],
                "range_labels": ["Minimum", "Target", "Stretch"],
                "markers": [300000],
                "marker_labels": ["Plan"],
                "show_labels": True,
                "y_axis_format": ",.0f",
            },
            "use_cases": ["Goal attainment", "KPI target comparison"],
        },
        "regional_attainment": {
            "description": "One bullet row per region using a saved metric",
            "config": {
                "chart_type": "bullet",
                "metric": {"name": "attainment", "saved_metric": True},
                "dimensions": [{"name": "region"}],
                "marker_lines": [1],
                "marker_line_labels": ["Goal"],
                "show_legend": True,
                "y_axis_format": ".0%",
                "row_limit": 100,
            },
            "use_cases": ["Regional scorecards", "Progress by team"],
        },
    }

    # Table chart examples
    table_chart_configs = {
        "basic_table": {
            "description": "Standard table with dimensions and aggregated metrics",
            "config": {
                "chart_type": "table",
                "columns": [
                    {"name": "customer_name", "label": "Customer"},
                    {"name": "orders", "aggregate": "COUNT", "label": "Total Orders"},
                    {"name": "revenue", "aggregate": "SUM", "label": "Total Revenue"},
                ],
                "sort_by": ["Total Revenue"],
            },
            "use_cases": ["Detail views", "Customer lists"],
        },
        "aggregated_table": {
            "description": "Table with multiple aggregations and filters",
            "config": {
                "chart_type": "table",
                "columns": [
                    {"name": "region", "label": "Sales Region"},
                    {
                        "name": "sales_amount",
                        "aggregate": "SUM",
                        "label": "Total Sales",
                    },
                    {
                        "name": "sales_amount",
                        "aggregate": "AVG",
                        "label": "Average Sale",
                    },
                    {
                        "name": "customer_id",
                        "aggregate": "COUNT_DISTINCT",
                        "label": "Unique Customers",
                    },
                ],
                "filters": [
                    {"column": "status", "op": "!=", "value": "cancelled"},
                ],
                "sort_by": ["Total Sales"],
            },
            "use_cases": ["Summary reports", "Regional analysis"],
        },
        "ag_grid_table": {
            "description": "Interactive AG Grid table with advanced features",
            "config": {
                "chart_type": "table",
                "viz_type": "ag-grid-table",
                "columns": [
                    {"name": "product_name", "label": "Product"},
                    {"name": "category", "label": "Category"},
                    {"name": "quantity", "aggregate": "SUM", "label": "Qty Sold"},
                    {"name": "revenue", "aggregate": "SUM", "label": "Revenue"},
                ],
            },
            "use_cases": [
                "Interactive exploration",
                "Large datasets with client-side sorting/filtering",
            ],
        },
    }

    sunburst_chart_configs = {
        "hierarchical_revenue": {
            "description": "Nested revenue from region to country to product",
            "config": {
                "chart_type": "sunburst",
                "hierarchy": [
                    {"name": "region"},
                    {"name": "country"},
                    {"name": "product"},
                ],
                "metric": {
                    "name": "revenue",
                    "aggregate": "SUM",
                    "label": "Revenue",
                },
                "show_labels": True,
                "show_labels_threshold": 3,
                "sort_by_metric": True,
            },
            "use_cases": [
                "Hierarchical part-to-whole analysis",
                "Drilling from broad categories to nested contributors",
            ],
        },
        "ratio_colored_hierarchy": {
            "description": (
                "Arc size from a primary metric and sequential color from a "
                "secondary-to-primary ratio"
            ),
            "config": {
                "chart_type": "sunburst",
                "hierarchy": [{"name": "division"}, {"name": "product_line"}],
                "metric": {"name": "sales", "aggregate": "SUM"},
                "secondary_metric": {"name": "profit", "aggregate": "SUM"},
                "linear_color_scheme": "superset_seq_1",
                "number_format": ",.0f",
                "show_total": True,
            },
            "use_cases": [
                "Comparing magnitude and performance in one hierarchy",
                "Finding high-volume branches with weak secondary ratios",
            ],
        },
    }

    gantt_chart_configs = {
        "project_schedule": {
            "description": "Task intervals grouped by owner",
            "config": {
                "chart_type": "gantt",
                "start_time": {"name": "start_time"},
                "end_time": {"name": "end_time"},
                "category": {"name": "task_name"},
                "series": {"name": "owner"},
                "tooltip_columns": [{"name": "project"}],
                "order_by": [{"column": "start_time", "ascending": True}],
                "subcategories": True,
            },
            "use_cases": ["Project schedules", "Task and phase timelines"],
        },
    }

    interactive_pivot_configs = {}
    if get_registry().get("interactive_pivot") is not None:
        interactive_pivot_configs["ag_grid_interactive_pivot"] = {
            "description": (
                "AG Grid pivot with explicit side-panel groups and a "
                "year-over-year comparison"
            ),
            "config": {
                "chart_type": "interactive_pivot",
                "rows": [{"name": "region"}, {"name": "country"}],
                "columns": [{"name": "order_date"}],
                "metrics": [
                    {"name": "revenue", "aggregate": "SUM", "label": "Revenue"},
                    {"name": "margin", "aggregate": "AVG", "label": "Margin"},
                ],
                "temporal_column": "order_date",
                "time_grain": "P1M",
                "comparison_period": "1 year ago",
                "comparison_type": "percentage",
                "show_row_totals": True,
                "show_column_totals": True,
                "show_column_subtotals": True,
            },
            "use_cases": [
                "Spreadsheet-style multidimensional analysis",
                "Interactive regrouping and pivoting",
                "Period-over-period comparison",
            ],
        }

    gauge_configs = {
        "attainment_gauge": {
            "description": "Gauge with a target range and formatted value",
            "config": {
                "chart_type": "gauge",
                "metric": {"name": "attainment", "aggregate": "AVG"},
                "min_val": 0,
                "max_val": 100,
                "number_format": ".1f",
                "value_formatter": "{value}%",
                "intervals": "50,80,100",
                "interval_color_indices": "6,7,3",
            },
            "use_cases": ["Target attainment", "SLA health", "Progress tracking"],
        }
    }

    # Best practices
    best_practices = {
        "xy_charts": [
            "Use time_grain for temporal x-axis columns (P1D, P1W, P1M, P1Y)",
            "Limit Y-axis metrics to 3-5 maximum for readability",
            "Use group_by to split data into series for comparison",
            "Use stacked=true for bar/area charts showing composition",
            (
                "Use readable axis formats (,.0f for numbers, .2% for pct). "
                "Use currency formatting only when user instructions or source "
                "metadata establish the currency."
            ),
            "Use orientation='horizontal' for bar charts with long category names",
        ],
        "table_charts": [
            "Include only essential columns to avoid clutter",
            "Use meaningful labels different from raw column names",
            "Apply sort_by to highlight important data",
            "Use ag-grid-table viz_type for large interactive datasets",
        ],
        "bullet_charts": [
            "Use one numeric metric; COUNT/COUNT_DISTINCT work for text columns",
            "Use dimensions only when separate bullet rows are meaningful",
            "Keep range/marker labels aligned one-for-one with their values",
            "Use marker_lines for hard targets and markers for point comparisons",
        ],
        "interactive_pivots": [
            "Use rows for AG Grid row groups and columns for pivot labels",
            "Metric aggregates also seed AG Grid's group aggregation model",
            "Pair comparison_period with comparison_type for time comparison",
            "This type appears only when the host enables its visualization plugin",
        ],
        "gantt_charts": [
            "Use temporal dataset columns for both start_time and end_time",
            "Use category for the task/status row and series for color grouping",
            "Set subcategories=true only when series is configured",
            "Use tooltip_columns for dimensions and tooltip_metrics for aggregates",
        ],
        "gauge_charts": [
            "Use the public chart_type='gauge'; gauge_chart is the native viz_type",
            "Use an aggregate, saved metric, or SQL metric that returns finite numbers",
            "Set min_val/max_val and aligned intervals for a stable shared scale",
        ],
        "sunburst_charts": [
            "Order hierarchy from broad/root categories to narrow/leaf categories",
            "Use unique physical columns for every hierarchy level",
            "Use secondary_metric when its ratio to the primary metric should drive "
            "a sequential color scale; omit it for categorical colors",
            "Keep row_limit and hierarchy cardinality bounded for readable rings",
            "Use show_labels_threshold to suppress labels on very small arcs",
        ],
        "general": [
            "Always verify column names with get_dataset_info before charting",
            "Set temporal_column when dashboard time filters should use a column "
            "other than the dataset's main temporal column",
            "Use generate_explore_link for preview, generate_chart for saving",
            "Each column label must be unique across the entire configuration",
            "Use column names exactly as get_dataset_info returns them; spaces, "
            "parentheses and most punctuation are allowed (up to 255 characters), "
            "but names containing ; | & $ ` -- /* or SQL keywords such as DROP, "
            "DELETE or UPDATE are rejected",
        ],
    }

    resource_data = {
        "xy_chart_configs": xy_chart_configs,
        "bullet_chart_configs": bullet_chart_configs,
        "table_chart_configs": table_chart_configs,
        "sunburst_chart_configs": sunburst_chart_configs,
        "interactive_pivot_configs": interactive_pivot_configs,
        "gantt_chart_configs": gantt_chart_configs,
        "gauge_configs": gauge_configs,
        "geographic_configs": {
            "regional_choropleth": {
                "chart_type": "country_map",
                "country": "usa",
                "region_format": "abbreviation",
                "entity": {"name": "state"},
                "metric": {"name": "sales", "aggregate": "SUM"},
            },
            "country_choropleth": {
                "chart_type": "world_map",
                "country_format": "cca2",
                "entity": {"name": "country"},
                "metric": {"name": "sales", "aggregate": "SUM"},
            },
            "geographic_points": {
                "chart_type": "deck_scatter",
                "latitude": {"name": "latitude"},
                "longitude": {"name": "longitude"},
            },
        },
        "best_practices": best_practices,
        "chart_type_guidance": {
            chart_type: plugin.guidance.details()
            for chart_type in get_registry().all_types()
            if (plugin := get_registry().get(chart_type)) and plugin.guidance
        },
        "usage_notes": [
            "All examples are valid ChartConfig objects that pass validation",
            "Modify column names and labels to match your actual dataset",
            "Use get_dataset_info to verify column names before charting",
            "For complete schema details, see the generate_chart tool parameters",
        ],
    }

    from superset.utils import json

    return json.dumps(resource_data, indent=2)
