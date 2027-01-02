---
title: Updating chart query contexts
description: Keep saved chart queries consistent when updating a datasource through the API.
---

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

# Updating chart query contexts

A saved chart's `query_context` describes the queries used to fetch its data.
When updating a chart through `PUT /api/v1/chart/<id>`, the context's datasource
must match the chart's datasource, including any datasource change in that request.

If you change the datasource without supplying `query_context`, Superset clears
the saved context. Send a matching context with the update, or re-save the chart
in Explore before using saved chart-data requests or reports. Sending the same
datasource again without a context preserves the saved context. An explicit
`query_context: null` clears it.

For updates that include `datasource_id`, `datasource_type`, or `query_context`,
a concurrent datasource change after validation causes HTTP 422 with
"Chart changed; reload before retrying." Reload the chart and rebuild the update
against its datasource before retrying.

When a save supplies `params`, `viz_type`, and `query_context`, Superset writes
those values together even if some match the values loaded before a concurrent
save. This keeps the supplied chart settings and saved query paired. An explicit
value takes precedence over a concurrent update; omitted settings are not copied
from the earlier chart snapshot.
