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
"""Shared Canvas print payloads, shaped like the frontend ``printing`` output."""

from __future__ import annotations

from typing import Any

MM_PX = 96 / 25.4
A4_WIDTH_PX = 210 * MM_PX
A4_HEIGHT_PX = 297 * MM_PX
MARGIN_PX = 10 * MM_PX


def valid_payload() -> dict[str, Any]:
    """A minimal valid A4 portrait request: grid root with one table."""
    return {
        "title": "Quarterly report",
        "snapshot": {
            "version": 1,
            "rootId": "root",
            "nodes": {
                "root": {"id": "root", "type": "grid", "children": ["table"]},
                "table": {
                    "id": "table",
                    "type": "ag-grid-table",
                    "props": {"dataBinding": {"datasetId": 1, "metrics": ["count"]}},
                },
            },
            "filters": [
                {
                    "sourceNodeId": "table",
                    "sourceType": "ag-grid-table",
                    "selection": ["CA"],
                    "resolved": {"column": "state", "operator": "IN", "value": ["CA"]},
                }
            ],
        },
        "layout": {
            "version": 1,
            "area": {
                "pageWidthPx": A4_WIDTH_PX,
                "pageHeightPx": A4_HEIGHT_PX,
                "marginsPx": {
                    "top": MARGIN_PX,
                    "right": MARGIN_PX,
                    "bottom": MARGIN_PX,
                    "left": MARGIN_PX,
                },
                "contentWidthPx": 718,
                "contentHeightPx": 1046,
            },
            "gapPx": 16,
            "rows": [
                {
                    "items": [
                        {
                            "nodeId": "table",
                            "type": "ag-grid-table",
                            "widthPx": 718,
                            "height": {"policy": "content"},
                        }
                    ]
                }
            ],
        },
    }
