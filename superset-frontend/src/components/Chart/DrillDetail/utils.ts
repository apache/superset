/**
 * Licensed to the Apache Software Foundation (ASF) under one
 * or more contributor license agreements.  See the NOTICE file
 * distributed with this work for additional information
 * regarding copyright ownership.  The ASF licenses this file
 * to you under the Apache License, Version 2.0 (the
 * "License"); you may not use this file except in compliance
 * with the License.  You may obtain a copy of the License at
 *
 *   http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing,
 * software distributed under the License is distributed on an
 * "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
 * KIND, either express or implied.  See the License for the
 * specific language governing permissions and limitations
 * under the License.
 */
import { omit } from 'lodash-es';
import {
  ensureIsArray,
  ExtraFormData,
  QueryFormData,
  BinaryQueryObjectFilterClause,
  buildQueryObject,
} from '@superset-ui/core';

// The form data key of an MCP-generated chart's dashboard time filter column
// (superset/constants.py ``MCP_DASHBOARD_TIME_FILTER_SUBJECT``).
const MCP_DASHBOARD_TIME_FILTER_SUBJECT = '_mcp_dashboard_time_filter_subject';

/**
 * The dashboard time range and temporal cross-filters of a chart, which the
 * backend needs to apply the range to the chart's time columns, as the chart.
 */
function getTimeRangeContext(
  extraFormData?: ExtraFormData,
): Pick<ExtraFormData, 'time_range' | 'filters'> | undefined {
  if (!extraFormData?.time_range) {
    return undefined;
  }
  const filters = ensureIsArray(extraFormData.filters).filter(
    filter => filter.op === 'TEMPORAL_RANGE',
  );
  return {
    time_range: extraFormData.time_range,
    ...(filters.length > 0 && { filters }),
  };
}

export function getDrillPayload(
  queryFormData?: QueryFormData,
  drillFilters?: BinaryQueryObjectFilterClause[],
) {
  if (!queryFormData) {
    return undefined;
  }
  const queryObject = buildQueryObject(queryFormData);
  const extras = omit(queryObject.extras, 'having');
  const filters = [
    ...ensureIsArray(queryObject.filters),
    ...ensureIsArray(drillFilters).map(f => omit(f, 'formattedVal')),
  ];
  const declinedXAxis: unknown = queryFormData.x_axis_time_filter_declined;
  const mcpTimeFilterSubject: unknown =
    queryFormData[MCP_DASHBOARD_TIME_FILTER_SUBJECT];
  const timeRangeContext = getTimeRangeContext(queryFormData.extra_form_data);
  return {
    viz_type: queryFormData.viz_type,
    // The backend scopes the time range to the chart's time columns from these,
    // so the drill applies it as the chart does.
    ...(queryFormData.x_axis !== undefined && { x_axis: queryFormData.x_axis }),
    ...(typeof declinedXAxis === 'string' && {
      x_axis_time_filter_declined: declinedXAxis,
    }),
    // The column an MCP-generated chart binds its dashboard time filter to.
    ...(typeof mcpTimeFilterSubject === 'string' &&
      mcpTimeFilterSubject !== '' && {
        [MCP_DASHBOARD_TIME_FILTER_SUBJECT]: mcpTimeFilterSubject,
      }),
    ...(timeRangeContext && { extra_form_data: timeRangeContext }),
    granularity: queryObject.granularity,
    time_range: queryObject.time_range,
    filters,
    extras,
    url_params: queryObject.url_params,
  };
}
