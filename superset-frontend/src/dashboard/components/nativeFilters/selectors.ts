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
import {
  DataMask,
  DataMaskStateWithId,
  DataMaskType,
  ensureIsArray,
  Filters,
  FilterState,
  getColumnLabel,
  NativeFilterType,
  NO_TIME_RANGE,
  QueryFormColumn,
} from '@superset-ui/core';
import {
  getIgnoredDashboardFilterIds,
  ChartDatasources,
} from 'src/dashboard/util/charts/getIgnoredDashboardFilterIds';
import { TIME_FILTER_MAP } from 'src/explore/constants';
import { getChartIdsInFilterScope } from 'src/dashboard/util/activeDashboardFilters';
import { ChartConfiguration, LayoutItem } from 'src/dashboard/types';
import { areObjectsEqual } from 'src/reduxUtils';

export enum IndicatorStatus {
  Unset = 'UNSET',
  Applied = 'APPLIED',
  Incompatible = 'INCOMPATIBLE',
  CrossFilterApplied = 'CROSS_FILTER_APPLIED',
}

const TIME_GRANULARITY_FIELDS = new Set(Object.values(TIME_FILTER_MAP));

// As of 2020-09-28, the Dataset type in superset-ui is incorrect.
// Should patch it here until the Dataset type is updated.
type Datasource = {
  time_grain_sqla?: [string, string][];
  granularity?: [string, string][];
  verbose_map?: Record<string, string>;
};

type Filter = {
  chartId: number;
  columns: { [key: string]: string | string[] };
  scopes: { [key: string]: any };
  labels: { [key: string]: string };
  isDateFilter: boolean;
  directPathToFilter: string[];
  datasourceId: string;
};

export const extractLabel = (filter?: FilterState): string | null => {
  if (filter?.label && !filter?.label?.includes(undefined)) {
    return filter.label;
  }
  if (filter?.value) {
    const arr = ensureIsArray(filter.value);
    // To avoid returning an array with a simple comma ", " or similar
    const nonEmpty = arr.filter(v => v != null && v !== '');
    if (nonEmpty.length === 0) return null;
    return nonEmpty.join(', ');
  }
  return null;
};

const selectIndicatorValue = (
  columnKey: string,
  filter: Filter,
  datasource: Datasource,
): any => {
  const values = filter.columns[columnKey];
  const arrValues = Array.isArray(values) ? values : [values];

  if (
    values == null ||
    (filter.isDateFilter && values === NO_TIME_RANGE) ||
    arrValues.length === 0
  ) {
    return [];
  }

  if (filter.isDateFilter && TIME_GRANULARITY_FIELDS.has(columnKey)) {
    const timeGranularityMap = (
      (columnKey === TIME_FILTER_MAP.time_grain_sqla
        ? datasource.time_grain_sqla
        : datasource.granularity) || []
    ).reduce<Record<string, string>>(
      (map, [key, value]) => ({
        ...map,
        [key]: value,
      }),
      {},
    );

    return arrValues.map(value => timeGranularityMap[value] || value);
  }

  return arrValues;
};

const selectIndicatorsForChartFromFilter = (
  chartId: number,
  filter: Filter,
  filterDataSource: Datasource,
  appliedColumns: Set<string>,
  rejectedColumns: Set<string>,
): Indicator[] => {
  // filters can be applied (if the filter is compatible with the datasource)
  // or rejected (if the filter is incompatible)
  // or the status can be unknown (if the filter has calculated parameters that we can't analyze)
  const getStatus = (column: string, filter: Filter) => {
    if (appliedColumns.has(column) && filter.columns[column])
      return IndicatorStatus.Applied;
    if (rejectedColumns.has(column)) return IndicatorStatus.Incompatible;
    return IndicatorStatus.Unset;
  };

  return Object.keys(filter.columns)
    .filter(column =>
      getChartIdsInFilterScope({
        filterScope: filter.scopes[column],
      }).includes(chartId),
    )
    .map(column => ({
      column,
      name: filter.labels[column] || column,
      value: selectIndicatorValue(column, filter, filterDataSource),
      status: getStatus(column, filter),
      path: filter.directPathToFilter,
    }));
};

const getQueryFilterMetadata = (
  chart: any,
  metadataKey: 'applied_filters' | 'rejected_filters',
) =>
  ensureIsArray(chart?.queriesResponse).flatMap(
    queryResponse =>
      (metadataKey === 'applied_filters'
        ? queryResponse?.applied_filters
        : queryResponse?.rejected_filters) || [],
  );

export const getAppliedColumns = (chart: unknown): Set<string> =>
  new Set(
    getQueryFilterMetadata(chart, 'applied_filters').map(
      (filter: any) => filter.column,
    ),
  );

/**
 * Get applied columns with fallback to derive from native filters when query response
 * is missing applied_filters (e.g., from old cache entries).
 * This ensures filter indicators show correctly even when backend cache doesn't have
 * applied_filter_columns populated.
 */
export const getAppliedColumnsWithFallback = (
  chart: any,
  nativeFilters?: Filters,
  dataMask?: DataMaskStateWithId,
  chartId?: number,
): Set<string> => {
  // First try to get from query response (preferred source of truth)
  const queryAppliedFilters = getQueryFilterMetadata(chart, 'applied_filters');
  if (queryAppliedFilters.length > 0) {
    return new Set(queryAppliedFilters.map((filter: any) => filter.column));
  }

  // Fallback: derive from native filters and dataMask when query response is empty
  // This handles cases where cache entries are missing applied_filter_columns
  if (nativeFilters && dataMask && chartId) {
    const derivedColumns = new Set<string>();
    Object.values(nativeFilters).forEach(filter => {
      if (
        filter.type === NativeFilterType.NativeFilter &&
        filter.chartsInScope?.includes(chartId)
      ) {
        const filterState = dataMask[filter.id]?.filterState;
        const hasValue = extractLabel(filterState) !== null;
        if (hasValue && filter.targets?.[0]?.column?.name) {
          derivedColumns.add(filter.targets[0].column.name);
        }
      }
    });
    return derivedColumns;
  }

  return new Set<string>();
};

export const getRejectedColumns = (chart: unknown): Set<string> =>
  new Set(
    getQueryFilterMetadata(chart, 'rejected_filters').map((filter: any) =>
      getColumnLabel(filter.column),
    ),
  );

export type Indicator = {
  column?: QueryFormColumn;
  name: string;
  value?: any;
  status?: IndicatorStatus;
  path?: string[];
  customColumnLabel?: string;
};

export type CrossFilterIndicator = Indicator & { emitterId: number };

export const getCrossFilterIndicator = (
  chartId: number,
  dataMask: DataMask,
  chartLayoutItems: LayoutItem[],
) => {
  const filterState = dataMask?.filterState;
  const filters = dataMask?.extraFormData?.filters;
  const label = extractLabel(filterState);
  const filtersState = filterState?.filters;
  const customColumnLabel = filterState?.customColumnLabel;
  const column =
    filters?.[0]?.col || (filtersState && Object.keys(filtersState)[0]);

  const chartLayoutItem = chartLayoutItems.find(
    layoutItem => layoutItem?.meta?.chartId === chartId,
  );

  const filterObject: Indicator = {
    column,
    name:
      chartLayoutItem?.meta?.sliceNameOverride ||
      chartLayoutItem?.meta?.sliceName ||
      '',
    path: [...(chartLayoutItem?.parents ?? []), chartLayoutItem?.id || ''],
    value: label,
    customColumnLabel,
  };
  return filterObject;
};

const cachedIndicatorsForChart: Record<number, Indicator[]> = {};
const cachedDashboardFilterDataForChart: Record<
  string,
  {
    appliedColumns: Set<string>;
    rejectedColumns: Set<string>;
    matchingFilters: Filter[];
    matchingDatasources: Datasource[];
  }
> = {};
// inspects redux state to find what the filter indicators should be shown for a given chart
export const selectIndicatorsForChart = (
  chartId: number,
  filters: { [key: number]: Filter },
  datasources: { [key: string]: Datasource },
  chart: any,
): Indicator[] => {
  // for now we only need to know which columns are compatible/incompatible,
  // so grab the columns from the applied/rejected filters
  const appliedColumns = getAppliedColumns(chart);
  const rejectedColumns = getRejectedColumns(chart);
  const matchingFilters = Object.values(filters).filter(
    filter => filter.chartId !== chartId,
  );
  const matchingDatasources = Object.entries(datasources)
    .filter(([key]) =>
      matchingFilters.find(filter => filter.datasourceId === key),
    )
    .map(([, datasource]) => datasource);

  const cachedFilterData = cachedDashboardFilterDataForChart[chartId];
  if (
    cachedIndicatorsForChart[chartId] &&
    areObjectsEqual(cachedFilterData.appliedColumns, appliedColumns) &&
    areObjectsEqual(cachedFilterData.rejectedColumns, rejectedColumns) &&
    areObjectsEqual(cachedFilterData.matchingFilters, matchingFilters) &&
    areObjectsEqual(cachedFilterData.matchingDatasources, matchingDatasources)
  ) {
    return cachedIndicatorsForChart[chartId];
  }
  const indicators = matchingFilters.reduce(
    (acc, filter) =>
      acc.concat(
        selectIndicatorsForChartFromFilter(
          chartId,
          filter,
          datasources[filter.datasourceId] || {},
          appliedColumns,
          rejectedColumns,
        ),
      ),
    [] as Indicator[],
  );
  indicators.sort((a, b) => a.name.localeCompare(b.name));
  cachedIndicatorsForChart[chartId] = indicators;
  cachedDashboardFilterDataForChart[chartId] = {
    appliedColumns,
    rejectedColumns,
    matchingFilters,
    matchingDatasources,
  };
  return indicators;
};

const getStatus = ({
  label,
  column,
  type = DataMaskType.NativeFilters,
  rejectedColumns,
  appliedColumns,
}: {
  label: string | null;
  column?: string;
  type?: DataMaskType;
  rejectedColumns?: Set<string>;
  appliedColumns?: Set<string>;
}): IndicatorStatus => {
  // a filter is only considered unset if it's value is null
  const hasValue = label !== null;
  const APPLIED_STATUS =
    type === DataMaskType.CrossFilters
      ? IndicatorStatus.CrossFilterApplied
      : IndicatorStatus.Applied;
  if (!column && hasValue) {
    // Filter without datasource
    return APPLIED_STATUS;
  }
  if (column && hasValue && rejectedColumns?.has(column))
    return IndicatorStatus.Incompatible;
  if (column && appliedColumns?.has(column) && hasValue) return APPLIED_STATUS;
  return IndicatorStatus.Unset;
};

const defaultChartConfig = {};
export const selectChartCrossFilters = (
  dataMask: DataMaskStateWithId,
  chartId: number,
  chartLayoutItems: LayoutItem[],
  chartConfiguration: ChartConfiguration = defaultChartConfig,
  appliedColumns: Set<string>,
  rejectedColumns: Set<string>,
  filterEmitter = false,
  ignoredFilterIds: string[] = [],
): Indicator[] | CrossFilterIndicator[] => {
  let crossFilterIndicators: Indicator[] | CrossFilterIndicator[] = [];
  crossFilterIndicators = Object.values(chartConfiguration)
    .filter(chartConfig => {
      const inScope =
        chartConfig.crossFilters?.chartsInScope?.includes(chartId);
      if (!filterEmitter && inScope) {
        return true;
      }
      if (filterEmitter && !inScope) {
        return true;
      }
      return false;
    })
    .map(chartConfig => {
      const filterIndicator = getCrossFilterIndicator(
        Number(chartConfig.id),
        dataMask[chartConfig.id],
        chartLayoutItems,
      );
      const filterStatus =
        filterIndicator.value !== null &&
        ignoredFilterIds.includes(String(chartConfig.id))
          ? IndicatorStatus.Incompatible
          : getStatus({
              label: filterIndicator.value,
              column: filterIndicator.column
                ? getColumnLabel(filterIndicator.column)
                : undefined,
              type: DataMaskType.CrossFilters,
              rejectedColumns,
              appliedColumns,
            });

      return { ...filterIndicator, status: filterStatus };
    })
    .filter(
      filter =>
        filter.status === IndicatorStatus.CrossFilterApplied ||
        filter.status === IndicatorStatus.Incompatible,
    );

  return crossFilterIndicators;
};

const cachedNativeIndicatorsForChart: Record<number, any> = {};
const cachedNativeFilterDataForChart: Record<
  number,
  {
    nativeFilters: Filters;
    chartLayoutItems: LayoutItem[];
    chartConfiguration: ChartConfiguration;
    dataMask: DataMaskStateWithId;
    appliedColumns: Set<string>;
    rejectedColumns: Set<string>;
    ignoredFilterIds: string[];
    excludedFilterIds?: ReadonlySet<string>;
  }
> = {};

export const selectNativeIndicatorsForChart = (
  nativeFilters: Filters,
  dataMask: DataMaskStateWithId,
  chartId: number,
  chart: any,
  chartLayoutItems: LayoutItem[],
  chartConfiguration: ChartConfiguration = defaultChartConfig,
  sourceDatasources?: ChartDatasources,
  /** Filters left out of the indicators, e.g. hidden ones for viewers. */
  excludedFilterIds?: ReadonlySet<string>,
): Indicator[] => {
  const ignoredFilterIds = getIgnoredDashboardFilterIds(
    chart?.form_data ?? {},
    nativeFilters,
    dataMask,
    sourceDatasources,
  );
  const appliedColumns = getAppliedColumnsWithFallback(
    chart,
    nativeFilters,
    dataMask,
    chartId,
  );
  const rejectedColumns = getRejectedColumns(chart);

  const cachedFilterData = cachedNativeFilterDataForChart[chartId];
  if (
    cachedNativeIndicatorsForChart[chartId]?.length &&
    areObjectsEqual(cachedFilterData.ignoredFilterIds, ignoredFilterIds) &&
    areObjectsEqual(cachedFilterData.appliedColumns, appliedColumns) &&
    areObjectsEqual(cachedFilterData.rejectedColumns, rejectedColumns) &&
    areObjectsEqual(cachedFilterData.nativeFilters, nativeFilters) &&
    areObjectsEqual(cachedFilterData.chartLayoutItems, chartLayoutItems) &&
    areObjectsEqual(cachedFilterData.chartConfiguration, chartConfiguration) &&
    areObjectsEqual(cachedFilterData.dataMask, dataMask) &&
    areObjectsEqual(cachedFilterData.excludedFilterIds, excludedFilterIds)
  ) {
    return cachedNativeIndicatorsForChart[chartId];
  }
  const nativeFilterIndicators =
    nativeFilters &&
    Object.values(nativeFilters)
      .filter(
        nativeFilter =>
          nativeFilter.type === NativeFilterType.NativeFilter &&
          !excludedFilterIds?.has(nativeFilter.id) &&
          nativeFilter.chartsInScope?.includes(chartId),
      )
      .map(nativeFilter => {
        const column = nativeFilter.targets?.[0]?.column?.name;
        const filterState = dataMask[nativeFilter.id]?.filterState;
        const label = extractLabel(filterState);
        // An ignored required-empty Value filter still carries a match-nothing
        // predicate. Unlike a cleared mask, it has an effect to report.
        const hasRequiredEmptyPredicate = Boolean(
          dataMask[nativeFilter.id]?.extraFormData?.adhoc_filters?.length,
        );
        return {
          column,
          name: nativeFilter.name,
          path: [nativeFilter.id],
          status:
            (label !== null || hasRequiredEmptyPredicate) &&
            ignoredFilterIds.includes(nativeFilter.id)
              ? IndicatorStatus.Incompatible
              : getStatus({
                  label,
                  column,
                  rejectedColumns,
                  appliedColumns,
                }),
          value: label,
        };
      });

  let crossFilterIndicators: (Indicator | CrossFilterIndicator)[] = [];
  crossFilterIndicators = selectChartCrossFilters(
    dataMask,
    chartId,
    chartLayoutItems,
    {
      ...Object.fromEntries(
        ignoredFilterIds
          .filter(id => !nativeFilters?.[id])
          .map(id => [
            id,
            {
              id: Number(id),
              crossFilters: { scope: 'global', chartsInScope: [chartId] },
            },
          ]),
      ),
      ...chartConfiguration,
    },
    appliedColumns,
    rejectedColumns,
    false,
    ignoredFilterIds,
  );
  const indicators = crossFilterIndicators.concat(
    nativeFilterIndicators as Indicator[],
  );
  cachedNativeIndicatorsForChart[chartId] = indicators;
  cachedNativeFilterDataForChart[chartId] = {
    ignoredFilterIds,
    nativeFilters,
    chartLayoutItems,
    chartConfiguration,
    dataMask,
    appliedColumns,
    rejectedColumns,
    excludedFilterIds,
  };
  return indicators;
};
