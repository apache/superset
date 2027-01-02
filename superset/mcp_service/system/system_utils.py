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
System-level utility functions for MCP service.

This module contains helper functions used by system tools for calculating
instance metrics, dashboard breakdowns, database breakdowns, and activity summaries.
"""

import logging
from collections.abc import Callable
from typing import Any

from superset.mcp_service.system.schemas import (
    DashboardBreakdown,
    DatabaseBreakdown,
    FeatureAvailability,
    InstanceInfo,
    InstanceSummary,
    PopularContent,
    RecentActivity,
    ReplacedTool,
)

logger = logging.getLogger(__name__)


def calculate_dashboard_breakdown(
    base_counts: dict[str, int],
    time_metrics: dict[str, dict[str, int]],
    dao_classes: dict[str, Any],
) -> DashboardBreakdown:
    """Calculate detailed dashboard breakdown metrics."""
    try:
        from superset.daos.base import ColumnOperator, ColumnOperatorEnum

        dashboard_dao = dao_classes["dashboards"]

        # Published vs unpublished
        published_count = dashboard_dao.count(
            column_operators=[
                ColumnOperator(col="published", opr=ColumnOperatorEnum.eq, value=True)
            ]
        )
        unpublished_count = base_counts.get("total_dashboards", 0) - published_count

        # Certified dashboards
        certified_count = dashboard_dao.count(
            column_operators=[
                ColumnOperator(
                    col="certified_by", opr=ColumnOperatorEnum.is_not_null, value=None
                )
            ]
        )

        # Dashboards with/without charts
        dashboards_with_charts = dashboard_dao.count(
            column_operators=[
                ColumnOperator(
                    col="slices", opr=ColumnOperatorEnum.is_not_null, value=None
                )
            ]
        )
        dashboards_without_charts = max(
            0, base_counts.get("total_dashboards", 0) - dashboards_with_charts
        )

        return DashboardBreakdown(
            published=published_count,
            unpublished=unpublished_count,
            certified=certified_count,
            with_charts=dashboards_with_charts,
            without_charts=dashboards_without_charts,
        )
    except Exception:
        return DashboardBreakdown(
            published=0,
            unpublished=0,
            certified=0,
            with_charts=0,
            without_charts=0,
        )


def calculate_database_breakdown(
    base_counts: dict[str, int],
    time_metrics: dict[str, dict[str, int]],
    dao_classes: dict[str, Any],
) -> DatabaseBreakdown:
    """Calculate database type breakdown.

    The query goes through the DAO's base filter, so ``by_type`` covers the same
    databases as ``total_databases``.
    """
    try:
        from superset.extensions import db
        from superset.models.core import Database

        database_dao = dao_classes["databases"]
        db_types = database_dao._apply_base_filter(  # pylint: disable=protected-access
            db.session.query(Database.database_name, Database.sqlalchemy_uri)
        ).all()

        type_counts: dict[str, int] = {}
        for _name, uri in db_types:
            if uri:
                # Extract database type from SQLAlchemy URI
                db_type = uri.split("://")[0] if "://" in uri else "unknown"
                type_counts[db_type] = type_counts.get(db_type, 0) + 1
            else:
                type_counts["unknown"] = type_counts.get("unknown", 0) + 1

        return DatabaseBreakdown(by_type=type_counts)
    except Exception:
        return DatabaseBreakdown(by_type={})


def calculate_instance_summary(
    base_counts: dict[str, int],
    time_metrics: dict[str, dict[str, int]],
    dao_classes: dict[str, Any],
) -> InstanceSummary:
    """Calculate instance summary with computed metrics."""
    try:
        from flask_appbuilder.security.sqla.models import Role

        from superset.extensions import db
        from superset.models.dashboard import Dashboard
        from superset.models.slice import Slice

        # Add roles count (no DAO available)
        total_roles = db.session.query(Role).count()

        total_dashboards = base_counts.get("total_dashboards", 0)
        total_charts = base_counts.get("total_charts", 0)

        # Average over the charts placed on the dashboards in ``total_dashboards``
        dashboard_dao = dao_classes["dashboards"]
        placed_charts = dashboard_dao._apply_base_filter(  # pylint: disable=protected-access
            db.session.query(Dashboard.id, Slice.id).join(Dashboard.slices)
        ).count()
        avg_charts_per_dashboard = (
            (placed_charts / total_dashboards) if total_dashboards > 0 else 0
        )

        return InstanceSummary(
            total_dashboards=total_dashboards,
            total_charts=total_charts,
            total_datasets=base_counts.get("total_datasets", 0),
            total_databases=base_counts.get("total_databases", 0),
            total_users=base_counts.get("total_users", 0),
            total_roles=total_roles,
            total_tags=base_counts.get("total_tags", 0),
            avg_charts_per_dashboard=round(avg_charts_per_dashboard, 2),
        )
    except Exception:
        return InstanceSummary(
            total_dashboards=0,
            total_charts=0,
            total_datasets=0,
            total_databases=0,
            total_users=0,
            total_roles=0,
            total_tags=0,
            avg_charts_per_dashboard=0.0,
        )


def calculate_recent_activity(
    base_counts: dict[str, int],
    time_metrics: dict[str, dict[str, int]],
    dao_classes: dict[str, Any],
) -> RecentActivity:
    """Transform time metrics into RecentActivity format."""
    monthly = time_metrics.get("monthly", {})
    recent = time_metrics.get("recent", {})

    return RecentActivity(
        dashboards_created_last_30_days=monthly.get("dashboards_created", 0),
        charts_created_last_30_days=monthly.get("charts_created", 0),
        datasets_created_last_30_days=monthly.get("datasets_created", 0),
        dashboards_modified_last_7_days=recent.get("dashboards_modified", 0),
        charts_modified_last_7_days=recent.get("charts_modified", 0),
        datasets_modified_last_7_days=recent.get("datasets_modified", 0),
    )


def calculate_popular_content(
    base_counts: dict[str, int],
    time_metrics: dict[str, dict[str, int]],
    dao_classes: dict[str, Any],
) -> PopularContent:
    """Calculate popular content metrics (placeholder implementation)."""

    return PopularContent(
        top_tags=[],
        top_creators=[],
    )


def calculate_feature_availability(
    base_counts: dict[str, int],
    time_metrics: dict[str, dict[str, int]],
    dao_classes: dict[str, Any],
) -> FeatureAvailability:
    """Detect available features dynamically from menus.

    Queries the FAB security manager for menu items accessible to the
    current user.
    """
    accessible_menus: list[str] = []

    try:
        from superset import security_manager

        menu_names = security_manager.user_view_menu_names("menu_access")
        accessible_menus = sorted(menu_names)
    except Exception as exc:
        logger.debug("Could not retrieve accessible menus: %s", exc)

    return FeatureAvailability(
        accessible_menus=accessible_menus,
    )


def calculate_replaced_tools(
    base_counts: dict[str, int],
    time_metrics: dict[str, dict[str, int]],
    dao_classes: dict[str, Any],
) -> list[ReplacedTool] | None:
    """List the built-in tools that extensions have replaced.

    Returns None for users without access to the Extensions page, since the
    result names installed extensions.
    """
    from superset import security_manager
    from superset.core.mcp.core_mcp_injection import get_replaced_tools

    if not security_manager.can_access("can_read", "Extensions"):
        return None
    return [
        ReplacedTool(name=tool_name, extension_id=extension_id)
        for tool_name, extension_id in get_replaced_tools().items()
    ]


def redact_data_model_metadata(result: InstanceInfo) -> InstanceInfo:
    """Remove dataset/database counts and activity from instance overview."""
    data = result.model_copy(deep=True)
    data.instance_summary.total_datasets = 0
    data.instance_summary.total_databases = 0
    data.recent_activity.datasets_created_last_30_days = 0
    data.recent_activity.datasets_modified_last_7_days = 0
    data.database_breakdown.by_type = {}
    data.data_model_metadata_redacted = True
    return data


# Shared by the get_instance_info tool and the instance://metadata resource so a
# newly required InstanceInfo field only needs a calculator registered once.
INSTANCE_INFO_METRIC_CALCULATORS: dict[str, Callable[..., Any]] = {
    "instance_summary": calculate_instance_summary,
    "recent_activity": calculate_recent_activity,
    "dashboard_breakdown": calculate_dashboard_breakdown,
    "database_breakdown": calculate_database_breakdown,
    "popular_content": calculate_popular_content,
    "feature_availability": calculate_feature_availability,
    "replaced_tools": calculate_replaced_tools,
}

INSTANCE_INFO_TIME_WINDOWS: dict[str, int] = {
    "recent": 7,
    "monthly": 30,
    "quarterly": 90,
}
