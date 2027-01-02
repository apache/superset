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
import { debounce } from 'lodash-es';
import { Dispatch } from 'react';
import {
  setFocusedNativeFilter,
  unsetFocusedNativeFilter,
  setHoveredNativeFilter,
  unsetHoveredNativeFilter,
  setHoveredChartCustomization,
  unsetHoveredChartCustomization,
} from 'src/dashboard/actions/nativeFilters';
import { Constants } from '@superset-ui/core/components';
import {
  DataMask,
  DataMaskStateWithId,
  Divider,
  Filter,
  ensureIsArray,
  isNativeFilter,
} from '@superset-ui/core';

/**
 * Whether a filter opted into the select filter's "Hide filter when it has no
 * values" option.
 */
export const isHideWhenEmptyEnabled = (
  filterType: string | undefined,
  controlValues: Filter['controlValues'] | undefined,
): boolean => filterType === 'filter_select' && !!controlValues?.hideWhenEmpty;

/**
 * Whether a filter may be left out of the filter bar because its options
 * query returned no values. A filter that could still filter the data
 * (a required value, a default value, a selection or an applied value) is never
 * hidden, even when the configuration modal was bypassed. The applied value is
 * checked separately because it filters the charts until a pending change that
 * clears the selection is applied.
 */
export const canHideWhenEmpty = (
  filter: Filter & { dataMask?: DataMask },
  appliedDataMask: DataMask | undefined,
): boolean =>
  isHideWhenEmptyEnabled(filter.filterType, filter.controlValues) &&
  !filter.controlValues?.enableEmptyFilter &&
  !filter.controlValues?.defaultToFirstItem &&
  ensureIsArray(filter.defaultDataMask?.filterState?.value).length === 0 &&
  ensureIsArray(filter.dataMask?.filterState?.value).length === 0 &&
  ensureIsArray(appliedDataMask?.filterState?.value).length === 0;

/**
 * Removes the filters that opted into "Hide filter when it has no values" and
 * whose options query returned no values for the current user.
 */
export const excludeEmptyHiddenFilters = <T extends Filter | Divider>(
  filters: T[],
  emptyFilterIds: ReadonlySet<string>,
  appliedDataMask: DataMaskStateWithId,
): T[] =>
  emptyFilterIds.size === 0
    ? filters
    : filters.filter(
        filter =>
          !(
            isNativeFilter(filter) &&
            emptyFilterIds.has(filter.id) &&
            canHideWhenEmpty(filter, appliedDataMask[filter.id])
          ),
      );

export const dispatchHoverAction = debounce(
  (dispatch: Dispatch<any>, id?: string) => {
    if (id) {
      dispatch(setHoveredNativeFilter(id));
    } else {
      dispatch(unsetHoveredNativeFilter());
    }
  },
  Constants.FAST_DEBOUNCE,
);

export const dispatchFocusAction = debounce(
  (dispatch: Dispatch<any>, id?: string) => {
    if (id) {
      dispatch(setFocusedNativeFilter(id));
    } else {
      dispatch(unsetFocusedNativeFilter());
    }
  },
  Constants.FAST_DEBOUNCE,
);

export const dispatchChartCustomizationHoverAction = debounce(
  (dispatch: Dispatch<any>, id?: string) => {
    if (id) {
      dispatch(setHoveredChartCustomization(id));
    } else {
      dispatch(unsetHoveredChartCustomization());
    }
  },
  Constants.FAST_DEBOUNCE,
);
