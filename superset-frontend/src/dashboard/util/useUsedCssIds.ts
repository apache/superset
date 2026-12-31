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
import type { RootState } from 'src/dashboard/types';
import type { CssHooks } from './cssHooks';

/**
 * IDs that a chart, tab or filter can't take: the CSS IDs of the other items,
 * and the layout component IDs, which are in the DOM as well.
 */
export function useUsedCssIds(ownId: string): string[] {
  const layout = useSelector(
    (state: RootState) => state.dashboardLayout?.present,
  );
  const filters = useSelector(
    (state: RootState) =>
      state.dashboardInfo?.metadata?.native_filter_configuration,
  ) as ({ id: string } & CssHooks)[] | undefined;

  return useMemo(
    () =>
      [
        ...Object.keys(layout ?? {}),
        ...Object.values(layout ?? {})
          .filter(item => item?.id !== ownId)
          .map(item => item?.meta?.cssId),
        ...(filters ?? [])
          .filter(filter => filter.id !== ownId)
          .map(filter => filter.cssId),
      ].filter((id): id is string => typeof id === 'string' && id !== ''),
    [filters, layout, ownId],
  );
}
