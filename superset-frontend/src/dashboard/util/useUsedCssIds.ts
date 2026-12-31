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
import { useCallback } from 'react';
import { useSelector } from 'react-redux';
import type { RootState } from 'src/dashboard/types';
import { getCssHookProps, type CssHooks } from './cssHooks';

/** Unsaved hooks by filter ID; null for a filter that is being removed. */
export type EditedFilterHooks = Record<string, CssHooks | null>;

/**
 * Returns a function listing the DOM IDs a new CSS ID must not repeat: the IDs
 * of the dashboard's layout items and the CSS IDs of its other items, as they
 * are rendered. Unsaved filter edits replace the saved configuration.
 */
export function useGetUsedCssIds(
  ownId: string,
): (editedFilters?: EditedFilterHooks) => string[] {
  const layout = useSelector(
    (state: RootState) => state.dashboardLayout?.present,
  );
  const filters = useSelector(
    (state: RootState) =>
      state.dashboardInfo?.metadata?.native_filter_configuration,
  ) as ({ id: string } & CssHooks)[] | undefined;

  return useCallback(
    (editedFilters = {}) => {
      const hooksById: Record<string, CssHooks | null | undefined> = {
        ...Object.fromEntries(
          Object.values(layout ?? {}).map(item => [item?.id, item?.meta]),
        ),
        ...Object.fromEntries(
          (filters ?? []).map(filter => [filter.id, filter]),
        ),
        ...editedFilters,
      };
      const cssIds = Object.entries(hooksById)
        .filter(([id]) => id !== ownId)
        .map(([, hooks]) => getCssHookProps(hooks ?? undefined).id)
        .filter((id): id is string => id !== undefined);
      return [...Object.keys(layout ?? {}), ...cssIds];
    },
    [filters, layout, ownId],
  );
}
