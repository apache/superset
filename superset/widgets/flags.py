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
"""Whether the saved-widget layer is on."""

from __future__ import annotations

from superset import extensions


def widgets_enabled() -> bool:
    """
    Whether the widget APIs and MCP tools are on: ``WIDGETS``, or ``CANVAS``,
    which places saved widgets and so turns them on too.
    """
    # Looked up at call time rather than bound at import, so the manager the
    # MCP config guards patch in tests is the one asked here too.
    flags = extensions.feature_flag_manager
    return flags.is_feature_enabled("WIDGETS") or flags.is_feature_enabled("CANVAS")
