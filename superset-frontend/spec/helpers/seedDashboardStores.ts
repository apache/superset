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
import { useDashboardInfoStore } from 'src/dashboard/stores/dashboardInfo/useDashboardInfoStore';
import { useDashboardLayoutStore } from 'src/dashboard/stores/dashboardLayout/useDashboardLayoutStore';
import { useDashboardSlicesStore } from 'src/dashboard/stores/dashboardSlices/useDashboardSlicesStore';
import { useDashboardStateStore } from 'src/dashboard/stores/dashboardState/useDashboardStateStore';
import { useNativeFiltersStore } from 'src/dashboard/stores/nativeFilters/useNativeFiltersStore';
import { useDataMaskStore } from 'src/dataMask/useDataMaskStore';

const initialInfo = useDashboardInfoStore.getState();
const initialLayout = useDashboardLayoutStore.getState();
const initialSlices = useDashboardSlicesStore.getState();
const initialState = useDashboardStateStore.getState();
const initialFilters = useNativeFiltersStore.getState();
const initialDataMask = useDataMaskStore.getState();

export interface DashboardStoresSeed {
  dashboardInfo?: object;
  dashboardLayout?: { present: object };
  dashboardState?: object;
  dataMask?: object;
  nativeFilters?: object;
  sliceEntities?: object;
}

/**
 * Resets the dashboard Zustand stores, then fills them from a state tree keyed
 * like the dashboard fixtures (`spec/fixtures/mockState`).
 */
export default function seedDashboardStores({
  dashboardInfo,
  dashboardLayout,
  dashboardState,
  dataMask,
  nativeFilters,
  sliceEntities,
}: DashboardStoresSeed = {}): void {
  useDashboardInfoStore.setState(
    {
      ...initialInfo,
      ...(dashboardInfo && {
        dashboardInfo: dashboardInfo as typeof initialInfo.dashboardInfo,
      }),
    },
    true,
  );
  useDashboardLayoutStore.setState(
    {
      ...initialLayout,
      ...(dashboardLayout && {
        layout: dashboardLayout.present as typeof initialLayout.layout,
      }),
    },
    true,
  );
  useDashboardLayoutStore.temporal.getState().clear();
  useDashboardSlicesStore.setState(
    { ...initialSlices, ...(sliceEntities as Partial<typeof initialSlices>) },
    true,
  );
  useDashboardStateStore.setState(
    { ...initialState, ...(dashboardState as Partial<typeof initialState>) },
    true,
  );
  useNativeFiltersStore.setState(
    { ...initialFilters, ...(nativeFilters as Partial<typeof initialFilters>) },
    true,
  );
  useDataMaskStore.setState(
    {
      ...initialDataMask,
      ...(dataMask && {
        dataMask: dataMask as typeof initialDataMask.dataMask,
      }),
    },
    true,
  );
}
