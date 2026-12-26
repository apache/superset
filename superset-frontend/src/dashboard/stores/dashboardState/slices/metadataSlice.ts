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

import type { AgGridChartState, JsonObject } from '@superset-ui/core';
import type { StateCreator } from 'zustand';
import type { DashboardChartStates } from 'src/dashboard/types/chartState';
import type { TimeRangeAdjustment } from 'src/components/TimeRangeAdjustmentList/types';
import type { DashboardStateStore } from '../types';

export type FocusedFilterField = { chartId: number; column: string } | null;

export interface CopyAdjustConfirmMetadata {
  dashboardId: number;
  data: JsonObject;
  adjustments: TimeRangeAdjustment[];
  fingerprint: string;
  changed: boolean;
}

export interface MetadataSlice {
  isStarred: boolean;
  maxUndoHistoryExceeded: boolean;
  dashboardIsSaving: boolean;
  lastModifiedTime: number;
  /**
   * Bumped only by a SUCCESSFUL save, so the version-history panel can refetch.
   * A timestamp is not enough: it also moves for local metadata edits and can
   * repeat across two saves inside the same second.
   */
  versionHistoryRevision: number;
  overwriteConfirmMetadata?: JsonObject;
  datasetsStatus?: string;
  colorScheme?: string;
  updatedColorScheme: boolean;
  labelsColorMapMustSync: boolean;
  sharedLabelsColorsMustSync: boolean;
  expandedSlices: Record<number, boolean>;
  expandAllSlices: boolean;
  focusedFilterField: FocusedFilterField;
  chartStates: DashboardChartStates;
  refreshFrequency: number;
  shouldPersistRefreshFrequency: boolean;
  lastRefreshTime: number;
  preselectNativeFilters?: JsonObject;
  colorNamespace?: string;
  copyAdjustConfirmMetadata?: CopyAdjustConfirmMetadata;
  // A request from elsewhere on the page to open Dashboard properties at a
  // section; the header consumes it and resets it to null.
  propertiesModalSection: string | null;
  // Display-only localized title; the canonical title is the header layout
  // meta.text. Shown only while `localizedTitleFor` still matches that title.
  localizedTitle?: string | null;
  localizedTitleFor?: string | null;

  setIsStarred: (isStarred: boolean) => void;
  setMaxUndoHistoryExceeded: (exceeded: boolean) => void;
  setDashboardIsSaving: (saving: boolean) => void;
  setLastModifiedTime: (time: number) => void;
  setOverwriteConfirmMetadata: (metadata: JsonObject | undefined) => void;
  setCopyAdjustConfirmMetadata: (
    metadata: CopyAdjustConfirmMetadata | undefined,
  ) => void;
  requestPropertiesModal: (section: string | null) => void;
  setDatasetsStatus: (status: string) => void;
  setColorScheme: (colorScheme: string) => void;
  setLabelsColorMapMustSync: (mustSync: boolean) => void;
  setSharedLabelsColorsMustSync: (mustSync: boolean) => void;
  toggleExpandSlice: (sliceId: number) => void;
  setFocusedFilterField: (chartId: number, column: string) => void;
  unsetFocusedFilterField: (chartId: number, column: string) => void;
  updateChartState: (
    chartId: number,
    vizType: string,
    state: AgGridChartState,
  ) => void;
  removeChartState: (chartId: number) => void;
  restoreChartStates: (states: DashboardChartStates) => void;
  clearAllChartStates: () => void;
  setRefreshFrequency: (frequency: number, isPersistent?: boolean) => void;
  recordRefreshTime: () => void;
  markSaved: (lastModifiedTime: number) => void;
}

export const metadataInitialState = {
  isStarred: false,
  maxUndoHistoryExceeded: false,
  dashboardIsSaving: false,
  lastModifiedTime: 0,
  versionHistoryRevision: 0,
  overwriteConfirmMetadata: undefined as JsonObject | undefined,
  datasetsStatus: undefined as string | undefined,
  colorScheme: undefined as string | undefined,
  updatedColorScheme: false,
  labelsColorMapMustSync: false,
  sharedLabelsColorsMustSync: false,
  expandedSlices: {} as Record<number, boolean>,
  expandAllSlices: false,
  focusedFilterField: null as FocusedFilterField,
  chartStates: {} as DashboardChartStates,
  refreshFrequency: 0,
  shouldPersistRefreshFrequency: false,
  lastRefreshTime: 0,
  preselectNativeFilters: undefined as JsonObject | undefined,
  colorNamespace: undefined as string | undefined,
  copyAdjustConfirmMetadata: undefined as CopyAdjustConfirmMetadata | undefined,
  propertiesModalSection: null as string | null,
  localizedTitle: undefined as string | null | undefined,
  localizedTitleFor: undefined as string | null | undefined,
};

export const createMetadataSlice: StateCreator<
  DashboardStateStore,
  [['zustand/devtools', never], ['zustand/subscribeWithSelector', never]],
  [],
  MetadataSlice
> = set => ({
  ...metadataInitialState,

  setIsStarred: isStarred =>
    set({ isStarred }, false, 'dashboardState/setIsStarred'),

  setMaxUndoHistoryExceeded: maxUndoHistoryExceeded =>
    set(
      { maxUndoHistoryExceeded },
      false,
      'dashboardState/setMaxUndoHistoryExceeded',
    ),

  setDashboardIsSaving: dashboardIsSaving =>
    set({ dashboardIsSaving }, false, 'dashboardState/setDashboardIsSaving'),

  setLastModifiedTime: lastModifiedTime =>
    set({ lastModifiedTime }, false, 'dashboardState/setLastModifiedTime'),

  setOverwriteConfirmMetadata: overwriteConfirmMetadata =>
    set(
      { overwriteConfirmMetadata },
      false,
      'dashboardState/setOverwriteConfirmMetadata',
    ),

  setCopyAdjustConfirmMetadata: copyAdjustConfirmMetadata =>
    set(
      { copyAdjustConfirmMetadata },
      false,
      'dashboardState/setCopyAdjustConfirmMetadata',
    ),

  requestPropertiesModal: propertiesModalSection =>
    set(
      { propertiesModalSection },
      false,
      'dashboardState/requestPropertiesModal',
    ),

  setDatasetsStatus: datasetsStatus =>
    set({ datasetsStatus }, false, 'dashboardState/setDatasetsStatus'),

  setColorScheme: colorScheme =>
    set(
      { colorScheme, updatedColorScheme: true },
      false,
      'dashboardState/setColorScheme',
    ),

  setLabelsColorMapMustSync: labelsColorMapMustSync =>
    set(
      { labelsColorMapMustSync },
      false,
      'dashboardState/setLabelsColorMapMustSync',
    ),

  setSharedLabelsColorsMustSync: sharedLabelsColorsMustSync =>
    set(
      { sharedLabelsColorsMustSync },
      false,
      'dashboardState/setSharedLabelsColorsMustSync',
    ),

  toggleExpandSlice: sliceId =>
    set(
      state => {
        const expandedSlices = { ...state.expandedSlices };
        // Toggle the effective expanded state (per-slice override falling back
        // to the global expandAllSlices flag), so the first toggle on a slice
        // shown only because expandAllSlices is true correctly collapses it.
        const currentlyExpanded =
          expandedSlices[sliceId] ?? state.expandAllSlices;
        expandedSlices[sliceId] = !currentlyExpanded;
        return { expandedSlices };
      },
      false,
      'dashboardState/toggleExpandSlice',
    ),

  setFocusedFilterField: (chartId, column) =>
    set(
      { focusedFilterField: { chartId, column } },
      false,
      'dashboardState/setFocusedFilterField',
    ),

  unsetFocusedFilterField: (chartId, column) =>
    set(
      state => {
        // Blur/focus can fire out of order across filter boxes; only clear
        // when the field still matches.
        if (
          !state.focusedFilterField ||
          chartId !== state.focusedFilterField.chartId ||
          column !== state.focusedFilterField.column
        ) {
          return {};
        }
        return { focusedFilterField: null };
      },
      false,
      'dashboardState/unsetFocusedFilterField',
    ),

  updateChartState: (chartId, vizType, chartState) =>
    set(
      state => ({
        chartStates: {
          ...state.chartStates,
          [chartId]: {
            chartId,
            vizType,
            state: chartState,
            lastModified: Date.now(),
          },
        },
      }),
      false,
      'dashboardState/updateChartState',
    ),

  removeChartState: chartId =>
    set(
      state => {
        const chartStates = { ...state.chartStates };
        delete chartStates[chartId];
        return { chartStates };
      },
      false,
      'dashboardState/removeChartState',
    ),

  restoreChartStates: chartStates =>
    set(
      { chartStates: chartStates || {} },
      false,
      'dashboardState/restoreChartStates',
    ),

  clearAllChartStates: () =>
    set({ chartStates: {} }, false, 'dashboardState/clearAllChartStates'),

  setRefreshFrequency: (refreshFrequency, isPersistent) =>
    set(
      state => ({
        refreshFrequency,
        shouldPersistRefreshFrequency: isPersistent,
        // Dirty on a persistent change; never clear existing unsaved edits.
        // The reset path omits isPersistent and leaves the flag untouched.
        ...(typeof isPersistent === 'boolean' && {
          hasUnsavedChanges: isPersistent || state.hasUnsavedChanges,
        }),
      }),
      false,
      'dashboardState/setRefreshFrequency',
    ),

  recordRefreshTime: () =>
    set(
      { lastRefreshTime: Date.now() },
      false,
      'dashboardState/recordRefreshTime',
    ),

  markSaved: lastModifiedTime =>
    set(
      state => ({
        hasUnsavedChanges: false,
        maxUndoHistoryExceeded: false,
        editMode: false,
        updatedColorScheme: false,
        lastModifiedTime,
        versionHistoryRevision: state.versionHistoryRevision + 1,
      }),
      false,
      'dashboardState/markSaved',
    ),
});
