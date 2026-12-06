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

from superset.commands.dashboard.importers.v1.utils import build_uuid_to_id_map


def test_build_uuid_to_id_map_skips_chart_missing_chart_id() -> None:
    position = {
        "CHART-1": {
            "type": "CHART",
            "meta": {"uuid": "uuid-1", "chartId": 1},
        },
        "CHART-2": {
            "type": "CHART",
            "meta": {"uuid": "uuid-2"},
        },
        "ROOT": {
            "type": "ROOT",
            "meta": {},
        },
    }

    assert build_uuid_to_id_map(position) == {"uuid-1": 1}
