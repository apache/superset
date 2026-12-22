<!--
Licensed to the Apache Software Foundation (ASF) under one
or more contributor license agreements.  See the NOTICE file
distributed with this work for additional information
regarding copyright ownership.  The ASF licenses this file
to you under the Apache License, Version 2.0 (the
"License"); you may not use this file except in compliance
with the License.  You may obtain a copy of the License at

  http://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing,
software distributed under the License is distributed on an
"AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
KIND, either express or implied.  See the License for the
specific language governing permissions and limitations
under the License.
-->

# MCP responses after a chart or dashboard write

A write can commit before its MCP tool builds the response. Serializing
relationships on the original ORM instance can then trigger a lazy load on a
detached instance or an invalid session.

Re-fetch the saved object with the relationships the response needs. If the
lookup raises a SQLAlchemy error, attempt rollback and build a minimal response
from scalar fields and information the operation already has. The caller can
identify the saved object even when its relationships are unavailable. Reporting
a write failure here could prompt a client to repeat a committed operation.

The [eager-loading fix](https://github.com/apache/superset/pull/38767) and the
[re-fetch fallback](https://github.com/apache/superset/pull/38859) address the
two failure modes. The [dashboard generation and attachment tests](../../tests/unit_tests/mcp_service/dashboard/tool/test_dashboard_generation.py)
check rollback and the partial response after a DAO error. The
[dashboard copy test](../../tests/unit_tests/mcp_service/dashboard/tool/test_duplicate_dashboard.py)
also checks that the fallback leaves the copied dashboard's chart relationship untouched.
