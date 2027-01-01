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
import rison from 'rison';
import { t, tn } from '@apache-superset/core/translation';
import {
  DataMask,
  FeatureFlag,
  isFeatureEnabled,
  NativeFilterType,
} from '@superset-ui/core';

type HideableFilter = { id?: string; type?: string; hidden?: boolean };

export const isHiddenNativeFiltersEnabled = (): boolean =>
  isFeatureEnabled(FeatureFlag.HiddenNativeFilters);

/**
 * True when the feature flag is on and the filter is marked hidden. With the
 * flag off a stored `hidden` value is ignored.
 */
export const isFilterHidden = (filter: HideableFilter): boolean =>
  isHiddenNativeFiltersEnabled() &&
  filter.type === NativeFilterType.NativeFilter &&
  filter.hidden === true;

/** Ids of the hidden filters in a dashboard's native filter configuration. */
export const getHiddenFilterIds = (
  filterConfig: readonly (HideableFilter | null | undefined)[] | undefined,
): Set<string> =>
  new Set(
    (filterConfig ?? [])
      .filter(
        (filter): filter is HideableFilter & { id: string } =>
          !!filter && typeof filter.id === 'string' && isFilterHidden(filter),
      )
      .map(({ id }) => id),
  );

/**
 * Drops the entries of hidden filters from state that came from a link, a
 * permalink or stored selections, so viewers always get the saved value.
 */
export const omitFilterIds = <T>(
  state: Record<string, T> | null | undefined,
  ids: ReadonlySet<string>,
): Record<string, T> | null | undefined =>
  state && ids.size > 0
    ? Object.fromEntries(Object.entries(state).filter(([id]) => !ids.has(id)))
    : state;

/** Whether a data mask narrows charts, i.e. applies an actual value. */
export const dataMaskAppliesValue = (mask?: Partial<DataMask>): boolean => {
  const extra = mask?.extraFormData;
  return !!extra && Object.keys(extra).length > 0;
};

export const getHiddenFiltersNoteText = (count: number): string =>
  tn(
    '%s filter applied by the owner',
    '%s filters applied by the owner',
    count,
    count,
  );

export const getHiddenFiltersTooltip = (): string =>
  t(
    'The dashboard owner applies fixed filters to the charts. They affect the numbers you see but are not shown or changeable here.',
  );

type StaleDefaultInput = {
  filterType?: string;
  /** The saved default value(s) of the filter. */
  defaultValue: unknown;
  /** Rows of the filter's options query. */
  data: readonly Record<string, unknown>[] | undefined;
  /** Column the options are read from. */
  column: string | undefined;
  /** Row limit of the options query; a full page cannot prove absence. */
  rowLimit?: number | string | null;
  operatorType?: string | null;
  /** The options are narrowed by parent filters, so absence proves nothing. */
  hasParentFilters?: boolean;
  defaultToFirstItem?: boolean;
};

const formatStaleValue = (value: unknown): string =>
  value === null ? t('NULL') : String(value);

/**
 * Saved default values of a select filter that its loaded options no longer
 * contain, formatted for display. Empty when nothing is provably stale: other
 * filter types, no default, options capped by the row limit, a free-text
 * match, or options that depend on parent filters.
 */
export const getStaleDefaultValues = ({
  filterType,
  defaultValue,
  data,
  column,
  rowLimit,
  operatorType,
  hasParentFilters,
  defaultToFirstItem,
}: StaleDefaultInput): string[] => {
  if (
    filterType !== 'filter_select' ||
    !column ||
    !data ||
    hasParentFilters ||
    defaultToFirstItem ||
    (operatorType && operatorType !== 'exact')
  ) {
    return [];
  }
  if (defaultValue === null || defaultValue === undefined) {
    return [];
  }
  const defaults = (
    Array.isArray(defaultValue) ? defaultValue : [defaultValue]
  ).filter(value => value !== undefined && value !== '');
  const limit = Number(rowLimit) || 0;
  if (defaults.length === 0 || (limit > 0 && data.length >= limit)) {
    return [];
  }
  const options = new Set(data.map(row => row[column]));
  return defaults
    .filter(value => !options.has(value as never))
    .map(formatStaleValue);
};

export const getStaleDefaultMessage = (values: readonly string[]): string =>
  t(
    'The default value ‘%s’ is no longer in the data. Viewers see no results on charts this filter applies to. Update the default value or show the filter.',
    values.join(', '),
  );

let viewerLockedFilterIds: ReadonlySet<string> = new Set();

/** Records the hidden filters viewers cannot override on the loaded dashboard. */
export const setViewerLockedFilterIds = (ids: ReadonlySet<string>): void => {
  viewerLockedFilterIds = ids;
};

/**
 * Removes the viewer-locked filters from a `native_filters` URL parameter
 * before it is forwarded to chart queries. Returns null when nothing is left.
 */
export const sanitizeNativeFiltersParam = (value: string): string | null => {
  if (viewerLockedFilterIds.size === 0) {
    return value;
  }
  try {
    const decoded = rison.decode(value);
    if (decoded === null || typeof decoded !== 'object') {
      return value;
    }
    const kept = omitFilterIds(
      decoded as Record<string, unknown>,
      viewerLockedFilterIds,
    );
    return kept && Object.keys(kept).length > 0 ? rison.encode(kept) : null;
  } catch {
    return value;
  }
};

/**
 * Whether any saved filter changed from shown to hidden or back, comparing the
 * filters about to be saved with the stored configuration.
 */
export const hasHiddenStatusChange = (
  modified: readonly HideableFilter[],
  stored: Record<string, HideableFilter | undefined>,
): boolean =>
  isHiddenNativeFiltersEnabled() &&
  modified.some(
    filter =>
      filter.type === NativeFilterType.NativeFilter &&
      Boolean(filter.hidden) !== Boolean(stored[filter.id ?? '']?.hidden),
  );

export const getHiddenFilterLinkMessage = (): string =>
  t('This link changes filters set by the dashboard owner.');

/**
 * Whether a same-dashboard link has to be stopped in place: it targets hidden
 * filters the user cannot change and nothing else could be applied from it.
 * Letting the browser follow it would reload the page, which inside an embed
 * takes the guest out of the dashboard.
 */
export const isBlockedByHiddenFilters = (
  droppedHiddenCount: number,
  appliedCount: number,
): boolean => droppedHiddenCount > 0 && appliedCount === 0;
