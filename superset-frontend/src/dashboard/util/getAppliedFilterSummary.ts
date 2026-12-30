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
import { t } from '@apache-superset/core/translation';
import { selectChartDatasources } from 'src/dashboard/util/charts/getIgnoredDashboardFilterIds';
import {
  IndicatorStatus,
  selectNativeIndicatorsForChart,
} from 'src/dashboard/components/nativeFilters/selectors';
import type { RootState } from 'src/dashboard/types';

// Query bounds are naive timestamps expressed as UTC epoch milliseconds.
const formatDate = (epochMs: number) =>
  new Date(epochMs).toLocaleDateString('en-US', {
    timeZone: 'UTC',
    month: '2-digit',
    day: '2-digit',
    year: 'numeric',
  });

/**
 * The dashboard filters applied to a chart as [name, value] pairs, for
 * printing on its downloads. Ends with the download time; empty when no filter
 * is applied, which leaves the download unchanged.
 */
export default function getAppliedFilterSummary(
  state: RootState,
  chartId: number,
): [string, string][] {
  const chart = state.charts[chartId];
  const filters = state.nativeFilters?.filters ?? {};
  const { from_dttm: from, to_dttm: to } = (chart?.queriesResponse?.[0] ??
    {}) as { from_dttm?: number | null; to_dttm?: number | null };

  const applied = selectNativeIndicatorsForChart(
    filters,
    state.dataMask,
    chartId,
    chart,
    Object.values(state.dashboardLayout.present),
    state.dashboardInfo.metadata?.chart_configuration,
    selectChartDatasources(state),
  )
    // a chart clicked to cross-filter this one narrows its rows too
    .filter(
      ({ status }) =>
        status === IndicatorStatus.Applied ||
        status === IndicatorStatus.CrossFilterApplied,
    )
    .map(({ name, value, path }): [string, string] => {
      // A time filter is labelled with its expression ("Last month",
      // DATEADD(...)), so print the dates the query resolved it to. The end
      // bound is exclusive.
      const isTimeFilter =
        filters[path?.[0] ?? '']?.filterType === 'filter_time';
      return [
        name,
        isTimeFilter && from != null && to != null
          ? `${formatDate(from)} - ${formatDate(to - 1)}`
          : String(value),
      ];
    });

  return applied.length
    ? [...applied, [t('Downloaded'), new Date().toLocaleString('en-US')]]
    : [];
}
