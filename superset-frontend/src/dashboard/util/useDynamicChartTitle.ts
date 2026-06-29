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
import { useMemo } from 'react';
import { useSelector } from 'react-redux';
import { Filter, NativeFilterType } from '@superset-ui/core';
import { TIME_FILTER_MAP } from 'src/explore/constants';
import type {
  DynamicTitleConfig,
  LayoutItem,
  RootState,
} from 'src/dashboard/types';
import { selectFilterConfiguration } from '../components/nativeFilters/state';
import {
  useDashboardInfoStore,
  useDashboardLayoutStore,
  useDashboardStateStore,
  useNativeFiltersStore,
} from '../stores';
import { useDataMaskStore } from '../../dataMask/useDataMaskStore';
import { CHART_TYPE } from './componentTypes';
import { getExtraFormData } from '../components/nativeFilters/utils';
import {
  getAppliedColumns,
  getRejectedColumns,
} from '../components/nativeFilters/selectors';
import { createChartLayoutItemMap } from './getChartIdsInFilterScope';
import {
  getIgnoredDashboardFilterIds,
  selectChartDatasources,
} from './charts/getIgnoredDashboardFilterIds';
import {
  getAllActiveFilters,
  getFilterIdsAppliedOnChart,
} from './activeAllDashboardFilters';
import {
  getDynamicTitleFilterValue,
  hasNoTemporalTitleSupport,
  resolveDynamicTitle,
} from './dynamicTitle';

const EMPTY_FILTER_CONFIGURATION: ReturnType<typeof selectFilterConfiguration> =
  [];
const EMPTY_LAYOUT_ITEMS: LayoutItem[] = [];

/**
 * Resolve a chart placement's dynamic title from the applied native filters,
 * using the same filter scope and merge order as the chart's query. Without a
 * config, it subscribes to nothing that changes and returns the base title.
 */
export function useDynamicChartTitle(
  chartId: number,
  baseTitle: string,
  config?: DynamicTitleConfig,
) {
  const enabled = Boolean(config);
  // Gate every subscription on `enabled`, so that layout and filter changes do
  // not re-render the charts that have no dynamic title.
  const nativeFilterConfig = useDashboardInfoStore(s =>
    enabled ? s.dashboardInfo.metadata?.native_filter_configuration : undefined,
  );
  const nativeFilters = useMemo(
    () =>
      enabled
        ? selectFilterConfiguration(nativeFilterConfig)
        : EMPTY_FILTER_CONFIGURATION,
    [enabled, nativeFilterConfig],
  );
  const dataMask = useDataMaskStore(s => (enabled ? s.dataMask : undefined));
  const nativeFilterState = useNativeFiltersStore(s =>
    enabled ? s.filters : undefined,
  );
  const chartConfiguration = useDashboardInfoStore(s =>
    enabled ? s.dashboardInfo.metadata?.chart_configuration : undefined,
  );
  const sliceIds = useDashboardStateStore(s =>
    enabled ? s.sliceIds : undefined,
  );
  const sourceDatasources = useSelector((state: RootState) =>
    enabled ? selectChartDatasources(state) : undefined,
  );
  const layout = useDashboardLayoutStore(s => (enabled ? s.layout : undefined));
  const layoutItems = useMemo(
    () =>
      layout
        ? Object.values(layout).filter(item => item?.type === CHART_TYPE)
        : EMPTY_LAYOUT_ITEMS,
    [layout],
  );
  const chart = useSelector((state: RootState) =>
    enabled ? state.charts[chartId] : undefined,
  );
  const datasource = useSelector((state: RootState) =>
    enabled && chart?.form_data?.datasource
      ? state.datasources[chart.form_data.datasource]
      : undefined,
  );
  const filters = useMemo(() => {
    if (!enabled) {
      return [];
    }
    const allSliceIds =
      sliceIds ?? Array.from(createChartLayoutItemMap(layoutItems).keys());
    const activeFilters = getAllActiveFilters({
      chartConfiguration: chartConfiguration ?? {},
      nativeFilters: nativeFilterState ?? {},
      dataMask: dataMask ?? {},
      allSliceIds,
    });
    // Use the scope the query uses. A filter without a value has no active
    // scope, so use the chartsInScope that calculateScopes stored, which is
    // empty for a filter without a scope. Where no chartsInScope was stored,
    // fall back to every chart, as getAllActiveFilters does for the query.
    const isInChartScope = (filterId: string) =>
      (
        activeFilters[filterId]?.scope ??
        nativeFilterState?.[filterId]?.chartsInScope ??
        allSliceIds
      ).includes(chartId);
    // The query skips these filters, so the title must not show their values.
    const ignoredFilterIds = getIgnoredDashboardFilterIds(
      chart?.form_data ?? {},
      nativeFilterState ?? {},
      dataMask ?? {},
      sourceDatasources,
    );
    const extraFormData = getExtraFormData(
      dataMask ?? {},
      getFilterIdsAppliedOnChart(
        activeFilters,
        nativeFilterState,
        chartId,
        ignoredFilterIds,
      ),
    );
    const rejectedColumns = getRejectedColumns(chart);
    const appliedColumns = getAppliedColumns(chart);
    const noTemporalSupport = hasNoTemporalTitleSupport(
      datasource,
      chart?.form_data,
    );
    return nativeFilters
      .filter(
        (filter): filter is Filter =>
          filter.type === NativeFilterType.NativeFilter &&
          isInChartScope(filter.id),
      )
      .map(filter => {
        const mask = dataMask?.[filter.id];
        const rejected =
          ignoredFilterIds.includes(filter.id) ||
          rejectedColumns.has(filter.targets?.[0]?.column?.name ?? '') ||
          Object.entries(TIME_FILTER_MAP).some(
            ([field, column]) =>
              mask?.extraFormData?.[field as keyof typeof TIME_FILTER_MAP] !==
                undefined &&
              (rejectedColumns.has(column) ||
                (noTemporalSupport && !appliedColumns.has(column)) ||
                mask.extraFormData[field as keyof typeof TIME_FILTER_MAP] !==
                  extraFormData[field as keyof typeof TIME_FILTER_MAP]),
          );
        return {
          id: filter.id,
          name: filter.name || filter.id,
          value: rejected
            ? undefined
            : getDynamicTitleFilterValue(filter, mask),
        };
      });
  }, [
    chartId,
    nativeFilters,
    dataMask,
    layoutItems,
    enabled,
    chart,
    datasource,
    nativeFilterState,
    chartConfiguration,
    sliceIds,
    sourceDatasources,
  ]);

  return {
    filters,
    title: resolveDynamicTitle(config, baseTitle, filters),
  };
}
