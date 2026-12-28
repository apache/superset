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

"""Documentation contract for chart preview result evidence."""

from pathlib import Path

from superset.mcp_service.chart.schemas import ChartPreview


def test_preview_documentation_excludes_row_completeness() -> None:
    """Preview documentation must not promise evidence absent from its schema."""
    row_evidence = {"truncated", "row_limit", "total_rows"}
    assert row_evidence.isdisjoint(ChartPreview.model_fields)
    docs = (
        Path(__file__).resolve().parents[5]
        / "docs/admin_docs/configuration/mcp-server.mdx"
    ).read_text(encoding="utf-8")
    evidence_section = docs.split("### Result evidence in the other data tools", 1)[1]
    evidence_section = evidence_section.split("\n### ", 1)[0]
    normalized = " ".join(evidence_section.split())
    assert (
        "`get_chart_preview` does not report `truncated`, `row_limit` or `total_rows`."
        in normalized
    )
    assert (
        "Use `get_chart_data` to check whether a chart result is complete."
        in normalized
    )


def test_dashboard_strict_filter_documentation_is_per_chart() -> None:
    """The guide must distinguish chart refusal from dashboard-call refusal."""
    docs = (
        Path(__file__).resolve().parents[5]
        / "docs/admin_docs/configuration/mcp-server.mdx"
    ).read_text(encoding="utf-8")
    section = docs.split("### Result evidence in the other data tools", 1)[1]
    normalized = " ".join(section.split("\n### ", 1)[0].split())
    assert "`get_dashboard_data` applies it per chart:" in normalized
    assert '`error_type: "FilterNotApplied"` and no rows' in normalized
    assert "the other charts are still returned." in normalized
