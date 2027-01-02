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
import { isAutoSelectSingleValueEnabled } from 'src/filters/components/Select/autoSelect';
import {
  AdhocFilter,
  getSemanticSelectionSources,
  Behavior,
  ChartCustomization,
  ChartCustomizationDivider,
  isChartCustomizationDivider,
  DataMaskStateWithId,
  DataMask,
  NativeFilterTarget,
  DatasourceType,
  EXTRA_FORM_DATA_APPEND_KEYS,
  EXTRA_FORM_DATA_OVERRIDE_KEYS,
  ExtraFormData,
  Filter,
  Filters,
  getChartMetadataRegistry,
  QueryFormData,
  ExtraFormDataOverride,
  ExtraFormDataAppend,
  isGrainOnlyExtraFormData,
} from '@superset-ui/core';
import { ChartCustomizationPlugins, FilterPlugins } from 'src/constants';
import extractUrlParams from 'src/dashboard/util/extractUrlParams';
import { getChartLayoutItemMap } from 'src/dashboard/util/getChartIdsInFilterScope';
import type { ChartLayoutItems } from 'src/dashboard/util/getChartIdsInFilterScope';
import { isIterable } from 'src/utils/types';
import { TAB_TYPE } from '../../util/componentTypes';
import getBootstrapData from '../../../utils/getBootstrapData';

// Canonical cleared value for a filter of a given type. Range filters stage
// [null, null] (bare null is ignored by RangeFilterPlugin's sync effect),
// everything else stages null, which every plugin reads as "cleared" rather
// than as the uninitialized state that re-applies defaults.
export const getClearedValue = (filterType?: string) =>
  filterType === 'filter_range' ? [null, null] : null;

// Display label for a native filter: the locale-resolved name when one was
// delivered (SIP-161), otherwise the canonical `name`. Display-only -- the
// canonical name is what identity keys, saves and the config modal use. Typed
// structurally so callers pass a `Filter` (which does not declare
// `localizedName`) without a cast.
export const getFilterDisplayName = (filter: {
  name?: string;
  localizedName?: string | null;
}) => filter.localizedName || filter.name;

// A time range is not scoped by anything a parent filter selects, so a parent
// change has no opinion about it and leaves a dependent time filter alone
// instead of discarding a choice the user made deliberately.
const CASCADE_EXEMPT_FILTER_TYPES = new Set(['filter_time']);

export const isCascadeExempt = (filter: Filters[string] | undefined) =>
  !!filter &&
  'filterType' in filter &&
  CASCADE_EXEMPT_FILTER_TYPES.has(filter.filterType ?? '');

// Whether a filter has a default to resolve, and so is re-initialized by a
// parent change rather than emptied: either the first option of its newly
// scoped set, or a configured default. An all-null value is how a range filter
// spells "no default", so it does not count as one.
export const hasDefaultToResolve = (filter: Filters[string] | undefined) => {
  if (!filter || !('filterType' in filter)) return false;
  if (filter.controlValues?.defaultToFirstItem) return true;
  const configuredDefault = filter.defaultDataMask?.filterState?.value;
  if (configuredDefault == null) return false;
  return (
    !Array.isArray(configuredDefault) ||
    (configuredDefault.length > 0 &&
      !configuredDefault.every(entry => entry === null))
  );
};

// What a parent change stages on a dependent's filter state while it
// re-initializes. A defaultToFirstItem or auto-select filter stages
// `undefined` and stays pending: its own plugin reads that as "not initialized
// yet" and resolves it against the newly scoped options. Everything else
// stages the cleared value, so whatever the latch does not reach is left
// saying "empty".
export const getCascadeStagedState = (filter: Filters[string] | undefined) => {
  const awaitsAutoSelect = isAutoSelectSingleValueEnabled(
    filter?.filterType,
    filter?.controlValues,
  );
  const pending =
    !!filter?.controlValues?.defaultToFirstItem || awaitsAutoSelect;
  return {
    value: pending ? undefined : getClearedValue(filter?.filterType),
    // The plugin of a pending auto-select child still reads this marker to
    // tell the viewer an automatic pick was cleared.
    ...(awaitsAutoSelect ? {} : { autoSelected: undefined }),
    autoSelectPending: awaitsAutoSelect || undefined,
  };
};

// A Markdown link applies native filters straight to the applied state, with
// no Apply step. It announces the dependents it cleared here, so FilterBar,
// which owns the plugins' re-initialization latch, re-initializes them the way
// it does after a cascade of its own.
const cascadeReinitListeners = new Set<(filterIds: string[]) => void>();

export const requestCascadeReinit = (filterIds: string[]) =>
  cascadeReinitListeners.forEach(listener => listener(filterIds));

export const subscribeCascadeReinit = (
  listener: (filterIds: string[]) => void,
) => {
  cascadeReinitListeners.add(listener);
  return () => {
    cascadeReinitListeners.delete(listener);
  };
};

export const isHiddenSemanticCustomization = (
  item: ChartCustomization | ChartCustomizationDivider,
): boolean =>
  !isChartCustomizationDivider(item) &&
  item.filterType === ChartCustomizationPlugins.DynamicGroupBy &&
  item.targets?.[0]?.datasourceType === DatasourceType.SemanticView;

export const getDefaultRowLimit = (): number => {
  const bootstrapData = getBootstrapData();
  const nativeFilterDefaultRowLimit =
    bootstrapData?.common?.conf?.NATIVE_FILTER_DEFAULT_ROW_LIMIT;
  return nativeFilterDefaultRowLimit || 1000;
};

export const getFormData = ({
  datasetId,
  datasourceType,
  semantic_selection_version,
  dependencies = {},
  groupby,
  defaultDataMask,
  controlValues,
  time_grains,
  filterType,
  sortMetric,
  adhoc_filters,
  time_range,
  granularity_sqla,
  type,
  dashboardId,
  id,
}: (Partial<Filter> | Partial<ChartCustomization>) & {
  dashboardId: number;
  datasetId?: number;
  datasourceType?: DatasourceType;
  semantic_selection_version?: string;
  dependencies?: object;
  groupby?: string;
  adhoc_filters?: AdhocFilter[];
  time_range?: string;
  sortMetric?: string | null;
  granularity_sqla?: string;
  time_grains?: string[];
}): Partial<QueryFormData> => {
  const otherProps: {
    datasource?: string;
    groupby?: string[];
    sortMetric?: string;
  } = {};
  if (datasetId) {
    const dsType = datasourceType || DatasourceType.Table;
    otherProps.datasource = `${datasetId}__${dsType}`;
  }
  if (groupby) {
    otherProps.groupby = [groupby];
  }
  if (sortMetric) {
    otherProps.sortMetric = sortMetric;
  }

  const vizType = filterType;
  const timeGrainsFormData =
    time_grains && time_grains.length > 0 ? { time_grains } : {};

  return {
    ...controlValues,
    semantic_selection_version,
    ...timeGrainsFormData,
    ...otherProps,
    adhoc_filters: adhoc_filters ?? [],
    extra_filters: [],
    extra_form_data: dependencies,
    granularity_sqla,
    metrics: ['count'],
    row_limit: getDefaultRowLimit(),
    showSearch: true,
    defaultValue: defaultDataMask?.filterState?.value,
    time_range,
    url_params: extractUrlParams('regular'),
    inView: true,
    viz_type: vizType,
    type,
    dashboardId,
    native_filter_id: id,
  };
};

export function mergeExtraFormData(
  originalExtra: ExtraFormData = {},
  newExtra: ExtraFormData = {},
): ExtraFormData {
  const mergedExtra: Record<string, unknown> = {};
  EXTRA_FORM_DATA_APPEND_KEYS.forEach((key: string) => {
    const originalExtraData = originalExtra[key as keyof ExtraFormDataAppend];
    const newExtraData = newExtra[key as keyof ExtraFormDataAppend];
    const mergedValues = [
      ...(isIterable(originalExtraData) ? originalExtraData : []),
      ...(isIterable(newExtraData) ? newExtraData : []),
    ];
    if (mergedValues.length) {
      mergedExtra[key] = mergedValues;
    }
  });
  EXTRA_FORM_DATA_OVERRIDE_KEYS.forEach((key: keyof ExtraFormDataOverride) => {
    const originalValue = originalExtra[key];
    if (originalValue !== undefined) {
      mergedExtra[key] = originalValue;
    }
    const newValue = newExtra[key];
    if (newValue !== undefined) {
      mergedExtra[key] = newValue;
    }
  });
  if (
    originalExtra.semantic_selection_sources?.length ||
    newExtra.semantic_selection_sources?.length
  ) {
    mergedExtra.semantic_selection_sources = [
      ...getSemanticSelectionSources(originalExtra),
      ...getSemanticSelectionSources(newExtra),
    ];
  }
  return mergedExtra as ExtraFormData;
}

export function isCrossFilter(vizType: string) {
  // @ts-expect-error need export from superset-ui `ItemWithValue`
  return getChartMetadataRegistry().items[vizType]?.value.behaviors?.includes(
    Behavior.InteractiveChart,
  );
}

/** Controls whose values are time grains: durations, never semantic members. */
const GRAIN_CONTROL_TYPES: ReadonlySet<string> = new Set([
  FilterPlugins.TimeGrain,
  ChartCustomizationPlugins.TimeGrain,
]);

/**
 * Whether a known time grain control's mask selects no semantic member: it
 * sets only a grain, or nothing at all (cleared, or saved without a default).
 * Masks from any other control type keep their provenance.
 */
export function isSelectionFreeGrainControlMask(
  filterType: string | undefined,
  extraFormData: ExtraFormData = {},
): boolean {
  return (
    !!filterType &&
    GRAIN_CONTROL_TYPES.has(filterType) &&
    (isGrainOnlyExtraFormData(extraFormData) ||
      Object.entries(extraFormData).every(
        ([key, value]) =>
          key === 'semantic_selection_sources' || value === undefined,
      ))
  );
}

/** Stamp member selections with the configured target's identity, including clears. */
export function withNativeFilterProvenance(
  dataMask: DataMask,
  filterType: string,
  target: Partial<NativeFilterTarget> = {},
): DataMask {
  const { datasetId, datasourceType, semantic_selection_version } = target;
  // A grain-only value, or a cleared grain control, selects no member.
  return datasourceType === DatasourceType.SemanticView &&
    !isGrainOnlyExtraFormData(dataMask.extraFormData) &&
    !isSelectionFreeGrainControlMask(filterType, dataMask.extraFormData)
    ? {
        ...dataMask,
        extraFormData: {
          ...dataMask.extraFormData,
          semantic_selection_sources: [
            {
              datasource: `${datasetId}__${datasourceType}`,
              version: semantic_selection_version ?? null,
            },
          ],
        },
      }
    : dataMask;
}

/**
 * Settle a grain control's provenance before merging, which can drop fields
 * such as an object-valued member override. A selection-free mask loses the
 * provenance it never needed; any other mask keeps its explicit sources or
 * records the inferred ones, so the merged result cannot pass as grain-only.
 */
export function withGrainControlProvenance(
  filterType: string | undefined,
  extraFormData: ExtraFormData = {},
): ExtraFormData {
  if (!filterType || !GRAIN_CONTROL_TYPES.has(filterType)) {
    return extraFormData;
  }
  if (isSelectionFreeGrainControlMask(filterType, extraFormData)) {
    return Object.fromEntries(
      Object.entries(extraFormData).filter(
        ([key]) => key !== 'semantic_selection_sources',
      ),
    ) as ExtraFormData;
  }
  if (extraFormData.semantic_selection_sources?.length) {
    return extraFormData;
  }
  const inferred = getSemanticSelectionSources(extraFormData);
  return inferred.length
    ? { ...extraFormData, semantic_selection_sources: inferred }
    : extraFormData;
}

export function getExtraFormData(
  dataMask: DataMaskStateWithId,
  filterIdsAppliedOnChart: string[],
  filterTypes: Record<string, string | undefined> = {},
): ExtraFormData {
  let extraFormData: ExtraFormData = {};
  filterIdsAppliedOnChart.forEach(key => {
    extraFormData = mergeExtraFormData(
      extraFormData,
      withGrainControlProvenance(
        filterTypes[key],
        dataMask[key]?.extraFormData ?? {},
      ),
    );
  });
  return extraFormData;
}

export function nativeFilterGate(behaviors: Behavior[]): boolean {
  return (
    !behaviors.includes(Behavior.NativeFilter) ||
    behaviors.includes(Behavior.InteractiveChart)
  );
}

export const findTabsWithChartsInScope = (
  chartLayoutItems: ChartLayoutItems,
  chartsInScope: number[],
) => {
  const chartLayoutItemMap = getChartLayoutItemMap(chartLayoutItems);
  const tabsInScope = new Set<string>();

  chartsInScope.forEach(chartId => {
    chartLayoutItemMap.get(chartId)?.forEach(layoutItem => {
      layoutItem.parents?.forEach(parent => {
        if (parent.startsWith(`${TAB_TYPE}-`)) {
          tabsInScope.add(parent);
        }
      });
    });
  });

  return tabsInScope;
};

export const getFilterValueForDisplay = (
  value?: string[] | null | string | number | object,
): string => {
  if (value === null || value === undefined) {
    return '';
  }
  if (typeof value === 'string' || typeof value === 'number') {
    return `${value}`;
  }
  if (Array.isArray(value)) {
    return value.join(', ');
  }
  if (typeof value === 'object') {
    return JSON.stringify(value);
  }
  return t('Unknown value');
};

export interface FilterTarget {
  type: 'CHART' | 'LAYER';
  chartId: string;
  layerId?: string;
}

export interface FilterScope {
  filterId: string;
  targets: FilterTarget[];
}

// Matches layer keys in format: 'chart-123-layer-456' where 123 is chartId and 456 is layerId
const LAYER_KEY_REGEX = /^chart-(\d+)-layer-(\d+)$/;
// Matches chart keys in format: 'chart-123' where 123 is chartId
const CHART_KEY_REGEX = /^chart-(\d+)$/;

export function parseFilterTarget(scopeKey: string): FilterTarget | null {
  const layerMatch = scopeKey.match(LAYER_KEY_REGEX);
  if (layerMatch) {
    return {
      type: 'LAYER',
      chartId: layerMatch[1],
      layerId: layerMatch[2],
    };
  }

  const chartMatch = scopeKey.match(CHART_KEY_REGEX);
  if (chartMatch) {
    return {
      type: 'CHART',
      chartId: chartMatch[1],
    };
  }

  return null;
}

export function getFilterScope(
  filterId: string,
  filterScopes: Record<string, string[]>,
): FilterScope {
  const scopeKeys = filterScopes[filterId] || [];
  const targets: FilterTarget[] = [];

  scopeKeys.forEach(scopeKey => {
    const target = parseFilterTarget(scopeKey);
    if (target) {
      targets.push(target);
    } else {
      console.warn(`Invalid filter scope key format: ${scopeKey}`);
    }
  });

  return {
    filterId,
    targets,
  };
}

export function aggregateFiltersForTarget(
  dataMask: DataMaskStateWithId,
  filterIds: string[],
): ExtraFormData {
  let aggregatedFormData: ExtraFormData = {};

  filterIds.forEach(filterId => {
    const filterData = dataMask[filterId];
    if (filterData?.extraFormData) {
      aggregatedFormData = mergeExtraFormData(
        aggregatedFormData,
        filterData.extraFormData,
      );
    }
  });

  return aggregatedFormData;
}

function createTargetKey(target: FilterTarget): string {
  if (target.type === 'LAYER') {
    return `${target.chartId}-${target.layerId}`;
  }
  return target.chartId;
}

export function groupFiltersByTarget(
  dataMask: DataMaskStateWithId,
  filterScopes: Record<string, string[]>,
): {
  chartFilters: Map<string, ExtraFormData>;
  layerFilters: Map<string, ExtraFormData>;
} {
  const chartFilters = new Map<string, ExtraFormData>();
  const layerFilters = new Map<string, ExtraFormData>();

  Object.keys(dataMask).forEach(filterId => {
    const scope = getFilterScope(filterId, filterScopes);

    scope.targets.forEach(target => {
      const filterData = dataMask[filterId]?.extraFormData || {};
      const targetKey = createTargetKey(target);

      if (target.type === 'CHART') {
        const existing = chartFilters.get(targetKey) || {};
        chartFilters.set(targetKey, mergeExtraFormData(existing, filterData));
      } else if (target.type === 'LAYER') {
        const existing = layerFilters.get(targetKey) || {};
        layerFilters.set(targetKey, mergeExtraFormData(existing, filterData));
      }
    });
  });

  return { chartFilters, layerFilters };
}

export function buildFilterScopesFromFilters(
  filters: any,
): Record<string, string[]> {
  const filterScopes: Record<string, string[]> = {};

  Object.values(filters).forEach((filter: Filter) => {
    if (filter.chartsInScope) {
      filterScopes[filter.id] = filter.chartsInScope.map(
        (chartId: number) => `chart-${chartId}`,
      );
    }
  });

  return filterScopes;
}

export function getLayerSpecificExtraFormData(
  dataMask: DataMaskStateWithId,
  filterIds: string[],
  chartId: number,
  layerId?: string,
): ExtraFormData {
  let extraFormData: ExtraFormData = {};

  filterIds.forEach(filterId => {
    const filterData = dataMask[filterId];
    if (filterData?.extraFormData) {
      extraFormData = mergeExtraFormData(
        extraFormData,
        filterData.extraFormData,
      );
    }
  });

  if (layerId) {
    const layerKey = `${chartId}-${layerId}`;
    const layerFilterData = dataMask[layerKey];
    if (layerFilterData?.extraFormData) {
      extraFormData = mergeExtraFormData(
        extraFormData,
        layerFilterData.extraFormData,
      );
    }
  }

  return extraFormData;
}

export const FILTERS_WITH_ADHOC_FILTERS = ['filter_select', 'filter_range'];

export function limitsUnavailableMessage(): string {
  return t(
    'Time range limits could not be loaded. Queries are paused to protect the database.',
  );
}
