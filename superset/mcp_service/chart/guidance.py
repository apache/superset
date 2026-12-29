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
Chart selection guidance: what a chart type answers, and when it misleads.

``get_chart_type_schema`` tells a client how to configure a chart type. This
module holds the other half: which question the type answers, what data it
needs, how Superset computes and draws the numbers, and which type to use
instead. Every plugin declares one ``ChartGuidance`` next to its other
class attributes, and the tools, prompt and resource all read it from there.

``tests/unit_tests/mcp_service/chart/test_chart_guidance.py`` fails when a chart
type is added without guidance, or without an entry with a reason in its skip
list.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import Any, Literal

from superset.mcp_service.chart import registry

ChartGoal = Literal[
    "comparison",
    "correlation",
    "custom_layout",
    "distribution",
    "flow",
    "geographic",
    "lookup",
    "part_to_whole",
    "schedule",
    "single_value",
    "target",
    "trend",
]


@dataclass(frozen=True)
class ChartGuidance:
    """How to decide whether a chart type fits a question and a dataset.

    Put config field names in backticks. The tests check them against the chart
    type's schema, so guidance cannot name a field that does not exist.
    """

    #: Analytical goals the chart serves, most typical first.
    goals: tuple[ChartGoal, ...]

    #: The question a reader can answer with the chart.
    question: str

    #: Required roles, measurement scales and workable cardinality.
    data: str

    #: How Superset computes and encodes the numbers, and how to read them.
    method: str

    #: Conditions under which the chart is wrong or misleading.
    avoid: str

    #: Better chart_type for a neighboring need, keyed by chart_type.
    alternatives: Mapping[str, str]

    def summary(self) -> dict[str, Any]:
        """Return the fields needed to choose a type, for listing all types."""
        return {
            "goals": list(self.goals),
            "question": self.question,
            "data": self.data,
            "avoid": self.avoid,
        }

    def details(self) -> dict[str, Any]:
        """Return every field as JSON-compatible data.

        Alternatives that are disabled in this deployment are left out, because
        a client that follows one gets ``DISABLED_CHART_TYPE``.
        """
        return {
            **asdict(self),
            "goals": list(self.goals),
            "alternatives": {
                chart_type: reason
                for chart_type, reason in self.alternatives.items()
                if registry.is_enabled(chart_type)
            },
        }


#: Steps for choosing a type from data, shared by the listing tool and prompt.
#: Describe charts in words, not by chart_type, which may be disabled.
SELECTION_STEPS: tuple[str, ...] = (
    "Write the question as one sentence and match it to a goal. A chart that "
    "answers no question is not worth adding.",
    "Read column types with get_dataset_info: temporal, categorical or numeric. "
    "Infer geographic columns from their names and values.",
    "Check facts the types do not show: how many distinct values each dimension "
    "has, and whether the metric can be negative. query_dataset with only columns "
    "lists distinct values up to its row_limit, and with saved metrics it returns "
    "counts and minimums. Use execute_sql for other aggregates if you have access.",
    "Decide whether the metric is additive. Sums and counts can be stacked or "
    "shown as parts of a whole. Averages, ratios, percentiles and distinct "
    "counts cannot.",
    "Drop every type whose 'avoid' text matches the data, then prefer position "
    "and length (bars, points) over angle, area and color (pie slices, treemap "
    "tiles, heatmap cells) when readers must compare values precisely.",
    "For a dashboard, give each question its own chart. Use a different type "
    "because the question differs, not for variety.",
)
