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
