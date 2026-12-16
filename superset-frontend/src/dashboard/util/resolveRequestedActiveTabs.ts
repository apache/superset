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
import { TAB_TYPE } from 'src/dashboard/util/componentTypes';
import { parseActiveTabsParam } from 'src/dashboard/hooks/useSyncActiveTabsToUrl';
import type { DashboardLayout } from 'src/dashboard/types';

/**
 * Keeps the tab IDs that are tabs of the dashboard, in order.
 */
export function existingTabIds(
  layout: DashboardLayout,
  tabIds: string[],
): string[] {
  const existing = tabIds.filter(tabId => layout[tabId]?.type === TAB_TYPE);
  return existing.length > 0 ? existing : [];
}

/**
 * Resolves the tabs a dashboard link asks for through its `active_tabs`
 * param. IDs that are not tabs of the dashboard are ignored, so a stale link
 * falls back to the stored tabs or the first tab instead of an empty page.
 */
export default function resolveRequestedActiveTabs(
  layout: DashboardLayout,
  param: string | null,
): string[] {
  return existingTabIds(layout, parseActiveTabsParam(param));
}
