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
import type { DataMask } from '@superset-ui/core';

/** A user's saved view of a dashboard, as returned by the saved views API. */
export type SavedView = {
  id: string;
  name: string;
  is_default: boolean;
  /** Native filter selections keyed by filter ID. */
  data_mask: Record<string, DataMask>;
  /** Each saved filter's name when the view was saved. */
  filter_names: Record<string, string>;
  changed_on: string | null;
};

export type SkippedFilter = {
  filter_id: string;
  filter_name: string;
  reason: 'filter_removed' | 'values_missing';
  values: unknown[];
};

/** A view's selections as they apply to the dashboard now. */
export type ResolvedSavedView = {
  view: SavedView;
  data_mask: Record<string, DataMask>;
  skipped: SkippedFilter[];
};

/** Where a view was applied from, for the dashboard_view_applied event. */
export type SavedViewApplySource = 'picker' | 'default_on_load';

export type PartialApply = {
  viewId: string;
  viewName: string;
  skipped: SkippedFilter[];
};

export type SavedViewsState = {
  dashboardId: number | null;
  loaded: boolean;
  /** Counts writes, not concurrent reads by the picker and dashboard. */
  mutationVersion?: number;
  applyRequestId?: number;
  /** The view the in-flight apply request is for. */
  applyViewId?: string;
  views: SavedView[];
  maxCount: number;
  /** The view whose selections were last applied; null for the dashboard default. */
  activeViewId: string | null;
  /**
   * The active view's selections as they were applied, without any that had
   * to be skipped. Changes are measured against these.
   */
  activeSelections: Record<string, DataMask> | null;
  /** True while the dashboard shows the default view it was opened with. */
  openedWithDefault: boolean;
  partialApply: PartialApply | null;
};
